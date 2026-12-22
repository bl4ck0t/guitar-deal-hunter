"""Sincronización bidireccional PC ↔ Nube (Render + Supabase).

Tu PC corre los scrapers de Facebook, la extensión de Mercado Libre y la IA con `agy`.
Este módulo sincroniza en 2 pasos seguros sobre HTTPS (token `X-Hub-Sync-Token`):
  1. PULL desde la nube: trae notas, favoritos, etapas, precios editados y preferencias
     que cambiaste desde tu celular para no perder nada.
  2. PUSH hacia la nube (comprimido con gzip): sube avisos vigentes, puntajes, fichas,
     modelos y miniaturas WebP incrementales de las mejores guitarras de Facebook.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
from typing import Callable

import httpx

from . import cloud_store, config, db, photos

_USER_SETTINGS_SYNC = (
    "buyer_profile",
    "budget_max_clp",
    "trade_max_clp",
    "my_guitars",
    "my_roles",
    "fb_city",
)
_LOCAL_ONLY_SETTINGS = {
    "cloud_url",
    "cloud_sync_token",
    "cloud_auto_sync",
    "cloud_last_sync",
    "cloud_ai_bridge", "mobile_refresh_enabled", "chatgpt_enabled", "claude_enabled", "llm_provider",
    "prefer_claude_via_google", "legacy_cli_fallback",
    "headless",
}


def _merge_threads(a: list[dict], b: list[dict]) -> list[dict]:
    """Une dos hilos de notas sin duplicar mensajes (por `id`), ordenados por fecha."""
    by_id: dict[str, dict] = {}
    for entry in [*(a or []), *(b or [])]:
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            continue
        eid = str(entry.get("id") or f"{entry.get('role')}:{entry.get('at')}:{entry.get('text')[:24]}")
        by_id[eid] = entry
    merged = sorted(by_id.values(), key=lambda e: str(e.get("at") or ""))
    return merged[-40:]


def _merge_price_history(a: list[dict], b: list[dict]) -> list[dict]:
    seen: dict[tuple[str, int], dict] = {}
    for item in [*(a or []), *(b or [])]:
        if not isinstance(item, dict) or not item.get("price"):
            continue
        seen[(str(item.get("at") or ""), int(item["price"]))] = {"at": item.get("at"), "price": int(item["price"])}
    return sorted(seen.values(), key=lambda x: str(x.get("at") or ""))[-30:]


# ---------------------------------------------------------------- lado servidor (Nube)
def export_pull_payload() -> dict:
    """Exporta desde la nube los cambios hechos por el usuario (desde el celular) + fotos ya cacheadas."""
    c = db.conn()
    rows = c.execute(
        """SELECT id, favorite, hidden, stage, kind_user, notes, note_thread, price, price_history, last_seen
           FROM listings
           WHERE favorite=1 OR hidden=1 OR stage IS NOT NULL OR kind_user IS NOT NULL
              OR TRIM(COALESCE(notes, '')) != ''
              OR (note_thread IS NOT NULL AND note_thread NOT IN ('', '[]'))
              OR json_array_length(COALESCE(price_history, '[]')) > 1"""
    ).fetchall()
    edits = []
    for r in rows:
        d = db._row(r)
        if d:
            edits.append(d)
    settings = db.get_settings()
    user_settings = {k: settings.get(k) for k in _USER_SETTINGS_SYNC if k in settings}
    model_prefs = db.list_models(only_prefs=True, limit=200)
    return {
        "at": db.now(),
        "edits": edits,
        "received": received_hashes(),
        "model_prefs": model_prefs,
        "settings": user_settings,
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
            merged_thread = _merge_threads(
                db.get_note_thread(existing) if existing else [],
                item.get("note_thread") or [],
            )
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
                "favorite": 1 if (item.get("favorite") or (existing and existing.get("favorite"))) else 0,
                "hidden": 1 if (item.get("hidden") or (existing and existing.get("hidden"))) else 0,
                "notes": merged_notes,
                "note_thread": json.dumps(merged_thread, ensure_ascii=False),
                "ai": json.dumps(item["ai"], ensure_ascii=False) if item.get("ai") is not None else None,
                "ai_score": item.get("ai_score"),
                "ai_stale": 1 if item.get("ai_stale") else 0,
                "ranked_at": item.get("ranked_at"),
                "kind": item.get("kind") or "guitarra",
                "kind_user": item.get("kind_user") or (existing.get("kind_user") if existing else None),
                "stage": item.get("stage") or (existing.get("stage") if existing else None),
                "seen": json.dumps(item["seen"], ensure_ascii=False) if item.get("seen") is not None else None,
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
                if abs(float(m.get("user_nota") or 0)) > 0 or m.get("user_discard"):
                    db.set_model_preference(
                        m["key"],
                        user_nota=float(m.get("user_nota") or 0),
                        user_reason=str(m.get("user_reason") or ""),
                        user_discard=bool(m.get("user_discard")),
                        std_name=str(m.get("std_name") or ""),
                        brand=m.get("brand"),
                        model=m.get("model"),
                    )

        if searches_list:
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
                if tid is not None and isinstance(data, dict):
                    c.execute(
                        "INSERT OR REPLACE INTO trades(id, data, at) VALUES (?,?,?)",
                        (int(tid), json.dumps(data, ensure_ascii=False), t.get("at") or db.now()),
                    )

        clean_settings = {k: v for k, v in in_settings.items() if k in config.DEFAULT_SETTINGS and k not in _LOCAL_ONLY_SETTINGS}
        clean_settings["cloud_last_sync"] = db.now()
        for k, v in clean_settings.items():
            c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (k, json.dumps(v)))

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
def _apply_pulled_edits_locally(pulled: dict) -> int:
    """Aplica en el PC los cambios hechos desde el celular (notas, favoritos, etapas, precios)."""
    changed = 0
    for e in pulled.get("edits") or []:
        lid = e.get("id")
        local = db.get_listing(lid) if lid else None
        if not local:
            continue
        upd: dict = {}
        if e.get("favorite") and not local.get("favorite"):
            upd["favorite"] = True
        if e.get("hidden") and not local.get("hidden"):
            upd["hidden"] = True
        if e.get("stage") and e.get("stage") != local.get("stage") and (e.get("last_seen") or "") >= (local.get("last_seen") or ""):
            upd["stage"] = e["stage"]
        if e.get("kind_user") and not local.get("kind_user"):
            upd["kind_user"] = e["kind_user"]
        merged_thread = _merge_threads(db.get_note_thread(local), e.get("note_thread") or [])
        if merged_thread != db.get_note_thread(local):
            upd["note_thread"] = merged_thread
            upd["notes"] = db.sync_notes_text(merged_thread)
        if upd:
            db.update_listing(lid, **upd)
            changed += 1
        # Precio editado manualmente en el celular
        cloud_hist = e.get("price_history") or []
        local_hist = local.get("price_history") or []
        if cloud_hist and (not local_hist or str(cloud_hist[-1].get("at") or "") > str(local_hist[-1].get("at") or "")):
            new_p = cloud_hist[-1].get("price")
            if new_p and new_p != local.get("price"):
                db.update_price(lid, int(new_p))
                changed += 1

    for m in pulled.get("model_prefs") or []:
        if m.get("key") and (abs(float(m.get("user_nota") or 0)) > 0 or m.get("user_discard")):
            db.set_model_preference(
                m["key"],
                user_nota=float(m.get("user_nota") or 0),
                user_reason=str(m.get("user_reason") or ""),
                user_discard=bool(m.get("user_discard")),
                std_name=str(m.get("std_name") or ""),
                brand=m.get("brand"),
                model=m.get("model"),
            )
    return changed


def listing_hash(item: dict) -> str:
    """Huella de un aviso sin lo que cambia en cada búsqueda."""
    body = {k: v for k, v in item.items() if k not in ("last_seen", "queries")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def received_hashes() -> dict[str, str]:
    with db._lock:
        return dict(db.conn().execute("SELECT s.id, s.hash FROM sync_seen s JOIN listings l ON l.id=s.id").fetchall())


def cloud_configured(settings: dict | None = None) -> tuple[str, str]:
    s = settings or db.get_settings()
    url = str(s.get("cloud_url") or os.environ.get("GUITAR_HUB_CLOUD_URL") or "").strip().rstrip("/")
    token = str(s.get("cloud_sync_token") or os.environ.get("GUITAR_HUB_SYNC_TOKEN") or "").strip()
    return url, token


def sync_with_cloud(log: Callable[[str], None] = lambda _m: None, *,
                    radar_only: bool = False, destination: tuple[str, str] | None = None) -> dict:
    """Sincroniza en 2 vías este PC con el servidor nube (Render + Supabase)."""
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
        if pulled_changes:
            from . import jobs

            jobs.recompute()
            log(f"  Importados {pulled_changes} cambios desde el celular.")

        # 2) Preparar snapshot para PUSH (solo ámbito activo + miniaturas WebP faltantes)
        scope = "" if config.INTERNATIONAL_ENABLED else "local"
        listings = db.list_listings(scope=scope, limit=5000, show_hidden=True)
        fichas_map = db.get_fichas()
        if radar_only:
            listings = [l for l in listings if l["source"] in ("facebook", "mercadolibre")]
        models_list = [] if radar_only else db.list_models(limit=2000)
        searches_list = [] if radar_only else db.list_searches()
        trades_rows = [] if radar_only else [{"id": t["id"], "at": t["at"], "data": db.get_trade(t["id"])} for t in db.list_trades()]
        send_settings = {} if radar_only else {k: v for k, v in db.get_settings().items() if k not in _LOCAL_ONLY_SETTINGS}

        # Exporta primero fotos locales de «Mi setup» (nunca se pierden en la nube / celular)
        from . import misetup

        photos_payload = []
        setup_dir = None if radar_only else misetup._photo_dir()
        if setup_dir and setup_dir.is_dir():
            for g in send_settings.get("my_guitars") or []:
                for fname in misetup._own_photo_names(g):
                    skey = f"setup:{fname}"
                    if skey in existing_photo_keys:
                        continue
                    fp = setup_dir / fname
                    if not fp.is_file():
                        continue
                    try:
                        from io import BytesIO
                        from PIL import Image

                        with Image.open(fp) as im:
                            im = im.convert("RGB")
                            im.thumbnail((1440, 1440))
                            buf = BytesIO()
                            im.save(buf, "WEBP", quality=82, method=4)
                        raw = buf.getvalue()
                        if 500 <= len(raw) <= 380_000:
                            photos_payload.append({"key": skey, "ctype": "image/webp", "b64": base64.b64encode(raw).decode("ascii")})
                    except Exception:
                        continue

        # Exporta también fotos locales de Permutas (`hub-data/permutas/<tid>/*`) para verlas en la nube/celular.
        trades_dir = config.DATA_DIR / "permutas"
        if not radar_only and trades_dir.is_dir():
            for td in sorted(trades_dir.iterdir()):
                if not td.is_dir() or not td.name.isdigit():
                    continue
                for fp in sorted(td.iterdir()):
                    if not fp.is_file() or fp.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
                        continue
                    pkey = f"permuta:{td.name}/{fp.name}"
                    if pkey in existing_photo_keys:
                        continue
                    try:
                        from io import BytesIO
                        from PIL import Image

                        with Image.open(fp) as im:
                            im = im.convert("RGB")
                            im.thumbnail((1440, 1440))
                            buf = BytesIO()
                            im.save(buf, "WEBP", quality=82, method=4)
                        raw = buf.getvalue()
                        if 500 <= len(raw) <= 380_000:
                            photos_payload.append({"key": pkey, "ctype": "image/webp", "b64": base64.b64encode(raw).decode("ascii")})
                    except Exception:
                        continue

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
        have = pulled.get("received") or {}
        changed = [l for l in listings if have.get(l["id"]) != listing_hash(l)]
        sending = {l["id"] for l in changed}
        payload = {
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

    db.update_settings({"cloud_last_sync": db.now()})
    pg_note = " · respaldado en Supabase ✓" if res.get("persisted_cloud_db") else ""
    msg = (
        f"Nube sincronizada: {res.get('listings', 0)} avisos subidos, {res.get('photos', 0)} fotos nuevas, "
        f"{pulled_changes} cambios traídos del celular{pg_note}."
    )
    log(msg)
    return {**res, "pulled": pulled_changes, "message": msg}
