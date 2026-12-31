"""Sincronización bidireccional PC ↔ Nube (Render + Supabase).

Tu PC corre los scrapers de Facebook, la extensión de Mercado Libre y la IA con `agy`.
Este módulo sincroniza en 2 pasos seguros sobre HTTPS (token `X-Hub-Sync-Token`):
  1. PULL desde la nube: trae lo que cambiaste desde tu celular: notas, favoritos, etapas, precios, Mi setup y sus fotos,
     roles, búsquedas, permutas y ajustes.
  2. PUSH hacia la nube (comprimido con gzip): sube avisos vigentes, puntajes, fichas,
     modelos y miniaturas WebP incrementales de las mejores guitarras de Facebook.
Si cambiaste lo mismo en los dos lados, vale lo más nuevo (cambios.py).
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

import httpx

from . import cambios, cloud_store, config, db, photos

# Ajustes que también se editan en el celular. Los demás (proveedores, sesiones, navegador) son de este PC: la nube no los puede cambiar.
_FROM_PHONE = ("buyer_profile", "budget_max_clp", "trade_max_clp", "trade_first", "avoid_sellers", "fb_city", "autopilot", "auto_refresh_hours", "deep_per_day",
               "auto_explain", "details_per_run")
_LOCAL_ONLY_SETTINGS = {
    "cloud_url",
    "cloud_sync_token",
    "cloud_auto_sync",
    "cloud_last_sync",
    "cloud_ai_bridge", "mobile_refresh_enabled", "chatgpt_enabled", "claude_enabled", "llm_provider",
    "prefer_claude_via_google",
    "headless",
}


def same(a: Any, b: Any) -> bool:
    """¿Es el mismo valor? El formulario cambia los saltos de línea del perfil: eso no es un cambio tuyo."""
    a, b = (x.replace("\r\n", "\n").strip() if isinstance(x, str) else x for x in (a, b))
    return a == b


def _merge_threads(a: list[dict], b: list[dict], dead: set[str] = frozenset()) -> list[dict]:
    """Une dos hilos de notas sin duplicar mensajes (por `id`), sin los que borraste, ordenados por fecha."""
    by_id: dict[str, dict] = {}
    for entry in [*(a or []), *(b or [])]:
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip() or entry.get("id") in dead:
            continue
        eid = str(entry.get("id") or f"{entry.get('role')}:{entry.get('at')}:{entry.get('text')[:24]}")
        by_id[eid] = entry
    merged = sorted(by_id.values(), key=lambda e: str(e.get("at") or ""))
    newest = {e["auto_from"]: e.get("id") for e in merged if e.get("auto_from")}  # un ajuste automático reemplaza al anterior del mismo origen
    return [e for e in merged if not e.get("auto_from") or newest[e["auto_from"]] == e.get("id")][-40:]


def _merge_price_history(a: list[dict], b: list[dict]) -> list[dict]:
    seen: dict[tuple[str, int], dict] = {}
    for item in [*(a or []), *(b or [])]:
        if not isinstance(item, dict) or not item.get("price"):
            continue
        seen[(str(item.get("at") or ""), int(item["price"]))] = {"at": item.get("at"), "price": int(item["price"])}
    return sorted(seen.values(), key=lambda x: str(x.get("at") or ""))[-30:]


# ---------------------------------------------------------------- lado servidor (Nube)
def _note_effect(ai: dict | None) -> dict | None:
    """Lo que tu nota cambió en la evaluación, tal como la entendió quien te respondió en el celular."""
    parts, before = (ai or {}).get("parts") or {}, (ai or {}).get("before_note")
    return {"parts": {k: parts[k] for k in ("nota", "est", "sin_permuta", "descartada") if k in parts}, "before_note": {"est": before.get("est", 10)},
            "confirmado": ai.get("confirmado") or {}} if before else None


def _settled_trades() -> tuple[list[dict], dict[str, list]]:
    """Las permutas y las marcas que pueden viajar. Una que todavía se está evaluando espera a la próxima vez."""
    rows, marks = db.list_trades(), db.marks()
    for t in rows:
        if t.get("status") == "trabajando":
            marks.pop(f"t:{t['id']}", None)
    return [{"id": t["id"], "at": t["at"], "data": db.get_trade(t["id"])} for t in rows if t.get("status") != "trabajando"], marks


def export_pull_payload() -> dict:
    """Exporta desde la nube los cambios hechos por el usuario (desde el celular) + fotos ya cacheadas."""
    trades, marks = _settled_trades()
    touched = {k[2:].rsplit(":", 1)[0] for k in marks if k.startswith("l:")}
    rows = db.conn().execute(
        """SELECT id, favorite, hidden, hidden_why, stage, kind_user, seen, notes, note_thread, price, price_history, last_seen, ai
           FROM listings
           WHERE favorite=1 OR hidden=1 OR stage IS NOT NULL OR kind_user IS NOT NULL
              OR TRIM(COALESCE(notes, '')) != ''
              OR (note_thread IS NOT NULL AND note_thread NOT IN ('', '[]'))
              OR json_array_length(COALESCE(price_history, '[]')) > 1
              OR id IN (SELECT value FROM json_each(?))""", (json.dumps(sorted(touched)),)
    ).fetchall()
    edits = []
    for r in rows:
        if d := db._row(r):
            edits.append({**d, "nota": _note_effect(d.pop("ai", None))})
    settings = db.get_settings()
    return {
        "at": db.now(),
        "marks": marks,
        "edits": edits,
        "received": received_hashes(),
        "model_prefs": db.list_models(only_prefs=True, limit=200),
        "settings": {k: settings.get(k) for k in (*_FROM_PHONE, "my_guitars", "my_roles", "my_sales")},
        "searches": [{k: s[k] for k in ("query", "sources", "enabled")} for s in db.list_searches()],
        "trades": [t for t in trades if f"t:{t['id']}" in marks],
        "existing_photo_keys": sorted(db.existing_photo_blob_keys()),
        "cloud_db": cloud_store.status(),
    }


def apply_push_payload(payload: dict) -> dict:
    """Aplica en la nube un snapshot enviado desde el PC respetando ediciones hechas en el celular."""
    listings = payload.get("listings") or []
    fichas_map = payload.get("fichas") or {}
    models_list = payload.get("models") or []
    searches_list = payload.get("searches") or []
    trades_list = payload.get("trades") or []
    in_settings = payload.get("settings") or {}
    in_photos = payload.get("photos") or []
    marks = cambios.Marks(db.marks(), payload.get("marks"))
    dead = marks.dead_notes()

    upserted = 0
    with db._lock:
        c = db.conn()
        c.executemany("UPDATE listings SET last_seen=max(coalesce(last_seen,''),?) WHERE id=?",
                      [(str(at), str(lid)) for lid, at in (payload.get("last_seen") or {}).items()])
        for item in listings:
            lid = item.get("id")
            if not lid:
                continue
            existing = db.get_listing(lid)
            mine = {k: existing.get(k) for k in cambios.FIELDS} if existing else {}
            own_thread = db.get_note_thread(existing) if existing else []
            merged_thread = _merge_threads(own_thread, item.get("note_thread") or [], dead)

            def pick(field: str, unmarked):
                key = f"l:{lid}:{field}"
                return mine.get(field) if marks.from_phone(key) else item.get(field) if marks.known(key) else unmarked

            # Una nota recién escrita en el celular, que el PC todavía no conoce, conserva aquí el efecto que tuvo.
            sent = {e.get("id") for e in item.get("note_thread") or []} | dead
            scored = existing if any(e.get("id") not in sent for e in own_thread) and existing.get("ai") else item
            seen = pick("seen", item.get("seen"))
            merged_notes = db.sync_notes_text(merged_thread) or (item.get("notes") or "")
            merged_hist = _merge_price_history(
                (existing.get("price_history") or []) if existing else [],
                item.get("price_history") or [],
            )
            # Si el celular registró un precio manual más reciente en price_history, respétalo.
            price = item.get("price")
            if existing and merged_hist:
                last_h = merged_hist[-1]
                if existing.get("price") == last_h.get("price") and (existing.get("last_seen") or "") > (item.get("last_seen") or ""):
                    price = existing.get("price")

            row = {
                "id": lid,
                "source": item["source"],
                "external_id": str(item["external_id"]),
                "url": item["url"],
                "title": item.get("title") or "(sin título)",
                "price": price,
                "currency": item.get("currency") or "CLP",
                "location": item.get("location"),
                "description": item.get("description"),
                "photos": json.dumps(item.get("photos") or [], ensure_ascii=False),
                "attributes": json.dumps(item.get("attributes") or {}, ensure_ascii=False),
                "seller": item.get("seller"),
                "posted_at": item.get("posted_at"),
                "queries": json.dumps(item.get("queries") or [], ensure_ascii=False),
                "first_seen": (existing.get("first_seen") if existing else None) or item.get("first_seen") or db.now(),
                "last_seen": max(str((existing or {}).get("last_seen") or ""), str(item.get("last_seen") or db.now())),
                "price_history": json.dumps(merged_hist, ensure_ascii=False),
                "has_detail": 1 if item.get("has_detail") else 0,
                "favorite": 1 if pick("favorite", item.get("favorite") or mine.get("favorite")) else 0,
                "hidden": 1 if pick("hidden", item.get("hidden") or mine.get("hidden")) else 0,
                "hidden_why": pick("hidden_why", item.get("hidden_why") or mine.get("hidden_why")),
                "notes": merged_notes,
                "note_thread": json.dumps(merged_thread, ensure_ascii=False),
                "ai": json.dumps(scored["ai"], ensure_ascii=False) if scored.get("ai") is not None else None,
                "ai_score": scored.get("ai_score"),
                "ai_stale": 1 if item.get("ai_stale") else 0,
                "ranked_at": item.get("ranked_at"),
                "kind": item.get("kind") or "guitarra",
                "gate": item.get("gate"),
                "kind_user": pick("kind_user", item.get("kind_user") or mine.get("kind_user")),
                "stage": pick("stage", item.get("stage") or mine.get("stage")),
                "seen": json.dumps(seen, ensure_ascii=False) if seen is not None else None,
                "cover": json.dumps(item["cover"], ensure_ascii=False) if item.get("cover") is not None else None,
            }
            cols = ",".join(row)
            placeholders = ",".join(f":{k}" for k in row)
            c.execute(f"INSERT OR REPLACE INTO listings({cols}) VALUES ({placeholders})", row)
            c.execute("INSERT OR REPLACE INTO sync_seen(id, hash) VALUES (?,?)", (lid, listing_hash(item)))
            upserted += 1

        for fk, fdata in fichas_map.items():
            at = fdata.get("at") or db.now()
            body = {k: v for k, v in fdata.items() if k != "at"}
            c.execute("INSERT OR REPLACE INTO fichas(key, data, at) VALUES (?,?,?)", (fk, json.dumps(body, ensure_ascii=False), at))

        if models_list:
            db.upsert_models_bulk(models_list)
            for m in models_list:
                if (abs(float(m.get("user_nota") or 0)) > 0 or m.get("user_discard")) and not marks.from_phone(f"m:{m['key']}"):
                    db.set_model_preference(
                        m["key"],
                        user_nota=float(m.get("user_nota") or 0),
                        user_reason=str(m.get("user_reason") or ""),
                        user_discard=bool(m.get("user_discard")),
                        std_name=str(m.get("std_name") or ""),
                        brand=m.get("brand"),
                        model=m.get("model"),
                    )

            for key in marks.pc:
                if key.startswith("m:") and marks.gone(key):
                    db.clear_model_preference(key[2:])

        if searches_list:
            used = {s.get("id") for s in searches_list}
            searches_list = marks.merge("q", searches_list, [{**s, "id": None if s["id"] in used else s["id"]} for s in db.list_searches()],
                                        lambda s: cambios.query_key(s["query"]))
            c.execute("DELETE FROM searches")
            for s in searches_list:
                c.execute(
                    "INSERT INTO searches(id, query, sources, enabled, last_run, last_result) VALUES (?,?,?,?,?,?)",
                    (
                        s.get("id"),
                        s["query"],
                        json.dumps(s.get("sources") or ["facebook", "mercadolibre"], ensure_ascii=False),
                        1 if s.get("enabled", True) else 0,
                        s.get("last_run"),
                        json.dumps(s.get("last_result"), ensure_ascii=False) if s.get("last_result") is not None else None,
                    ),
                )

        if trades_list:
            for t in trades_list:
                tid = t.get("id")
                data = t.get("data")
                if tid is not None and isinstance(data, dict) and not marks.from_phone(f"t:{tid}"):
                    c.execute(
                        "INSERT OR REPLACE INTO trades(id, data, at) VALUES (?,?,?)",
                        (int(tid), json.dumps(data, ensure_ascii=False), t.get("at") or db.now()),
                    )

        c.executemany("DELETE FROM trades WHERE id=?", [(int(k[2:]),) for k in marks.pc if re.fullmatch(r"t:\d+", k) and marks.gone(k)])

        clean_settings = {k: v for k, v in in_settings.items()
                          if k in config.DEFAULT_SETTINGS and k not in _LOCAL_ONLY_SETTINGS and not marks.from_phone(f"s:{k}")}
        if isinstance(clean_settings.get("my_guitars"), list):
            clean_settings["my_guitars"] = marks.merge("g", clean_settings["my_guitars"], db.get_settings().get("my_guitars") or [], lambda g: g["id"])
        if isinstance(clean_settings.get("my_sales"), list):
            clean_settings["my_sales"] = marks.merge("v", clean_settings["my_sales"], db.get_settings().get("my_sales") or [], lambda v: v["id"])
        clean_settings["cloud_last_sync"] = db.now()
        for k, v in clean_settings.items():
            c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (k, json.dumps(v)))
        arrived = {str(item.get("id")) for item in listings}
        db.adopt_marks({k: v for k, v in marks.pc.items() if not k.startswith("l:") or k[2:].rsplit(":", 1)[0] in arrived})

        c.commit()
        db.bump_revision()

    blobs: list[tuple[str, str, bytes]] = []
    for p in in_photos:
        try:
            key = str(p.get("key") or "")
            ctype = str(p.get("ctype") or "image/webp")
            raw = base64.b64decode(p["b64"].encode("ascii"))
            if key and 200 <= len(raw) <= 420_000:
                blobs.append((key, ctype, raw))
        except Exception:
            continue
    saved_photos = db.save_photo_blobs(blobs) if blobs else 0

    # Asegura persistencia durable en Supabase Postgres antes de responder OK al PC.
    saved_pg = cloud_store.save_now(force=True)
    pg_status = cloud_store.status()
    return {
        "ok": True,
        "listings": upserted,
        "fichas": len(fichas_map),
        "models": len(models_list),
        "photos": saved_photos,
        "cloud_db_enabled": pg_status["enabled"],
        "persisted_cloud_db": saved_pg,
        "cloud_db_error": pg_status.get("last_error"),
        "at": db.now(),
    }


# ---------------------------------------------------------------- lado cliente (PC)
def _valid(key: str, value: Any) -> bool:
    kind = type(config.DEFAULT_SETTINGS[key])
    if kind is str:
        return isinstance(value, str) and len(value) <= 20_000 and (key != "fb_city" or bool(re.fullmatch(r"[\w-]{2,40}", value)))
    return isinstance(value, bool) if kind is bool else type(value) in (int, float) and 0 <= value < 1e9


def _apply_pulled_edits_locally(pulled: dict) -> int:
    """Aplica en el PC los cambios hechos desde el celular. Deja en `pulled["sin_responder"]` los avisos con una nota tuya sin respuesta."""
    from . import jobs

    marks = cambios.Marks(pulled.get("marks"), db.marks())
    dead, edits = marks.dead_notes(), list(pulled.get("edits") or [])
    if gone := [n for n in marks.news("n") if n in dead]:  # borraste la nota en el celular: allá el aviso ya no la trae
        have = {e.get("id") for e in edits}
        edits += [{"id": lid} for lid in db.listings_with_notes(gone) if lid not in have]
    changed, unanswered = 0, pulled.setdefault("sin_responder", [])
    for e in edits:
        lid = e.get("id")
        local = db.get_listing(lid) if lid else None
        if not local:
            continue
        upd: dict = {}
        for k in cambios.FIELDS:
            key, mine, theirs = f"l:{lid}:{k}", local.get(k) or None, e.get(k) or None
            if marks.from_phone(key):
                theirs = {**(mine or {}), **(theirs or {})} if k == "seen" else theirs
                if theirs != mine:
                    upd[k] = theirs
            elif marks.known(key) or not theirs or theirs == mine or k == "seen":
                continue
            elif k == "stage" and (e.get("last_seen") or "") >= (local.get("last_seen") or "") or k != "stage" and not mine:
                upd[k] = theirs
        if "seen" in upd and (local.get("ai") or {}).get("verified"):  # corregiste un dato: la evaluación con fotos se hizo con el anterior
            upd["ai"] = {k: v for k, v in local["ai"].items() if k != "verified"}
        thread = db.get_note_thread(local)
        merged_thread = _merge_threads(thread, e.get("note_thread") or [], dead)
        if merged_thread != thread:
            upd["note_thread"] = merged_thread
            upd["notes"] = db.sync_notes_text(merged_thread)
        if upd:
            db.update_listing(lid, **upd)
            changed += 1
        if merged_thread != thread and jobs.adopt_notes(lid, e.get("nota"), {x.get("id") for x in merged_thread} - {x.get("id") for x in thread}):
            unanswered.append(lid)
        # Precio editado manualmente en el celular
        cloud_hist = e.get("price_history") or []
        local_hist = local.get("price_history") or []
        if cloud_hist and (not local_hist or str(cloud_hist[-1].get("at") or "") > str(local_hist[-1].get("at") or "")):
            new_p = cloud_hist[-1].get("price")
            if new_p and new_p != local.get("price"):
                db.update_price(lid, int(new_p))
                changed += 1

    models = db.get_models_map()
    for m in pulled.get("model_prefs") or []:
        key = m.get("key")
        if not key or marks.known(f"m:{key}") and not marks.from_phone(f"m:{key}"):
            continue
        pref = {"user_nota": float(m.get("user_nota") or 0), "user_reason": str(m.get("user_reason") or ""), "user_discard": bool(m.get("user_discard"))}
        mine = models.get(key) or {}
        if (pref["user_nota"] or pref["user_discard"]) and any((mine.get(k) or 0) != (v or 0) for k, v in pref.items()):
            db.set_model_preference(key, **pref, std_name=str(m.get("std_name") or ""), brand=m.get("brand"), model=m.get("model"))
            changed += 1
    for key in marks.news("m"):
        if marks.gone(f"m:{key}"):
            jobs.clear_model_preference(key)
            changed += 1
    skipped: set[str] = set()
    for kinds, step in (("sgv", _adopt_settings), ("q", _adopt_searches), ("t", _adopt_trades)):
        try:
            changed += step(pulled, marks, skipped)
        except Exception:  # un dato malo no puede dejarte sin sincronizar: eso se queda en el celular y se reintenta
            traceback.print_exc()
            skipped |= {k for k in marks.phone if k[0] in kinds}
    db.adopt_marks({k: v for k, v in marks.phone.items() if marks.from_phone(k) and k not in skipped})
    return changed


def _adopt_settings(pulled: dict, marks: cambios.Marks, _skipped: set[str]) -> int:
    """Tu perfil, tus topes, Mi setup y tus roles."""
    from . import misetup

    theirs = pulled.get("settings") or {}
    new = {k: theirs[k] for k in marks.news("s") if k in _FROM_PHONE and k in theirs and _valid(k, theirs[k])}
    if new:
        db.update_settings(new)
    guitars = set(marks.news("g"))
    if guitars and isinstance(theirs.get("my_guitars"), list):
        misetup.adopt(theirs["my_guitars"], guitars, {g for g in guitars if marks.gone(f"g:{g}")})
    roles = marks.from_phone("s:my_roles") and isinstance(theirs.get("my_roles"), list)
    if roles:
        misetup.save_roles(theirs["my_roles"], synced=True)
    sales = marks.news("v") if isinstance(theirs.get("my_sales"), list) else []
    if sales:
        db.update_settings({"my_sales": marks.merge("v", db.get_settings().get("my_sales") or [], theirs["my_sales"], lambda v: v["id"])})
    return len(new) + len(guitars) + bool(roles) + len(sales)


def _adopt_searches(pulled: dict, marks: cambios.Marks, _skipped: set[str]) -> int:
    mine = {cambios.query_key(s["query"]): s["id"] for s in db.list_searches()}
    theirs = {cambios.query_key(s.get("query")): s for s in pulled.get("searches") or []}
    news = marks.news("q")
    for q in news:
        if marks.gone(f"q:{q}"):
            if q in mine:
                db.delete_search(mine[q])
        elif s := theirs.get(q):
            sources = [x for x in s.get("sources") or [] if x in ("facebook", "mercadolibre")]
            if len(q) >= 2 and sources:
                db.save_search({"query": str(s["query"])[:120], "sources": sources, "enabled": s.get("enabled") is not False}, mine.get(q))
    return len(news)


def _adopt_trades(pulled: dict, marks: cambios.Marks, skipped: set[str]) -> int:
    from . import trade

    theirs = {str(t.get("id")): t for t in pulled.get("trades") or []}
    news = [t for t in marks.news("t") if t.isdigit()]
    for t in news:
        if int(t) in trade._running:  # este PC la está evaluando: se ve en la próxima sincronización
            skipped.add(f"t:{t}")
        elif marks.gone(f"t:{t}"):
            if db.get_trade(int(t)):
                trade.remove(int(t))
        elif isinstance((theirs.get(t) or {}).get("data"), dict):
            db.put_trade(int(t), theirs[t]["data"], theirs[t].get("at"))
            pulled.setdefault("permutas", []).append(int(t))
    return len(news)


def _phone_photos(get: Callable[[str], bytes | None], have: set[str]) -> int:
    """Baja las fotos de Mi setup y de tus permutas que subiste desde el celular y que este PC todavía no tiene."""
    from . import misetup

    want: list[tuple[str, Path]] = []
    for g in db.get_settings().get("my_guitars") or []:
        want += [(f"setup:{n}", misetup._photo_dir() / n) for n in misetup._own_photo_names(g)]
    for t in db.list_trades():
        names = [f for m in (db.get_trade(t["id"]) or {}).get("messages") or [] for f in m.get("fotos") or []]
        want += [(f"permuta:{t['id']}/{n}", config.DATA_DIR / "permutas" / str(t["id"]) / n) for n in names if re.fullmatch(r"\d{1,3}\.(jpg|png|webp)", n)]
    saved = 0
    for key, path in want:
        if key in have and not path.is_file() and (data := get(key)) and len(data) <= 420_000 and min(photos.size(data)) > 0:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            saved += 1
    return saved


def listing_hash(item: dict) -> str:
    """Huella de un aviso sin lo que cambia en cada búsqueda."""
    body = {k: v for k, v in item.items() if k not in ("last_seen", "queries") and (k != "hidden_why" or v)}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def received_hashes() -> dict[str, str]:
    with db._lock:
        return dict(db.conn().execute("SELECT s.id, s.hash FROM sync_seen s JOIN listings l ON l.id=s.id").fetchall())


def _after_pull(pulled: dict, log: Callable[[str], None]) -> None:
    """Con lo del celular ya guardado: se recalcula, la guitarra de una permuta entra a la búsqueda y se responden tus notas pendientes."""
    from . import jobs, ranker, trade

    jobs.recompute()
    for tid in pulled.get("permutas") or []:
        deal = db.get_trade(tid) or {}
        if deal.get("status") == "listo" and not db.get_listing(f"permuta:{tid}"):
            try:
                trade.to_search(tid, deal)
            except Exception:  # la permuta ya quedó guardada; esto es un extra
                traceback.print_exc()
    for lid in (pulled.get("sin_responder") or [])[:3]:
        try:
            jobs.rescore(lid)
        except ranker.ClaudeError as exc:
            log(f"  Una nota del celular quedó sin respuesta: {exc}")
            break


def _own_photos(guitars: list[dict], have: set[str]) -> list[dict]:
    """Fotos de Mi setup y de Permutas que la nube no tiene, achicadas: así se ven también en el celular."""
    from . import misetup

    files = [(f"setup:{n}", misetup._photo_dir() / n) for g in guitars for n in misetup._own_photo_names(g)]
    files += [(f"permuta:{p.parent.name}/{p.name}", p) for p in sorted((config.DATA_DIR / "permutas").glob("*/*"))
              if p.parent.name.isdigit() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
    out = []
    for key, path in files:
        if key not in have and path.is_file() and (small := photos.webp(path.read_bytes())):
            out.append({"key": key, "ctype": "image/webp", "b64": base64.b64encode(small).decode("ascii")})
    return out


def cloud_configured(settings: dict | None = None) -> tuple[str, str]:
    s = settings or db.get_settings()
    url = str(s.get("cloud_url") or os.environ.get("GUITAR_HUB_CLOUD_URL") or "").strip().rstrip("/")
    token = str(s.get("cloud_sync_token") or os.environ.get("GUITAR_HUB_SYNC_TOKEN") or "").strip()
    return url, token


EVERY, RETRY = 300, 600  # segundos para juntar lo que editas a mano, y para reintentar si la nube no contesta
task_done = threading.Event()  # jobs.py avisa por aquí que terminó una tarea
_turn = threading.Lock()  # un envío a la vez: el botón, el celular y el automático
_sent = ""  # estado de la base que el celular ya tiene
_last = _retry_at = 0.0


def start() -> None:
    """Mantiene al día el celular: al abrir la app, apenas termina cada tarea y a los pocos minutos si editas algo."""
    def loop() -> None:
        opening = True
        while True:
            now = task_done.wait(15 if opening else 60) or opening  # al abrir, primero carga la pantalla
            task_done.clear()
            opening = False
            try:
                send_new(now)
            except Exception:
                traceback.print_exc()

    if not config.IS_CLOUD:
        threading.Thread(target=loop, daemon=True, name="envio").start()


def send_new(now: bool = False) -> bool:
    """Manda lo que el celular todavía no tiene. `now`: terminó una tarea o se cierra la app. Si no, junta lo de unos minutos."""
    global _retry_at
    with _turn:
        settings, clock = db.get_settings(), time.monotonic()
        if config.IS_CLOUD or not settings.get("cloud_auto_sync", True) or not all(cloud_configured(settings)) \
                or db.data_revision() == _sent or clock < _retry_at or not now and clock - _last < EVERY:
            return False
        try:
            _sync(lambda _m: None)
        except Exception as exc:
            _retry_at = clock + RETRY
            config.note(f"no se pudo mandar lo nuevo al celular, se reintenta en {RETRY // 60} minutos: {type(exc).__name__} {str(exc)[:160]}")
            return False
        return True


def sync_with_cloud(log: Callable[[str], None] = lambda _m: None, *,
                    radar_only: bool = False, destination: tuple[str, str] | None = None) -> dict:
    """Sincroniza en 2 vías este PC con el servidor nube (Render + Supabase)."""
    with _turn:
        return _sync(log, radar_only, destination)


def _sync(log: Callable[[str], None], radar_only: bool = False, destination: tuple[str, str] | None = None) -> dict:
    global _sent, _last, _retry_at
    if config.IS_CLOUD:
        raise RuntimeError("Este servidor ya es la instancia nube.")
    settings = db.get_settings()
    url, token = cloud_configured(settings)
    if destination is not None and (url, token) != destination:
        raise RuntimeError("Cambió el destino de sincronización. Repite la solicitud.")
    if not url or not token:
        raise ValueError("Configura la URL de producción y el Sync Token en Ajustes → Sincronización Nube.")
    if not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise ValueError("La URL de producción debe usar HTTPS.")

    headers = {"X-Hub-Sync-Token": token}
    existing_photo_keys: set[str] = set()
    pulled_changes = 0

    with httpx.Client(timeout=90, verify=photos._ssl_context()) as client:
        # 1) PULL desde la nube (cambios hechos en el celular)
        log("Sincronización nube: leyendo cambios hechos desde el celular…")
        r_pull = client.get(f"{url}/api/sync/pull", headers=headers)
        if r_pull.status_code == 401:
            raise RuntimeError("Sync Token inválido o rechazado por producción.")
        if r_pull.status_code != 200:
            raise RuntimeError(f"La nube respondió {r_pull.status_code} al leer cambios.")
        pulled = r_pull.json()
        pull_db = pulled.get("cloud_db") or {}
        if pull_db.get("enabled") and pull_db.get("last_error"):
            log(f"  ⚠ Aviso de BD en nube (Supabase): {pull_db['last_error']}")
        existing_photo_keys = set(pulled.get("existing_photo_keys") or [])
        pulled_changes = _apply_pulled_edits_locally(pulled)

        def photo(key: str) -> bytes | None:
            r = client.get(f"{url}/api/sync/photo", params={"key": key}, headers=headers)
            return r.content if r.status_code == 200 else None

        if n := _phone_photos(photo, existing_photo_keys):
            log(f"  {n} fotos que subiste desde el celular.")
        if pulled_changes:
            _after_pull(pulled, log)
            log(f"  Importados {pulled_changes} cambios desde el celular.")

        # 2) Preparar snapshot para PUSH (solo ámbito activo + miniaturas WebP faltantes)
        revision = db.data_revision()
        scope = "" if config.INTERNATIONAL_ENABLED else "local"
        have = pulled.get("received") or {}  # qué versión tiene la nube de cada aviso
        listings = db.list_listings(scope=scope, limit=5000, show_hidden=True)
        # Lo que dejó de ser una guitarra (lo corregiste tú, o se vio en sus fotos) viaja una vez más: si no, seguiría en la lista del celular.
        listings += [l for l in db.list_listings(scope=scope, limit=5000, show_hidden=True, discarded=True) if l["id"] in have]
        listings += db.list_listings(scope=scope, limit=5000, show_hidden=True, hardware=True)
        fichas_map = {k: v for k, v in db.get_fichas().items() if k != "_portero"}
        if radar_only:
            listings = [l for l in listings if l["source"] in ("facebook", "mercadolibre")]
        models_list = [] if radar_only else db.list_models(limit=2000)
        searches_list = [] if radar_only else db.list_searches()
        trades_rows, own_marks = _settled_trades()
        if radar_only:  # sin ajustes, búsquedas ni permutas: tampoco viajan sus marcas
            trades_rows, own_marks = [], {k: v for k, v in own_marks.items() if k[0] in "ln"}
        send_settings = {} if radar_only else {k: v for k, v in db.get_settings().items() if k not in _LOCAL_ONLY_SETTINGS}
        photos_payload = [] if radar_only else _own_photos(send_settings.get("my_guitars") or [], existing_photo_keys)

        # Exporta miniaturas WebP de las mejores 140 guitarras de Facebook que aún no estén en la nube
        fb_top = [l for l in listings if l.get("source") == "facebook" and not l.get("hidden") and not (l.get("attributes") or {}).get("Vendido") and l.get("photos")]
        fb_top.sort(key=lambda l: (-(1 if l.get("favorite") else 0), -(l.get("ai_score") or 0)))
        fb_added = 0
        for l in fb_top[:140]:
            cover_url = l["photos"][0]
            pkey = photos.photo_key(cover_url)
            if pkey in existing_photo_keys:
                continue
            exported = photos.export_webp_thumb(cover_url, side=720)
            if exported:
                k, ctype, raw = exported
                photos_payload.append({"key": k, "ctype": ctype, "b64": base64.b64encode(raw).decode("ascii")})
                fb_added += 1
                if fb_added >= 60:  # por lote para mantener subidas rápidas (<1.5 MB)
                    break

        # La nube dice qué versión tiene de cada aviso. Si no lo informa (servidor antiguo o base nueva) va todo.
        their_marks = pulled.get("marks") or {}
        touched = {k[2:].rsplit(":", 1)[0] for k, v in own_marks.items() if k.startswith("l:") and (their_marks.get(k) or [""])[0] != v[0]}
        changed = [l for l in listings if have.get(l["id"]) != listing_hash(l) or l["id"] in touched]
        sending = {l["id"] for l in changed}
        payload = {
            "marks": own_marks,
            "listings": changed,
            "last_seen": {l["id"]: l["last_seen"] for l in listings if l["id"] not in sending and l.get("last_seen")},
            "fichas": fichas_map,
            "models": models_list,
            "searches": searches_list,
            "trades": trades_rows,
            "settings": send_settings,
            "photos": photos_payload,
        }
        gz = gzip.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), compresslevel=6)
        log(f"Subiendo {len(changed)} avisos nuevos o con cambios de {len(listings)}, {len(models_list)} modelos y {len(photos_payload)} fotos ({len(gz) // 1024} KB gzip)…")
        r_push = client.post(
            f"{url}/api/sync/push",
            content=gz,
            headers={**headers, "Content-Type": "application/json", "Content-Encoding": "gzip"},
        )
        if r_push.status_code != 200:
            raise RuntimeError(f"La nube respondió {r_push.status_code} al subir datos: {r_push.text[:160]}")
        res = r_push.json()
        if res.get("cloud_db_enabled") and not res.get("persisted_cloud_db"):
            err = res.get("cloud_db_error") or "Error desconocido guardando snapshot en Supabase Postgres."
            raise RuntimeError(
                f"Los datos llegaron a Render, pero NO se guardaron en Supabase Postgres (se borrarían al redesplegar). "
                f"Revisa DATABASE_URL en Render. Detalle: {err}"
            )

    with db._lock:
        same = db.data_revision() == revision  # lo que cambió mientras se enviaba queda para la próxima vez
        db.update_settings({"cloud_last_sync": db.now()})
        if not radar_only:
            _sent, _last = db.data_revision() if same else "", time.monotonic()
        _retry_at = 0.0
    pg_note = " · respaldado en Supabase ✓" if res.get("persisted_cloud_db") else ""
    msg = (
        f"Nube sincronizada: {res.get('listings', 0)} avisos subidos, {res.get('photos', 0)} fotos nuevas, "
        f"{pulled_changes} cambios traídos del celular{pg_note}."
    )
    log(msg)
    return {**res, "pulled": pulled_changes, "message": msg}
