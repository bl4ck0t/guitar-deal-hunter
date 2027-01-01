"""Tareas en segundo plano: buscar → leer detalle → rankear con Claude.

Una tarea a la vez (los navegadores y Claude son lentos y no conviene saturarlos).
La UI consulta /api/job para mostrar el progreso.
"""
from __future__ import annotations

import re
import threading
import time
import traceback
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from statistics import median
from typing import Callable

from . import config, db, deal, fichas, imports, market_study, mejoras, model_cache, portero, ranker, relevance, revision, scoring, sync, tasacion, vara
from .photos import fetch_cached
from .scrapers import SCRAPERS, SourceBlocked
from .scrapers.common import Cancelled

_lock = threading.Lock()
_job: dict | None = None
_history: list[dict] = []
_cancel = threading.Event()


def current() -> dict | None:
    return _job


def history() -> list[dict]:
    return _history[-10:]


def busy() -> bool:
    return bool(_job and _job["status"] == "running")


def cancel() -> bool:
    """Detiene la tarea en curso. Lo ya encontrado y analizado queda guardado."""
    if not busy():
        return False
    _cancel.set()
    ranker.kill_running()
    return True


def check_cancel() -> None:
    if _cancel.is_set():
        raise Cancelled()


def progress(done: int, total: int, label: str = "") -> None:
    if _job:
        _job["progress"] = {"done": done, "total": total, **({"label": label} if label else {})}


def _log_level(msg: str) -> str:
    low = msg.lstrip().lower()
    if low.startswith(("error", "traceback", "origen:", "✖", "❌")):
        return "error"
    if low.startswith(("⚠", "aviso", "detenido")):
        return "warn"
    if low.startswith(("✓", "listo", "estudio de mercado guardado", "tasación lista")):
        return "ok"
    if low.startswith(("[", "iniciando", "buscando", "investigador", "tasador", "estudio de mercado", "recalculando", "verificando")):
        return "step"
    return "info"


def _error_origin(exc: BaseException) -> str:
    tb = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ else []
    if not tb:
        return ""
    hub_frames = [f for f in tb if "hub" in f.filename.replace("\\", "/")]
    frame = hub_frames[-1] if hub_frames else tb[-1]
    fname = frame.filename.replace("\\", "/").split("/")[-1]
    code = f" → {frame.line.strip()}" if frame.line else ""
    return f"Origen: {fname}:{frame.lineno} en {frame.name}(){code}"


def start(kind: str, label: str, fn: Callable[[Callable[[str], None]], dict]) -> dict:
    global _job
    with _lock:
        if busy():
            raise RuntimeError("Ya hay una tarea en curso.")
        _job = dict(kind=kind, label=label, status="running", log=[], result=None, progress=None,
                    started=datetime.now(timezone.utc).isoformat(timespec="seconds"), finished=None)
        job = _job
        _cancel.clear()

    t_start = time.monotonic()

    def _append(msg: str, lvl: str | None = None) -> None:
        text = str(msg or "").rstrip()
        if not text:
            return
        job["log"].append({"t": datetime.now().strftime("%H:%M:%S"), "lvl": lvl or _log_level(text), "msg": text})
        job["log"] = job["log"][-400:]

    def log(msg: str) -> None:
        check_cancel()
        _append(msg)

    _append(f"Iniciando «{label}»…", "step")

    def runner():
        try:
            job["result"] = fn(log)
            job["status"] = "done"
            elapsed = time.monotonic() - t_start
            _append(f"✓ Tarea completada en {elapsed:.1f} s.", "ok")
        except BaseException as exc:  # se muestra en la UI
            if _cancel.is_set():
                job["status"], job["result"] = "cancelled", {}
                _append("Detenido por el usuario. Lo avanzado quedó guardado.", "warn")
            else:
                traceback.print_exc()
                origin = _error_origin(exc)
                _append(f"Error ({type(exc).__name__}): {exc}", "error")
                if origin:
                    _append(origin, "error")
                job["status"], job["result"] = "error", {"error": str(exc), **({"origin": origin} if origin else {})}
        finally:
            ranker.stopping.clear()
            job["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _history.append({
                **{k: job[k] for k in ("kind", "label", "status", "started", "finished", "result")},
                "log": job["log"][-100:],
            })
            sync.task_done.set()  # lo nuevo sale al celular sin esperar a la próxima búsqueda

    threading.Thread(target=runner, daemon=True, name=f"job-{kind}").start()
    return job


# ---------------------------------------------------------------- pasos
LABELS = {"facebook": "Facebook", "mercadolibre": "Mercado Libre"}


def _outdate(ai: dict) -> None:
    """Un texto ya escrito costó cuota: no se borra, se avisa que quedó atrás y la persona decide si lo actualiza."""
    if ai.get("analysis"):
        ai["analysis_old"] = True


def _names_guitar(title: str | None) -> bool:
    from .relevance import _BRAND, _NOUN, normalize
    t = normalize(title)
    return bool(_NOUN.search(t) or _BRAND.search(t))


# Lo que dejaron tus notas: ninguna evaluación nueva lo borra.
FROM_NOTES = ("confirmado", "supuesto", "version", "notas_leidas", "releer")


def _with_facts(ai: dict) -> dict:
    """La marca, el modelo y el país que confirmaste mandan sobre los que ponga cualquier agente."""
    said = ai.get("confirmado") or {}
    return {**ai, **{field: said[k] for k, field in (("marca", "brand"), ("modelo", "model"), ("origen", "origin")) if said.get(k)}}


def _confirm(row: dict, ai: dict, facts: dict) -> tuple[dict, dict | None]:
    """Aplica a la evaluación los datos que afirmaste en tus notas. Devuelve la evaluación y lo visto en fotos ya corregido (None si no cambia).
    Otra versión del mismo código, hecha en otro país, pasa a tener su propia ficha y sus propios precios."""
    facts = {k: v for k, v in facts.items() if v}
    if facts.get("modelo") and scoring.build_key(facts.get("marca") or ai.get("brand"), facts["modelo"]) == scoring.build_key(ai.get("brand"), ai.get("model")) \
            and "modelo" not in (ai.get("confirmado") or {}):
        facts.pop("modelo")  # el mismo modelo escrito de otra forma no es una corrección
    ai = {**ai, "notas_leidas": 1}
    if facts == (ai.get("confirmado") or {}):
        return ai, None
    if not facts:
        return _forget_facts(row, ai)
    seen, was = row.get("seen") or {}, ai.get("supuesto") or {"ai": {k: v for k, v in ai.items() if k not in FROM_NOTES}, "seen": row.get("seen")}
    new = _with_facts({**{k: v for k, v in ai.items() if k not in (*DECISION, "key", "version", "revisiones", "questions_for_seller")}, "confirmado": facts, "supuesto": was})
    if facts.get("origen"):
        base = scoring.model_key(new)
        sheet = (db.get_fichas([base]).get(base) if base else None) or {}
        known = revision.countries(sheet.get("origen") if sheet.get("ok") and sheet.get("origen") else was["ai"].get("origin"))
        mine = revision.countries(facts["origen"]) or {scoring._norm_ascii(facts["origen"]).strip()}
        if known and known != mine:
            new["version"] = re.sub(r"[^a-z]+", "-", scoring._norm_ascii(sorted(mine)[0])).strip("-")
    if ai.get("verified"):
        new.pop("verified")  # se evaluó suponiendo otra cosa
        new["releer"] = True
    _outdate(new)
    hard = {k: facts[k] for k in ("cuerdas", "puente", "mastil") if facts.get(k)}
    return new, {**seen, **hard, "revisado": 1, "por_ti": 1} if hard else None


def _forget_facts(row: dict, ai: dict) -> tuple[dict, dict | None]:
    """Borraste la nota que traía los datos: vuelve la evaluación que había antes de ella."""
    if not (was := ai.get("supuesto")):
        return ai, None
    back = {**was["ai"], "notas_leidas": 1}
    _outdate(back)
    hard = {k: v for k, v in (ai.get("confirmado") or {}).items() if k in ("cuerdas", "puente", "mastil")}
    now = row.get("seen") or {}
    return back, (was.get("seen") or {}) if hard and all(now.get(k) == v for k, v in hard.items()) else None


def _keep_note(listing: dict, old: dict, res: dict) -> dict:
    """Tu nota ya la interpretó el agente que te respondió: al evaluar de nuevo se mantiene su efecto, no se vuelve a interpretar."""
    was, before, new = old.get("parts") or {}, old.get("before_note"), res.get("parts")
    thread = db.get_note_thread(listing)
    unread = next((e.get("role") == "user" for e in reversed(thread) if e.get("role") == "user" or e.get("llm")), False)
    if not before or not new or unread:  # sin nota, o la última todavía no tiene respuesta
        return res
    parts = {**new, "nota": was.get("nota") or 0.0, "sin_permuta": bool(new.get("sin_permuta") or was.get("sin_permuta")),
             "est": min(new["est"], was["est"]) if was.get("est", 10) < before.get("est", 10) else new["est"]}
    if was.get("descartada"):
        parts |= {"descartada": True, "tope": min(30, 30 if new.get("tope") is None else new["tope"])}
    return imports.apply_scoring({**res, "parts": parts, "before_note": {**new, "nota": 0.0}}, listing, db.get_settings())


def _save_ai(listing: dict, res: dict) -> None:
    if res.get("verdict") == "no_es_guitarra" and listing.get("kind") == "guitarra" and not listing.get("description") \
            and (listing.get("gate") == "si" or _names_guitar(listing.get("title"))) and not res.get("confirmado_por"):
        # Solo con el título no se descarta si el título nombra una guitarra: queda a la espera de leer la descripción.
        # Si el título no nombra ninguna («2025 Ford Ranger»), Claude tiene razón y se descarta al tiro.
        res = {**res, "verdict": "sin_datos", "score": 25, "dijo_no_guitarra": True}
    old = listing.get("ai") or {}
    res = _with_facts({**res, **{k: old[k] for k in (*FROM_NOTES, "fondo") if k in old}})  # fondo: el sello de catalogo.py
    if old.get("identification") and not res.get("identification"):
        res = {**res, "identification": old["identification"]}
    if old.get("analysis"):
        res = {**res, "analysis": old["analysis"], "analysis_old": True}
    if old.get("revisiones"):  # dudas que el orquestador ya mandó a resolver
        res = {**res, "revisiones": old["revisiones"]}
    if old.get("questions_for_seller") and not res.get("questions_for_seller"):
        res = {**res, "questions_for_seller": old["questions_for_seller"]}
    res = {**_keep_note(listing, old, res)}
    ficha = ficha_of(res)
    ranker.scrub(res, ranker.facts_of(listing, ficha, res.get("seen")))  # ningún texto contradice lo comprobado
    std_name, display_title = scoring.standardize_name({**listing, "ai": res}, ficha)
    if std_name:
        res["std_name"] = std_name
    else:
        res.pop("std_name", None)
    if display_title:
        res["display_title"] = display_title
    else:
        res.pop("display_title", None)
    db.update_listing(listing["id"], ai=res, ai_score=float(res.get("score") or 0), ai_stale=False, ranked_at=res["at"])


def scrub_all() -> int:
    """Limpia los textos ya guardados que contradicen lo comprobado. Sin Claude."""
    n = 0
    for l in db.list_listings(limit=5000):
        ai = l.get("ai")
        if not ai:
            continue
        fixed = {**ai, **{k: list(ai[k]) for k in ("pros", "cons", "red_flags", "questions_for_seller") if isinstance(ai.get(k), list)}}
        ranker.scrub(fixed, ranker.facts_of(l, ficha_of(ai), ai.get("seen")))
        if fixed != ai:
            db.update_listing(l["id"], ai=fixed)
            n += 1
    return n


def rank_pending(log, ids: list[str] | None = None, scope: str = "") -> dict:
    settings = db.get_settings()
    todo = db.listings_to_rank(ids=ids, scope=scope)
    if not todo:
        log("No hay avisos pendientes de análisis.")
        return {"ranked": 0}
    count = [0]
    progress(0, len(todo))

    def on_result(listing: dict, res: dict) -> None:
        check_cancel()
        _save_ai(listing, res)
        count[0] += 1
        progress(count[0], len(todo))

    t0 = time.time()
    # Lo ya verificado no vuelve al filtro barato: si cambió el aviso, se verifica de nuevo.
    again = [l for l in todo if (l.get("ai") or {}).get("verified")]
    quick = {**settings, "claude_model": settings.get("quick_model") or "gemini-4-hydrogen-low"}
    rest = [l for l in todo if l not in again]

    # Caché persistente de modelos: avisos nuevos de modelos ya conocidos se puntúan al instante (0 cuota IA).
    cached_n = plain_n = 0
    to_llm: list[dict] = []
    if rest:
        from . import scout
        catalog = db.get_models_map()
        p_hash = model_cache.profile_hash(settings)
        _, sheets_m, asks_m, rate_m, factor_m, _ = _market()
        for l in rest:
            if not l.get("ai") and (entry := model_cache.match_cached_model(l, catalog, p_hash)):
                ai_cached = model_cache.build_cached_ai(l, entry, settings, rate=rate_m, market_factor=factor_m)
                _save_ai(l, ai_cached)
                db.bump_model_hit(entry["key"])
                if abs(float(entry.get("user_nota") or 0)) > 0 or entry.get("user_discard"):
                    reason = entry.get("user_reason") or "tu preferencia sobre este modelo"
                    db.upsert_auto_note(
                        l["id"],
                        f"model:{entry['key']}",
                        f"Aplicado automáticamente desde tu preferencia para «{entry.get('std_name') or entry['key']}»: «{reason}».",
                        llm="Auto · biblioteca de modelos",
                        delta_nota=int(round(float(entry.get("user_nota") or 0))),
                    )
                cached_n += 1
                count[0] += 1
                progress(count[0], len(todo))
            elif ids is None and (l.get("ai") or {}).get("verdict") in (None, "sin_datos") and scout.plain(l):
                _save_ai(l, scout.plain_ai(l, settings))
                plain_n += 1
                count[0] += 1
                progress(count[0], len(todo))
            else:
                to_llm.append(l)
        if cached_n:
            log(f"Caché de modelos: {cached_n} avisos puntuados al instante (0 cuota IA)" + (f"; enviando {len(to_llm)} a la IA…" if to_llm else "."))

        if plain_n:
            log(f"{plain_n} avisos económicos sin marca ni modelo reconocible quedaron abajo sin gastar IA.")

    n = cached_n + plain_n + (ranker.rank_all(to_llm, quick, on_result, log) if to_llm else 0)
    n += verify_listings(log, again, lean=ids is None)
    log(f"Listo: {n} avisos analizados en {round(time.time() - t0)} s" + (f" ({cached_n} desde caché)." if cached_n else "."))
    recompute()
    return {"ranked": n, "cached": cached_n}


def ficha_of(ai: dict | None) -> dict | None:
    return db.get_fichas([key]).get(key) if (key := scoring.model_key(ai)) else None


def _market() -> tuple[dict[str, str], dict[str, dict], dict[str, list[int]], float, float, list[dict]]:
    """(modelo de cada aviso local, fichas, precios pedidos en Chile por modelo, dólar, factor Chile/afuera, avisos locales)."""
    raw = db.get_fichas()
    key_of, asks, sheets, seen = {}, {}, {}, {}
    rows = db.list_listings(limit=5000, show_hidden=True, source="local")  # los costos de importación no distorsionan el mercado local chileno
    for l in rows:
        if key := scoring.model_key(l.get("ai")):
            sheet = raw.get(key)
            key = key_of[l["id"]] = fichas.canon(key, sheet)
            if sheet:
                sheets.setdefault(key, sheet)
            fichas.add_ask(asks, seen, key, l)
    rate = fichas.dollar()
    # Incorpora también fichas investigadas de modelos internacionales.
    for fk, fv in raw.items():
        if fk.startswith("_"):
            continue
        ck = fichas.canon(fk, fv)
        cur = sheets.get(ck)
        if cur is None or (not cur.get("precios_at") and fv.get("precios_at")):
            sheets[ck] = fv
    tasacion.attach(sheets)
    return key_of, sheets, asks, rate, fichas.market_factor(sheets, asks, rate), rows


def market_value(key: str) -> dict:
    """Valor de un modelo cualquiera (también de una guitarra que no está publicada), con avisos de Chile y una foto si la hay."""
    key_of, sheets, asks, rate, factor, rows = _market()
    study = market_study.get_study(rows)
    sheet = db.get_fichas([key]).get(key)
    canon = fichas.canon(key, sheet)
    mine = [l for l in rows if key_of.get(l["id"]) == canon]
    photo = next((l["photos"][0] for l in sorted(mine, key=lambda l: -(l.get("ai_score") or 0)) if l.get("photos")), None)
    return {
        "value": fichas.value({**(sheets.get(canon) or {}), **(sheet or {})}, asks.get(canon, []), rate, factor, study=study, model_key=canon),
        "asks": len(asks.get(canon, [])),
        "photo": photo,
    }


def _model_values() -> tuple[dict[str, str], dict[str, dict], dict[str, dict]]:
    """(modelo de cada aviso, fichas, valor de cada modelo con su respaldo)."""
    key_of, sheets, asks, rate, factor, rows = _market()
    study = market_study.get_study(rows)
    keys = set(key_of.values()) | set(sheets.keys())
    values = {
        k: v
        for k in keys
        if (k in sheets or len(asks.get(k, [])) >= 3)
        and (v := fichas.value(sheets.get(k), asks.get(k, []), rate, factor, study=study, model_key=k))
    }
    return key_of, sheets, values


def run_market_study_job(log) -> dict:
    """Ejecuta el agente de estudio de mercado global y recalcula los precios justos con las nuevas bandas."""
    settings = db.get_settings()
    res = market_study.run_study(settings, log)
    if res.get("ok"):
        log("Recalculando precios justos con el estudio actualizado…")
        recompute()
    return res


def reprice_listing(lid: str, log=lambda _msg: None) -> dict:
    """Economista + Tasador para un aviso específico: fuerza búsqueda fresca de ventas usadas + precio nueva en tienda y recalcula."""
    row = db.get_listing(lid)
    if not row:
        raise ValueError("Aviso no encontrado.")
    settings = db.get_settings()
    ai = row.get("ai") or {}
    key = scoring.model_key(ai)
    if not key:
        raise ValueError("Este aviso aún no tiene marca y modelo identificados; pulsa «Investigar y verificar» primero.")
    progress(0, 3, "Revisando ficha")
    sheet = db.get_fichas([key]).get(key)
    if not fichas.fresh(sheet) or not (sheet or {}).get("ok"):
        log(f"Investigador: buscando ficha técnica de «{ai.get('brand') or ''} {ai.get('model') or row['title'][:50]}»…")
        got = ranker.research([{"m": 0, "marca": ai.get("brand") or "", "modelo": ai.get("model") or row["title"][:60], "titulos": [row["title"][:90]]}], settings).get(0)
        if got:
            db.merge_ficha(key, got)
            sheet = db.get_fichas([key]).get(key)
    if not (sheet or {}).get("ok"):
        raise ValueError("No se encontraron fuentes confiables del modelo para re-tasarlo.")

    progress(1, 3, "Tasando ventas usadas y tienda nueva")
    log(f"Economista · re-tasando «{sheet.get('nombre') or key}» (ventas usadas + precio nueva en tienda Chile/global)…")
    got_p = fichas.reprice(key, sheet, [row["title"][:90]], settings, log)

    progress(2, 3, "Recalculando precio justo y estrategia")
    recompute()
    fresh = db.get_listing(lid) or row
    new_ai = fresh.get("ai") or {}
    fair = new_ai.get("fair_price_clp")
    pb = new_ai.get("price_basis") or {}
    bits = []
    if fair:
        bits.append(f"justo ${fair:,}".replace(",", "."))
    if pb.get("nueva_clp"):
        bits.append(f"nueva tienda ${pb['nueva_clp']:,}".replace(",", ".") + (" [tope aplicado]" if pb.get("tope_nueva") else ""))
    if pb.get("segmento"):
        bits.append(f"segmento {pb['segmento']}")
    log("✓ Re-tasación lista: " + (" · ".join(bits) if bits else "sin precios nuevos encontrados") + ".")
    progress(3, 3, "Listo")
    return {"id": lid, "fair_price_clp": fair, "nuevo_clp": got_p.get("nuevo_clp"), "nuevo_usd": got_p.get("nuevo_usd"), "usd": got_p.get("usd")}


def _intl_model_values(
    sheets: dict[str, dict],
    key_of: dict[str, str],
    rows: list[dict],
    rate: float,
    factor: float,
) -> dict[str, dict]:
    """Valores usados afuera (en USD sin recargo de Chile) para avisos internacionales, usando fichas y precios USD internacionales."""
    asks_intl_usd: dict[str, list[float]] = {}
    intl_keys: set[str] = set(sheets.keys())
    for l in rows:
        if db.is_local_source(l.get("source")):
            continue
        k = key_of.get(l["id"])
        if not k:
            continue
        intl_keys.add(k)
        attrs = l.get("attributes") or {}
        imp = attrs.get("Importación") if isinstance(attrs.get("Importación"), dict) else {}
        usd = imp.get("price_usd") or attrs.get("Precio USD") or attrs.get("Precio USA USD")
        try:
            u = float(usd)
        except (TypeError, ValueError):
            continue
        if 50 <= u <= 100_000:
            asks_intl_usd.setdefault(k, []).append(u)
    return {
        k: v
        for k in intl_keys
        if (k in sheets or len(asks_intl_usd.get(k, [])) >= 3)
        and (v := fichas.value_international(sheets.get(k), asks_intl_usd.get(k, []), rate, factor))
    }


FINALIST = 72  # nota desde la que el orquestador compara una guitarra (db.finalists)


def _contender(l: dict) -> bool:
    """¿Llegaría a finalista con el mejor precio posible? El precio mueve muy pocos puntos: si ni así llega, buscarlo es plata botada."""
    ai = l.get("ai") or {}
    if not ai.get("verified"):
        return False
    b = ai.get("breakdown") or {}
    if b.get("cap") is not None and b["cap"] < FINALIST:
        return bool(l.get("favorite"))
    now = sum(v for n, v, _ in b.get("rows") or [] if n == "Precio") + sum(v for n, v in b.get("extra") or [] if n.startswith("Precio demasiado"))
    return bool(l.get("favorite")) or scoring.raw(l) - now + scoring.PRICE_MAX >= FINALIST


def verify_listings(log, rows: list[dict], *, read_missing: bool = True, lean: bool = False) -> int:
    """Contrasta avisos con la ficha investigada de su modelo, los precios reales y sus fotos.
    Con `lean` (piloto automático) el precio afuera y el recuento de cuerdas se hacen solo si la guitarra resultó candidata a finalista."""
    settings = db.get_settings()
    if not rows:
        return 0
    # La búsqueda solo trae una miniatura: antes de opinar se abre el aviso (descripción y fotos grandes). No gasta cuota.
    closed = [l for l in rows if l["source"] == "facebook" and not (l.get("has_detail") and l["photos"] and fetch_cached(l["photos"][0]))]
    if closed and read_missing:
        log(f"Abriendo {len(closed)} avisos para ver sus fotos grandes…")
        read_details(log, "facebook", closed)
        rows = [db.get_listing(l["id"]) for l in rows]
    if lean:  # al abrirlos se sabe cuáles ya no están: esos no gastan
        rows = [l for l in rows if l and not l.get("hidden") and not (l.get("attributes") or {}).get("Vendido") and (l.get("kind_user") or l.get("kind")) == "guitarra"]
        if not rows:
            return 0
    progress(0, len(rows))
    fichas.ensure(rows, settings, log, prices=not lean)
    key_of, _, values = _model_values()
    raw_key = {l["id"]: scoring.model_key(l["ai"]) for l in rows}
    known = db.get_fichas()
    by_id = {l["id"]: known.get(raw_key[l["id"]]) for l in rows}
    for l in rows:
        if l["id"] not in key_of and raw_key[l["id"]]:
            key_of[l["id"]] = fichas.canon(raw_key[l["id"]], by_id[l["id"]])

    def price_hint(v: dict | None):
        if v and fichas.mixed(v["usd"]):
            return [int(round(x * v["dolar"] * v["factor"], -4)) for x in sorted(v["usd"])]
        return v and v["valor"]

    worth = {l["id"]: price_hint(values.get(key_of.get(l["id"]))) for l in rows}
    log(f"Evaluador: {len(rows)} avisos con su ficha, precios y fotos…")
    count = [0]

    def on_result(listing: dict, res: dict) -> None:
        check_cancel()
        best = res.pop("portada", None)  # ya miró todas las fotos: de paso dice cuál es la portada
        _save_ai(listing, {**res, "key": raw_key[listing["id"]]})
        photos = listing.get("photos") or []
        if best and len(photos) > 1 and (listing.get("cover") or {}).get("n") != len(photos):
            db.update_listing(listing["id"], cover={"url": photos[best - 1], "n": len(photos), "at": db.now(), "es": "guitarra_electrica"})
        count[0] += 1
        progress(count[0], len(rows))

    # De a una: juntas cuesta lo mismo y Claude mezcla lo que ve en las fotos de una con otra.
    ranker.parallel(equipo.guarded(lambda b: ranker.verify(b, by_id, worth, settings, on_result), log, "Evaluador"), [[l] for l in rows], 4)
    recompute()
    fresh = [db.get_listing(l["id"]) for l in rows]
    top = [l for l in fresh if _contender(l)]
    if lean and top:
        fichas.ensure(top, settings, log, only_prices=True)
    equipo.observe(log, top)  # informe aparte, a ciegas, para que el orquestador detecte contradicciones: solo lo lee en las finalistas
    if again := equipo.settle_strings(log, [db.get_listing(l["id"]) for l in (top if lean else fresh)], by_id):
        log(f"Evaluador: de nuevo {len(again)} con las cuerdas ya contadas…")  # el calce depende de cuántas cuerdas tiene
        ranker.parallel(equipo.guarded(lambda b: ranker.verify(b, by_id, worth, settings, on_result), log, "Evaluador"), [[db.get_listing(i)] for i in again], 4)
        equipo.drop_lone_counts(again)
    recompute()
    log(f"Listo: {count[0]} avisos evaluados.")
    return count[0]


def analyze_top(log, limit: int | None = None, scope: str = "local", *, read_missing: bool = True) -> int:
    """Analiza a fondo lo más importante que falte (ver cola.py). Sin `limit`, respeta el tope del día."""
    from . import cola, scout
    plan = cola.plan(db.get_settings(), scope or "local", limit)
    rows = plan["rows"]
    if not rows:
        if plan["total"]:
            log(f"Análisis a fondo: {plan['total']} en cola para más adelante. {plan['why']}".strip())
        return 0
    log(f"Análisis a fondo: {len(rows)} de {plan['total']} en cola, primero las más importantes. {plan['why']}".strip())
    for x in rows:
        log(f"  «{x['row']['title'][:60]}»: {x['why']}.")
    done = 0
    if rate := [x["row"] for x in rows if x["kind"] == "evaluar"]:
        try:
            done += verify_listings(log, rate, read_missing=read_missing, lean=True)
        except BaseException:  # se cortó a medias: solo cuentan las que alcanzaron a quedar
            for l in rate:
                if ((db.get_listing(l["id"]) or {}).get("ai") or {}).get("verified"):
                    db.log_deep(l["id"])
            raise
        for l in rate:
            db.log_deep(l["id"])
    if vague := [x["row"] for x in rows if x["kind"] == "identificar"]:
        done += scout.investigate(log, selected=vague, read_missing=read_missing, lean=True, on_done=db.log_deep)["reviewed"]
    return done


DECISION = ("decision", "decision_why", "decided_price", "decided_raw", "decided_deal", "decided_rank")


def _decision_expired(l: dict, ai: dict, settings: dict) -> bool:
    """La comparación entre finalistas deja de valer si cambió algo de lo que se comparó: el precio, cómo la pagarías, tu opinión o la evaluación de la guitarra."""
    what, was, price = ai["decision"], ai.get("decided_price"), l.get("price")
    if abs(deal.points(ai.get("trato"), price, settings) - (ai.get("decided_deal") or 0)) >= 4:
        return True
    if ai["parts"].get("descartada") or (was and price and abs(price / was - 1) > .05 and not (price < was and what == "ver")):
        return True
    then, now = ai.get("decided_raw"), ai["raw"]
    if then is None:  # decidida antes de que se guardara la nota de ese día: solo se sabe si opinaste después
        return any(e.get("role") == "user" and str(e.get("at") or "") > str(ai.get("decided_at") or "") for e in db.get_note_thread(l))
    return now - then <= -4 if what == "ver" else now - then >= 4 if what == "pasar" else abs(now - then) >= 6


def _levels(group: list[dict], entry: dict | None, cap: Callable[[dict], tuple[int, str] | None] = lambda _: None) -> list[dict]:
    """Calce, nivel, valor y tope comunes a los avisos de un mismo modelo. Manda la vara única; si el modelo aún no pasa por ella,
    mandan los avisos que ya se revisaron con fotos, y si no hay ninguno, el centro del grupo."""
    parts = [l["ai"]["parts"] for l in group]
    shared = scoring.level(parts) if len(group) > 1 else [{}]
    seen = [bool(l["ai"].get("verified")) for l in group]
    if not entry and (known := [p for p, s in zip(parts, seen) if s and not p.get("descartada")]) and len(known) < len(group):
        caps = [p["tope"] for p in known]
        entry, top = {k: median(p[k] for p in known) for k in ("cal", "niv")}, None if None in caps else min(caps)
        return [s if ok else {**s, **vara.level(entry, p, False, lambda _: top and (top, "Según tu perfil"))} for s, p, ok in zip(shared, parts, seen)]
    return [{**s, **vara.level(entry, p, ok, cap)} for s, p, ok in zip(shared, parts, seen)]


def recompute() -> int:
    """Recalcula las notas con la fórmula, sin gastar cuota: tras puntuar, o si cambia un precio o el presupuesto."""
    settings = db.get_settings()
    all_ai_rows = [l for l in db.list_listings(limit=5000, show_hidden=True) if l.get("ai")]
    rows = [l for l in all_ai_rows if (l.get("ai") or {}).get("parts")]
    raw_fichas = db.get_fichas()
    key_of, sheets, asks, rate, factor, local_rows = _market()
    study = market_study.get_study(local_rows)
    local_keys = set(key_of.values()) | set(sheets.keys())
    values = {
        k: v
        for k in local_keys
        if (k in sheets or len(asks.get(k, [])) >= 3)
        and (v := fichas.value(sheets.get(k), asks.get(k, []), rate, factor, study=study, model_key=k))
    }
    groups: dict[str, list[dict]] = {}
    for l in rows:
        k = key_of.get(l["id"])
        if not k and (raw_k := scoring.model_key(l.get("ai"))):
            k = fichas.canon(raw_k, raw_fichas.get(raw_k) or sheets.get(raw_k))
            key_of[l["id"]] = k
        groups.setdefault(k or l["id"], []).append(l)
    intl_values = _intl_model_values(sheets, key_of, rows, rate, factor)
    catalog = db.get_models_map()
    updates: list[tuple[str, dict, float | None]] = []
    auto_model_notes: list[tuple[str, str, str, int, int | None, int | None]] = []

    # Estandariza también los nombres de avisos puntuados antiguos sin `parts` (0 cuota IA).
    for l in all_ai_rows:
        ai = l.get("ai") or {}
        if ai.get("parts"):
            continue
        raw_k = scoring.model_key(ai)
        ficha = (raw_fichas.get(raw_k) or sheets.get(fichas.canon(raw_k, raw_fichas.get(raw_k)))) if raw_k else None
        std_name, display_title = scoring.standardize_name(l, ficha)
        new_ai = dict(ai)
        if std_name:
            new_ai["std_name"] = std_name
        else:
            new_ai.pop("std_name", None)
        if display_title:
            new_ai["display_title"] = display_title
        else:
            new_ai.pop("display_title", None)
        if new_ai != ai:
            updates.append((l["id"], new_ai, None))
            l["ai"] = new_ai

    judged, doubted, cap_of, better = vara.table(), vara.distrusted(settings), vara.rules(settings), mejoras.table()
    pickups = mejoras.checked()
    first = next((r.get("nombre") for r in settings.get("my_roles") or []), None)  # lo que más buscas
    for key, group in groups.items():
        # Al investigar un modelo puede cambiar de nombre: mientras la vara no pase de nuevo, vale lo que juzgó con el anterior.
        entry = judged.get(key) or next((judged[k] for l in group if (k := scoring.model_key(l["ai"])) in judged), None)
        shared = _levels(group, entry, lambda e, key=key: cap_of(key, e))
        m_pref = catalog.get(key)
        has_m_pref = bool(m_pref and (abs(float(m_pref.get("user_nota") or 0)) > 0 or m_pref.get("user_discard")))
        for l, level in zip(group, shared):
            old = l["ai"]
            if doubted(old.get("brand")) and vara.NO_TRUST < ({**old["parts"], **level}.get("tope") or 100):
                level = {**level, "tope": vara.NO_TRUST, "porque": "Marca de la que tienes malas referencias"}

            # Hereda automáticamente preferencias guardadas del modelo a avisos nuevos sin nota propia.
            if has_m_pref and not old.get("skip_model_pref"):
                thread = db.get_note_thread(l)
                has_own_note = any(e.get("role") == "user" or e.get("auto_from") for e in thread)
                if not has_own_note:
                    p0 = dict(old["parts"])
                    before_n = old.get("before_note") or {**p0, "nota": 0.0}
                    p_new = {**before_n, "nota": float(m_pref.get("user_nota") or 0.0)}
                    if m_pref.get("user_discard"):
                        p_new["descartada"] = True
                        p_new["tope"] = min(30.0, 30.0 if p_new.get("tope") is None else p_new["tope"])
                    old = {**old, "parts": p_new, "before_note": before_n}
                    auto_model_notes.append((
                        l["id"],
                        key,
                        f"Aplicado automáticamente desde tu preferencia para «{m_pref.get('std_name') or key}»: «{m_pref.get('user_reason') or 'preferencia guardada'}».",
                        int(round(float(m_pref.get("user_nota") or 0))),
                        round(l["ai_score"]) if l.get("ai_score") is not None else None,
                        None,
                    ))

            is_local = db.is_local_source(l.get("source"))
            basis = values.get(key) if is_local else intl_values.get(key)
            if basis:
                own = old["parts"]["base"]
                other = fichas.other_version(basis, own, bool(old.get("verified")))
                # El valor es de la guitarra sola: en un pack se le reconoce lo que suman los extras, hasta la mitad más.
                extras = max(0, min(own, 1.5 * basis["valor"]) - basis["valor"]) if own and scoring.is_pack(l.get("title")) else 0
                level = {**level, "base": own if other else int(basis["valor"] + extras)}
                basis = {"certeza": "baja", "otra_version": True, "at": basis.get("at"), "valor": own, "avisos": 0, "usd": []} if other else basis
            if (said := revision.trade(l)) is not None and not old.get("before_note"):  # el aviso lo dice; tu nota manda sobre el aviso
                old = {**old, "parts": {**old["parts"], "sin_permuta": not said}}
            candidate = {**{k: v for k, v in old.items() if k != "mejora"}, "level": level, "price_basis": basis}
            if up := mejoras.of({**l, "ai": old}, better.get(key), pickups.get(l["id"]), level.get("niv") or old["parts"].get("niv")):
                candidate["mejora"] = {**up, **({"primero": 1} if first and level.get("sirve") == vara.fit(first, vara.FULL) else {})}
            if old.get("decision") and old.get("raw") is None and not _decision_expired(l, {**old, "raw": 0}, settings):
                candidate["decided_raw"] = old.get("score")  # versiones anteriores: la nota de entonces todavía no incluía la decisión

            def rated(ai: dict) -> dict:
                return imports.apply_scoring(ai, l, settings, rate=rate, market_factor=factor, basis=basis)

            new = rated(candidate)
            if new.get("decision") and _decision_expired(l, new, settings):
                new = rated({k: v for k, v in candidate.items() if k not in DECISION})
            ficha = sheets.get(key) or (raw_fichas.get(scoring.model_key(new)) if scoring.model_key(new) else None)
            std_name, display_title = scoring.standardize_name({**l, "ai": new}, ficha)
            if std_name:
                new["std_name"] = std_name
            else:
                new.pop("std_name", None)
            if display_title:
                new["display_title"] = display_title
            else:
                new.pop("display_title", None)
            if new == l["ai"]:
                continue
            fair0, fair1 = old.get("fair_price_clp"), new["fair_price_clp"]
            if abs(new["score"] - (old.get("score") or 0)) > 10 or (fair0 and fair1 and abs(fair1 / fair0 - 1) > .07):
                _outdate(new)  # el texto cita la nota y el precio anteriores
            updates.append((l["id"], new, float(new["score"])))
            l["ai"] = new
            l["ai_score"] = float(new["score"])

    changed = db.bulk_update_ai(updates)
    for lid_a, m_key, txt, d_nota, sb, _ in auto_model_notes:
        fresh_a = db.get_listing(lid_a)
        sa = round(fresh_a["ai_score"]) if fresh_a and fresh_a.get("ai_score") is not None else None
        db.upsert_auto_note(lid_a, f"model:{m_key}", txt, llm="Auto · biblioteca de modelos", score_before=sb, score_after=sa, delta_nota=d_nota)

    # Mantiene sincronizada la biblioteca persistente `models` (1 sola transacción, ~20 ms, 0 cuota IA).
    model_cache.sync_catalog(rows, raw_fichas, settings)
    return changed


_CAND_STOP = {
    "guitarra", "guitar", "electrica", "electric", "usada", "usado", "used", "cuerdas", "strings", "string",
    "made", "japan", "japon", "korea", "corea", "indonesia", "china", "mexico", "usa", "standard", "custom",
    "deluxe", "series", "prestige", "premium", "venta", "permuta", "vendo", "permuto", "negra", "negro",
    "black", "white", "blanco", "blanca", "blue", "azul", "red", "rojo", "roja", "green", "verde", "purple",
    "original", "edition", "limited", "case", "estuche", "funda", "neck", "thru", "through", "floyd", "rose",
    "emg", "seymour", "duncan", "dimarzio", "fishman", "pack", "amplificador", "con", "sin", "para", "por",
}


def _norm_ascii(s: str | None) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(s or "").lower()) if not unicodedata.combining(c))


def _brand_family(ai: dict | None) -> str:
    words = re.findall(r"[a-z0-9]+", _norm_ascii((ai or {}).get("brand")))
    if not words:
        return ""
    return "esp_ltd" if words[0] in ("esp", "ltd") else words[0]


def _model_nums(row: dict) -> set[str]:
    ai = row.get("ai") or {}
    txt = _norm_ascii(f"{ai.get('std_name') or ''} {ai.get('model') or ''} {row.get('title') or ''}")
    return {n for n in re.findall(r"\d{3,4}", txt) if not re.fullmatch(r"(?:19|20)\d\d", n)}


def _model_stems(row: dict) -> set[str]:
    ai = row.get("ai") or {}
    txt = _norm_ascii(f"{ai.get('std_name') or ''} {ai.get('model') or ''}")
    return {w[:5] for w in re.findall(r"[a-z]{4,}", txt) if w not in _CAND_STOP}


def _similar_candidates(src: dict, limit: int = 20) -> list[dict]:
    """Preselección instantánea (0 cuota IA) de otros avisos activos que podrían ser copias del mismo modelo."""
    src_ai = src.get("ai") or {}
    raw_fichas = db.get_fichas()
    src_k = scoring.model_key(src_ai)
    src_ck = fichas.canon(src_k, raw_fichas.get(src_k)) if src_k else None
    src_sk = scoring.std_key(src_ai.get("std_name"))
    sb = _brand_family(src_ai)
    snums = _model_nums(src)
    sstems = _model_stems(src)
    scored: list[tuple[int, float, dict]] = []
    for r in db.list_listings(limit=5000):
        if r["id"] == src["id"]:
            continue
        ai = r.get("ai") or {}
        if not ai.get("parts") or ai.get("verdict") not in scoring.PRICED:
            continue
        # No pisar avisos donde el usuario ya escribió su propia nota manual.
        if any(e.get("role") == "user" for e in db.get_note_thread(r)):
            continue
        k = scoring.model_key(ai)
        ck = fichas.canon(k, raw_fichas.get(k)) if k else None
        sk = scoring.std_key(ai.get("std_name"))
        rank = 0
        if src_sk and sk == src_sk:
            rank = 4
        elif src_ck and ck == src_ck:
            rank = 3
        elif sb and _brand_family(ai) == sb:
            if snums and (snums & _model_nums(r)):
                rank = 2
            elif sstems and (sstems & _model_stems(r)):
                rank = 1
        if rank > 0:
            scored.append((rank, float(r.get("ai_score") or 0), r))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [r for _, _, r in scored[:limit]]


def _restore_without_notes(row: dict, settings: dict, *, run_recompute: bool = True) -> dict:
    """Restaura la evaluación previa cuando el usuario borra todas sus notas (0 cuota IA)."""
    ai, seen = _forget_facts(row, row.get("ai") or {})
    if ai.get("supuesto") is None and (row.get("ai") or {}).get("supuesto"):
        db.update_listing(row["id"], ai=ai, ai_score=float(ai.get("score") or 0), **({"seen": seen} if seen is not None else {}))
    before = ai.get("before_note")
    if before and ai.get("parts"):
        keep = {**before, "nota": 0.0}
        updated = {**ai, "parts": keep}
        updated.pop("before_note", None)
        scored = imports.apply_scoring(updated, row, settings)
        db.update_listing(row["id"], ai=scored, ai_score=float(scored["score"]))
        if run_recompute:
            recompute()
    return db.get_listing(row["id"])


def _forget_preference(key: str) -> None:
    if db.clear_model_preference(key):
        db.mark(f"m:{key}", gone=True)


def adopt_notes(lid: str, theirs: dict | None, fresh: set[str]) -> bool:
    """Notas que escribiste o borraste en el celular: lo que cambiaron en la nota también vale aquí, sin volver a consultar a la IA.
    `theirs`: el efecto que tuvieron allá. `fresh`: mensajes recién llegados. Devuelve True si quedó una tuya sin respuesta."""
    row = db.get_listing(lid)
    ai, thread = row.get("ai") or {}, db.get_note_thread(row)
    if not any(x.get("role") == "user" or x.get("auto_from") for x in thread):
        _restore_without_notes(row, db.get_settings(), run_recompute=False)
        return False
    last = next((x for x in reversed(thread) if x.get("role") == "user" or x.get("llm")), {})
    if last.get("id") not in fresh:
        return False
    if last["role"] == "user":
        return True
    if theirs and ai.get("parts"):
        ai, seen = _confirm(row, ai, theirs.get("confirmado") or {})
        if ai.get("analysis"):
            ai |= {"analysis_old": True, "releer": True}
        if seen is not None:
            db.update_listing(lid, seen=seen)
        new = _keep_note(row, theirs, {**ai, "parts": {**(ai.get("before_note") or ai["parts"]), "nota": 0.0}})
        db.update_listing(lid, ai=new, ai_score=float(new["score"]))
    return False


def rescore(lid: str, reply_to: str | None = None) -> dict:
    """Aplica el hilo de notas del usuario con respuesta breve del LLM y propaga a copias del mismo modelo sin llamadas extra."""
    settings = db.get_settings()
    row = db.get_listing(lid)
    if not row:
        raise LookupError("Aviso no encontrado")
    thread = db.get_note_thread(row)
    user_notes = [e for e in thread if e.get("role") == "user"]
    if not user_notes:
        cleaned = db.remove_auto_notes_from(lid)
        for peer_id in cleaned:
            if peer := db.get_listing(peer_id):
                if not db.get_note_thread(peer):
                    _restore_without_notes(peer, settings, run_recompute=False)
        return _restore_without_notes(row, settings)

    # Si el aviso aún no tiene partes evaluadas, primero lo puntuamos rápido para tener base.
    if not (row.get("ai") or {}).get("parts"):
        quick = {**settings, "claude_model": settings.get("quick_model") or "gemini-4-hydrogen-low"}
        ranker.rank_all([row], quick, lambda l, r: _save_ai(l, r), lambda _msg: None)
        recompute()
        row = db.get_listing(lid)

    ai = row.get("ai") or {}
    parts = ai.get("parts") or {}
    if not parts:
        return row

    old_score = row.get("ai_score")
    before = ai.get("before_note") or {**parts, "nota": 0.0}
    candidates = _similar_candidates(row)
    got = ranker.rescore_note(row, thread, settings, candidates=candidates)

    keep = {
        **before,
        "nota": got["g"],
        "est": min(float(before.get("est", 8.0)), float(got["est"])),
        "sin_permuta": bool(got["sp"]),
    }
    if got["x"]:
        keep["descartada"] = True
        keep["tope"] = min(30, 30 if keep.get("tope") is None else keep["tope"])
    else:
        keep.pop("descartada", None)

    updated_ai = {**ai, "parts": keep, "before_note": before}
    updated_ai.pop("skip_model_pref", None)
    updated_ai, seen = _confirm(row, updated_ai, got.get("datos") or {})
    if updated_ai.get("analysis"):  # el análisis se escribió sin conocer esta nota
        updated_ai |= {"analysis_old": True, "releer": True}
    scored = imports.apply_scoring(updated_ai, row, settings)
    db.update_listing(lid, ai=scored, ai_score=float(scored["score"]), ai_stale=False, **({"seen": seen} if seen is not None else {}))

    # Guarda la preferencia en la biblioteca `models` si aplica al modelo/diseño (se hereda en futuros avisos).
    raw_k = scoring.model_key(scored)
    canon_k = fichas.canon(raw_k, db.get_fichas([raw_k]).get(raw_k)) if raw_k else None
    last_user_snippet = str(user_notes[-1].get("text") or "").strip()[:110]
    g_sim = float(got.get("g_similares") or 0.0)
    saved_model_pref = False
    if canon_k and got.get("para_modelo") and (abs(g_sim) > 0 or got.get("x")):
        db.set_model_preference(
            canon_k,
            user_nota=g_sim,
            user_reason=last_user_snippet,
            user_discard=bool(got.get("x")),
            std_name=scored.get("std_name") or row["title"][:50],
            brand=scored.get("brand"),
            model=scored.get("model"),
        )
        saved_model_pref = True
        db.mark(f"m:{canon_k}")
    elif canon_k and not got.get("para_modelo") and abs(float(got.get("g") or 0)) == 0 and not got.get("x"):
        _forget_preference(canon_k)

    # Propaga la preferencia de modelo/diseño a las copias elegidas (0 llamadas LLM adicionales)
    selected_peers = [candidates[i] for i in got.get("aplicar_a") or [] if 0 <= i < len(candidates)]
    selected_ids = {p["id"] for p in selected_peers}
    # Limpia propagaciones viejas desde este aviso que ya no aplican
    removed_ids = db.remove_auto_notes_from(lid, exclude_ids=selected_ids)
    for rid in removed_ids:
        if r_row := db.get_listing(rid):
            if not db.get_note_thread(r_row):
                _restore_without_notes(r_row, settings, run_recompute=False)

    peer_before_scores: dict[str, float | None] = {}
    for peer in selected_peers:
        p_ai = peer.get("ai") or {}
        p_parts = p_ai.get("parts")
        if not p_parts:
            continue
        peer_before_scores[peer["id"]] = peer.get("ai_score")
        p_before = p_ai.get("before_note") or {**p_parts, "nota": 0.0}
        p_keep = {**p_before, "nota": g_sim}
        if got["x"]:
            p_keep["descartada"] = True
            p_keep["tope"] = min(30, 30 if p_keep.get("tope") is None else p_keep["tope"])
        else:
            p_keep.pop("descartada", None)
        p_scored = imports.apply_scoring({**p_ai, "parts": p_keep, "before_note": p_before}, peer, settings)
        db.update_listing(peer["id"], ai=p_scored, ai_score=float(p_scored["score"]), ai_stale=False)

    recompute()

    src_label = (db.get_listing(lid).get("ai") or {}).get("std_name") or row["title"][:48]
    propagated: list[dict] = []
    for peer in selected_peers:
        p_fresh = db.get_listing(peer["id"])
        if not p_fresh:
            continue
        sb_p = peer_before_scores.get(peer["id"])
        sa_p = p_fresh.get("ai_score")
        db.upsert_auto_note(
            peer["id"],
            lid,
            f"Aplicado desde tu nota en «{src_label}»: «{last_user_snippet}».",
            llm="Auto · mismo modelo",
            score_before=round(sb_p) if sb_p is not None else None,
            score_after=round(sa_p) if sa_p is not None else None,
            delta_nota=int(round(g_sim)),
        )
        propagated.append({
            "id": peer["id"],
            "title": (p_fresh.get("ai") or {}).get("display_title") or p_fresh["title"],
            "score_before": round(sb_p) if sb_p is not None else None,
            "score_after": round(sa_p) if sa_p is not None else None,
        })

    fresh = db.get_listing(lid)
    new_score = fresh.get("ai_score")
    reply_text = got["respuesta"]
    if propagated and not re.search(r"mismo modelo|copia|aviso[s]?\s+m[aá]s", reply_text, re.I):
        n_p = len(propagated)
        suffix = f" También lo apliqué a {n_p} {'aviso más' if n_p == 1 else 'avisos más'} del mismo modelo."
        reply_text = (reply_text.rstrip(".") + "." + suffix)[:280]
    elif saved_model_pref and not propagated and not re.search(r"futuro|guardad|biblioteca|modelo", reply_text, re.I):
        reply_text = (reply_text.rstrip(".") + ". Guardado para futuros avisos de este modelo.")[:280]
    target_reply_to = reply_to or (user_notes[-1].get("id") if user_notes else None)
    db.add_note_entry(
        lid,
        "assistant",
        reply_text,
        reply_to=target_reply_to,
        llm=got.get("llm"),
        score_before=round(old_score) if old_score is not None else None,
        score_after=round(new_score) if new_score is not None else None,
        delta_nota=int(round(got["g"])),
        propagated_count=len(propagated) if propagated else None,
    )
    out = db.get_listing(lid)
    return {**out, "propagated": propagated, "saved_model_pref": saved_model_pref}


def delete_note(lid: str, note_id: str) -> dict | None:
    """Elimina un mensaje del foro de notas; si no quedan notas, restaura el puntaje (y limpia copias propagadas) sin cuota IA."""
    settings = db.get_settings()
    prev = db.get_listing(lid)
    if not prev:
        return None
    removed_entry = next((e for e in db.get_note_thread(prev) if e.get("id") == note_id), None)
    updated = db.delete_note_entry(lid, note_id)
    if not updated:
        return None
    remaining = db.get_note_thread(updated)
    if removed_entry and removed_entry.get("role") == "user" and (ai_now := updated.get("ai")):
        if any(e.get("role") == "user" for e in remaining) and ai_now.get("supuesto"):  # no se sabe de cuál nota salió cada dato: se releen las que quedan
            ai_now, seen = _forget_facts(updated, ai_now)
            ai_now.pop("notas_leidas", None)
            db.update_listing(lid, **({"seen": seen} if seen is not None else {}))
        _outdate(ai_now)
        db.update_listing(lid, ai=ai_now)
        recompute()
        updated = db.get_listing(lid)
    has_user = any(e.get("role") == "user" for e in remaining)
    has_auto = any(e.get("auto_from") for e in remaining)
    if removed_entry and removed_entry.get("auto_from"):
        # El usuario quitó explícitamente un ajuste automático en este aviso: no volver a aplicárselo.
        ai_now = updated.get("ai") or {}
        if ai_now:
            db.update_listing(lid, ai={**ai_now, "skip_model_pref": True})
            updated = db.get_listing(lid)
    if not has_user:
        cleaned = db.remove_auto_notes_from(lid)
        if removed_entry and removed_entry.get("role") == "user":
            raw_k = scoring.model_key(updated.get("ai"))
            if raw_k:
                ck = fichas.canon(raw_k, db.get_fichas([raw_k]).get(raw_k))
                _forget_preference(ck)
                cleaned += db.remove_auto_notes_from(f"model:{ck}")
        for peer_id in set(cleaned):
            if peer := db.get_listing(peer_id):
                if not db.get_note_thread(peer):
                    _restore_without_notes(peer, settings, run_recompute=False)
        if not has_auto:
            updated = _restore_without_notes(updated, settings)
        elif cleaned:
            recompute()
    return updated


def clear_model_preference(key: str) -> dict:
    """Borra la preferencia guardada para un modelo y restaura todos los avisos afectados (0 cuota IA)."""
    settings = db.get_settings()
    _forget_preference(key)
    cleaned = db.remove_auto_notes_from(f"model:{key}")
    for lid in cleaned:
        if row := db.get_listing(lid):
            if not db.get_note_thread(row):
                _restore_without_notes(row, settings, run_recompute=False)
    recompute()
    return {"ok": True, "restored": len(cleaned)}


def verify_one(lid: str, log=lambda _msg: None) -> dict:
    verify_listings(log, [db.get_listing(lid)])
    return db.get_listing(lid)


_explain_dict_lock = threading.Lock()
_explain_locks: dict[str, threading.Lock] = {}
explain_live: dict[str, str] = {}  # texto que la IA va escribiendo, para mostrarlo en vivo


def explain_one(lid: str, force: bool = False, lean: bool = False) -> str:
    """Análisis desarrollado. Se escribe una vez y se reutiliza hasta que el aviso se vuelva a puntuar."""
    with _explain_dict_lock:
        lock = _explain_locks.setdefault(lid, threading.Lock())
    with lock:  # si se pide dos veces, la segunda espera y usa el guardado
        row = db.get_listing(lid)
        ai = (row or {}).get("ai")
        if not ai:
            raise ranker.ClaudeError("Este aviso aún no tiene puntaje.")
        if ai.get("analysis") and not (force and ai.get("analysis_old")):
            return ai["analysis"]
        explain_live[lid] = ""
        try:  # primero los datos: sin eso el texto repetiría suposiciones
            if ai.get("verified") and lean:
                pass  # recién evaluada: buscar su precio en internet se deja para las finalistas
            elif ai.get("verified"):
                fichas.ensure([row], db.get_settings(), lambda _msg: None)  # por si su precio aún no está comprobado
                recompute()
                row = db.get_listing(lid)
            else:
                row = verify_one(lid)
        except BaseException:
            explain_live.pop(lid, None)
            raise
        ai = row["ai"]

        def on_text(t: str) -> None:
            explain_live[lid] += t

        try:
            text = ranker.explain(row, db.get_settings(), ficha_of(ai), on_text)
        finally:
            explain_live.pop(lid, None)
        now = (db.get_listing(lid) or {}).get("ai")
        if now and now.get("at") == ai.get("at"):  # si entremedio se volvió a puntuar, este texto ya no corresponde
            db.update_listing(lid, ai={**{k: v for k, v in now.items() if k not in ("analysis_old", "releer")}, "analysis": text})
        return text


def _noted(l: dict) -> bool:
    return bool((l.get("ai") or {}).get("parts")) and any(e.get("role") == "user" for e in db.get_note_thread(l))


def notes_waiting() -> bool:
    """¿Hay notas tuyas sin leer, o un análisis que todavía no las toma en cuenta?"""
    return any((l.get("ai") or {}).get("releer") or _noted(l) and not l["ai"].get("notas_leidas") for l in db.list_listings(limit=5000))


def read_notes(log, limit: int = 20, rewrite: int = 5) -> int:
    """Que ninguna nota tuya quede fuera de la evaluación: lee los datos de las que se respondieron antes de que se guardaran,
    y termina lo que quedó a medias (evaluar de nuevo y reescribir el análisis)."""
    todo = [l for l in db.list_listings(limit=5000) if _noted(l) and not l["ai"].get("notas_leidas")][:limit]
    if todo:
        log(f"Tus notas: leyendo los datos de {len(todo)} avisos…")

    def one(l: dict) -> None:
        check_cancel()
        got = ranker.rescore_note(l, db.get_note_thread(l), db.get_settings())
        now = db.get_listing(l["id"])
        ai, seen = _confirm(now, now["ai"], got.get("datos") or {})
        if ai.get("confirmado") and ai.get("confirmado") != now["ai"].get("confirmado"):
            log(f"  «{l['title'][:50]}»: " + ", ".join(str(v) if not isinstance(v, list) else ", ".join(v) for v in ai["confirmado"].values()) + ".")
            if ai.get("analysis"):
                ai["releer"] = True
        db.update_listing(l["id"], ai=ai, **({"seen": seen} if seen is not None else {}))

    ranker.parallel(equipo.guarded(one, log, "Lector de notas"), todo, 3)
    if todo:
        recompute()
    again = [l for l in db.list_listings(limit=5000) if (l.get("ai") or {}).get("releer")][:rewrite]
    if again:
        log(f"Tus notas: actualizando el análisis de {len(again)} avisos…")
        ranker.parallel(equipo.guarded(lambda l: explain_one(l["id"], force=True), log, "Análisis"), again, 2)
    return len(again)


def explain_top(log, limit: int) -> dict:
    """Deja escritos por adelantado los análisis de las mejores."""
    todo = db.top_without_analysis(limit)
    if not todo:
        return {"explained": 0}
    log(f"Escribiendo el análisis de {len(todo)} de las mejores…")
    progress(0, len(todo))
    done = 0

    def one(l: dict) -> None:
        check_cancel()
        explain_one(l["id"])

    with ThreadPoolExecutor(3) as pool:
        futures = [pool.submit(one, l) for l in todo]
        for f in as_completed(futures):
            try:
                f.result()
            except BaseException:  # cuota agotada o detenido: no insistir con el resto
                for other in futures:
                    other.cancel()
                raise
            done += 1
            progress(done, len(todo))
    log(f"Listo: {done} análisis escritos.")
    return {"explained": done}


_unread: Counter = Counter()  # avisos que no se pudieron abrir en esta sesión


def read_details(log, src: str, rows: list[dict]) -> int:
    """Abre avisos para leer descripción, fotos, precio actual y si se vendió."""
    count = [0]
    progress(0, len(rows))

    def on_item(item: dict) -> None:
        check_cancel()
        db.upsert_listing(item)
        count[0] += 1
        progress(count[0], len(rows))

    try:
        return len(SCRAPERS[src].fetch_details([r["url"] for r in rows], settings=db.get_settings(), on_item=on_item))
    except SourceBlocked as exc:
        log(f"  Detalle no disponible: {exc}")
    except Exception as exc:
        log(f"  Detalle falló: {exc}")
    return count[0]


def sync_freshness(
    log,
    *,
    fb_limit: int = 35,
    suspect_ids: list[str] | None = None,
    include_fb: bool = True,
    include_reverb: bool = True,
    reverb_hours: int = 6,
) -> dict:
    """Mantenimiento automático sin gastar cuota IA: actualiza precios y retira vendidos/eliminados en rotación."""
    from . import imports

    out = {"fb_checked": 0, "fb_sold": 0, "fb_price_changed": 0, "reverb_checked": 0, "reverb_sold": 0, "reverb_price_changed": 0}
    if include_fb:
        fb_rows = db.listings_to_recheck("facebook", limit=fb_limit, prioritize_ids=suspect_ids)
        if fb_rows:
            before_price = {r["id"]: r.get("price") for r in fb_rows}
            log(f"Verificando vigencia y precios de {len(fb_rows)} avisos de Facebook (0 cuota IA)…")
            out["fb_checked"] = read_details(log, "facebook", fb_rows)
            for r in fb_rows:
                now = db.get_listing(r["id"])
                if not now:
                    continue
                if (now.get("attributes") or {}).get("Vendido"):
                    out["fb_sold"] += 1
                elif before_price.get(r["id"]) and now.get("price") and now["price"] != before_price[r["id"]]:
                    out["fb_price_changed"] += 1
            log(f"  Facebook: {out['fb_checked']} revisados · {out['fb_sold']} vendidos/eliminados · {out['fb_price_changed']} cambiaron de precio.")

    if include_reverb and config.INTERNATIONAL_ENABLED:
        rv = imports.recheck_all_reverb(log, only_stale_hours=reverb_hours)
        out["reverb_checked"] = rv.get("checked", 0)
        out["reverb_sold"] = rv.get("sold", 0)
        out["reverb_price_changed"] = rv.get("changed", 0)

    recompute()
    parts = []
    if out["fb_checked"]:
        parts.append(f"FB: {out['fb_checked']} revisados ({out['fb_sold']} vendidos, {out['fb_price_changed']} cambios de precio)")
    if out["reverb_checked"]:
        parts.append(f"Reverb: {out['reverb_checked']} revisados ({out['reverb_sold']} vendidos, {out['reverb_price_changed']} cambios)")
    out["message"] = " · ".join(parts) if parts else "Todos los avisos ya están revisados recientemente."
    return out


def _needs_deep(last_run: str | None) -> bool:
    """Primera vez, o más de un día sin buscar: los 48 más nuevos no alcanzan para ponerse al día."""
    return not last_run or (datetime.now(timezone.utc) - datetime.fromisoformat(last_run)).total_seconds() > 86400


def _known_cards(source: str) -> Callable[[dict], bool | None]:
    known = db.known_external_ids(source)

    def check(card: dict) -> bool | None:
        if card["external_id"] in known:
            return True
        return False if relevance.classify(card["title"]) == relevance.GUITAR else None

    return check


def refresh(log, search_ids: list[int] | None = None, rank: bool | None = None, *, recent: bool | None = None) -> dict:
    """Flujo completo: buscar → puntaje rápido → detalle de los mejores → puntaje final → fotos del top."""
    settings = db.get_settings()
    searches = [s for s in db.list_searches() if s["enabled"] and (not search_ids or s["id"] in search_ids)]
    searches.sort(key=lambda s: s["last_run"] or "")  # primero las atrasadas: si la pasada se corta, ninguna queda siempre al final
    totals = {
        "found": 0,
        "new": 0,
        "rescued": 0,
        "details": 0,
        "ranked": 0,
        "judged": 0,
        "appraised": 0,
        "upgrades": 0,
        "looked": 0,
        "verified": 0,
        "priced": 0,
        "covers": 0,
        "rejected": 0,
        "decided": 0,
        "sold": 0,
        "price_changed": 0,
        "blocked": {},
    }
    do_rank = settings.get("auto_rank", True) if rank is None else rank

    suspect_fb: list[str] = []
    unclear: list[dict] = []  # lo de Instrumentos que por el título no se sabe qué es: lo decide el portero
    total_steps = sum(1 for s in searches for src in s["sources"] if src != "mercadolibre" and src in SCRAPERS)
    step_i = 0
    if total_steps:
        progress(0, total_steps, "Buscando avisos")
    for s in searches:
        res = {"at": db.now(), "by_source": {}}
        for src in s["sources"]:
            mod = SCRAPERS.get(src)
            if not mod:
                continue
            if src == "mercadolibre":  # no admite búsquedas automáticas: ver ml_window.py
                continue
            step_i += 1
            progress(step_i - 1, total_steps, f"{LABELS[src]} · {s['query'][:24]}")
            label = LABELS[src]
            if src in totals["blocked"]:  # ya bloqueó en esta ejecución: no insistir
                res["by_source"][src] = {"error": totals["blocked"][src]}
                progress(step_i, total_steps, f"{label} bloqueado")
                continue
            log(f"Buscando «{s['query']}» en {label}…")
            try:
                last = ((s.get("last_result") or {}).get("by_source") or {}).get(src) or {}
                full = not s["last_run"] or _needs_deep(last.get("full"))  # una vez al día completa; el resto, solo lo nuevo
                items = mod.search(s["query"], settings=settings, deep=_needs_deep(s["last_run"]),
                                   is_known=None if full else _known_cards(src))
                new = sum(1 for it in items if db.upsert_listing(it, s["query"])[1])
                totals["found"] += len(items)
                totals["new"] += new
                res["by_source"][src] = {"found": len(items), "new": new, "full": db.now() if full else last["full"]}
                log(f"  {label}: {len(items)} avisos ({new} nuevos)." if full else f"  {label}: {new} nuevos.")
                # Si una búsqueda no se truncó (< PAGE_CAP) y avisos antiguos de esa búsqueda ya no salen,
                # los priorizamos para confirmar de inmediato si se vendieron o eliminaron.
                if full and src == "facebook" and len(items) < getattr(mod, "PAGE_CAP", 45):
                    seen_ext = {it["external_id"] for it in items}
                    suspect_fb.extend(db.vanished_from_query("facebook", s["query"], seen_ext, limit=12))
            except SourceBlocked as exc:
                totals["blocked"][src] = str(exc)
                res["by_source"][src] = {"error": str(exc)}
                log(f"  {label}: {exc}")
            except Exception as exc:
                res["by_source"][src] = {"error": str(exc)}
                totals["search_errors"] = totals.get("search_errors", 0) + 1
                log(f"  {label}: falló ({exc})")
            progress(step_i, total_steps, f"{label} · {s['query'][:24]}")
            time.sleep(1)  # ritmo amable entre consultas
        db.mark_search_run(s["id"], res)

    fb = SCRAPERS.get("facebook")
    if (recent if recent is not None else not search_ids) and fb and "facebook" not in totals["blocked"] \
            and any("facebook" in s["sources"] for s in searches):
        log("Revisando lo último publicado en Instrumentos…")
        try:
            # Solo entra lo que por el título es guitarra: pianos y baterías no llegan ni a la base ni a la IA.
            seen = fb.recent(settings=settings, is_known=_known_cards("facebook"))
            items = [i for i in seen if relevance.classify(i["title"]) in (relevance.GUITAR, relevance.HARDWARE)]
            known = db.known_external_ids("facebook")
            unclear += [i for i in seen if i not in items and i["external_id"] not in known]
            new = sum(1 for i in items if db.upsert_listing(i)[1])
            totals["found"] += len(items)
            totals["new"] += new
            log(f"  Instrumentos: {len(items)} guitarras ({new} nuevas).")
        except SourceBlocked as exc:
            totals["blocked"]["facebook"] = str(exc)
            log(f"  Facebook: {exc}")
        except Cancelled:
            raise
        except Exception as exc:
            totals["search_errors"] = totals.get("search_errors", 0) + 1
            log(f"  Instrumentos: falló ({exc})")

    def try_claude(step: Callable[[], int], key: str) -> None:
        if not do_rank or "claude_error" in totals:
            return
        try:
            totals[key] = int(totals.get(key) or 0) + int(step() or 0)
        except ranker.ClaudeError as exc:
            log(f"IA: {exc}")
            totals["claude_error"] = str(exc)

    # 1) El portero rescata las que tienen un título raro. Puntaje rápido con la tarjeta: en un minuto ya hay ranking y se sabe cuáles vale la pena abrir.
    try_claude(lambda: portero.run(log, unclear), "rescued")
    try_claude(lambda: portero.clean(log), "cleaned")
    try_claude(lambda: rank_pending(log, scope="local")["ranked"], "ranked")

    # 2) Detalle de los que faltan, primero los mejores, y verificación rotativa de precios y vendidos (0 cuota IA).
    if "facebook" not in totals["blocked"]:
        per_run = int(settings.get("details_per_run") or 0)
        missing = [l for l in [*portero.to_open(), *db.listings_missing_detail("facebook", 3 * per_run)] if _unread[l["id"]] < 2][:per_run]
        if missing:
            log(f"Leyendo descripción y fotos de {len(missing)} avisos, primero los mejores…")
            totals["details"] += read_details(log, "facebook", missing)
            for l in missing:
                if (now := db.get_listing(l["id"])) and not now.get("has_detail") and not (now.get("attributes") or {}).get("Vendido"):
                    _unread[l["id"]] += 1  # no abrió: que no le quite el turno a los demás en cada pasada
        fresh = sync_freshness(log, fb_limit=35, suspect_ids=suspect_fb, include_fb=True, include_reverb=config.INTERNATIONAL_ENABLED)
        totals["details"] += fresh["fb_checked"]
        totals["sold"] = fresh["fb_sold"] + fresh["reverb_sold"]
        totals["price_changed"] = fresh["fb_price_changed"] + fresh["reverb_price_changed"]
    else:
        fresh = sync_freshness(log, include_fb=False, include_reverb=config.INTERNATIONAL_ENABLED)
        totals["sold"] = fresh["reverb_sold"]
        totals["price_changed"] = fresh["reverb_price_changed"]

    # 3) Los modelos, todos con la misma vara; las fotos de los que prometen; y el puntaje de los que ahora cuentan algo nuevo.
    try_claude(lambda: portero.run(log), "rescued")  # los que hubo que abrir para saber qué eran
    try_claude(lambda: vara.run(log), "judged")
    try_claude(lambda: tasacion.run(log), "appraised")
    try_claude(lambda: mejoras.run(log), "upgrades")
    try_claude(lambda: revision.look(log), "looked")
    if totals["details"]:
        try_claude(lambda: rank_pending(log, scope="local")["ranked"], "ranked")
    try_claude(lambda: read_notes(log), "notes")
    try_claude(lambda: analyze_top(log, read_missing="facebook" not in totals["blocked"]), "verified")
    try_claude(lambda: equipo.price_top(log, scope="local"), "priced")
    try_claude(lambda: equipo.covers_top(log, scope="local"), "covers")
    try_claude(lambda: equipo.confirm_rejections(log, scope="local"), "rejected")
    try_claude(lambda: equipo.decide_top(log, auto=True, scope="local"), "decided")
    recompute()  # precios que cambiaron
    log("Actualización terminada.")
    return totals


# ---------------------------------------------------------------- auto-refresh
def _older_than(search: dict, hours: float) -> bool:
    last = search["last_run"]
    return not last or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() >= hours * 3600


def overdue_searches() -> list[int]:
    """Lo que toca buscar: si la pasada anterior se cortó, solo lo que faltó. Media ventana de margen para no partirla."""
    hours = float(db.get_settings().get("auto_refresh_hours") or 0)
    return [s["id"] for s in db.list_searches() if s["enabled"] and _older_than(s, hours / 2)]


def autopilot_due() -> bool:
    s = db.get_settings()
    hours = float(s.get("auto_refresh_hours") or 0)
    if not s.get("autopilot") or hours <= 0 or not any(x["enabled"] for x in db.list_searches()):
        return False
    # Cada búsqueda por separado: una pasada cortada a la mitad no cuenta como hecha.
    return any(x["enabled"] and _older_than(x, hours) for x in db.list_searches())


def scheduler_loop() -> None:
    """Piloto automático: al abrir el Hub se pone al día solo, mantiene precios/vendidos al día sin gastar cuota IA y repite cada N horas."""
    if config.IS_CLOUD:
        return  # En la nube (Render) no se ejecuta scraping local con Playwright; el PC sincroniza hacia la nube.
    time.sleep(3)
    last_try = last_rank = last_explain = last_verify = last_freshness = 0.0
    scope_default = "" if config.INTERNATIONAL_ENABLED else "local"
    while True:
        try:
            if not busy():
                if autopilot_due() and time.time() - last_try > 900:
                    last_try = time.time()
                    last_freshness = time.time()
                    start("refresh", "Piloto automático", lambda log: refresh(log, overdue_searches(), recent=True))
                elif catalogo.resume_due():
                    start("catalogo", catalogo.MODES[catalogo.state()["modo"]], catalogo.run)
                elif time.time() - last_freshness > 5400 and db.get_settings().get("autopilot") and (
                        db.listings_to_recheck("facebook", limit=1)
                        or (config.INTERNATIONAL_ENABLED and db.stale_reverb_listings(max_age_hours=6, limit=1))):
                    last_freshness = time.time()
                    start("recheck", "Piloto automático: revisando precios y vendidos",
                          lambda log: sync_freshness(log, fb_limit=35, include_fb=True, include_reverb=config.INTERNATIONAL_ENABLED, reverb_hours=6))
                elif time.time() - last_rank > 1800 and db.get_settings().get("autopilot") and db.stats(scope_default)["pending"]:
                    last_rank = time.time()  # si se acabó la cuota de Claude, se reintenta cada media hora
                    start("rank", "Piloto automático: ranking pendiente", lambda log: rank_pending(log, scope=scope_default))
                elif time.time() - last_verify > 3 * 3600 and (cfg := db.get_settings()).get("autopilot"):
                    last_verify = time.time()  # mirar la cola también cuesta: una vez cada tres horas
                    from . import cola
                    looks = revision.allowance(cfg)["left"] and revision.waiting(cfg)
                    if notes_waiting() or vara.due(cfg) or tasacion.due() or mejoras.due(cfg) or looks or cola.plan(cfg)["rows"] or equipo.undecided(auto=True, scope=scope_default):
                        start("verify", "Piloto automático: analizando las más importantes",
                              lambda log: {"notes": read_notes(log), "judged": vara.run(log), "appraised": tasacion.run(log), "upgrades": mejoras.run(log), "looked": revision.look(log), "verified": analyze_top(log),
                                           "priced": equipo.price_top(log, scope=scope_default),
                                           "decided": equipo.decide_top(log, auto=True, scope=scope_default)})
                elif time.time() - last_explain > 3 * 3600 and (n := int(db.get_settings().get("auto_explain") or 0)) \
                        and db.get_settings().get("autopilot") and db.top_without_analysis(1, scope=scope_default):
                    last_explain = time.time()
                    start("explain", "Piloto automático: análisis de las mejores", lambda log: explain_top(log, n))
        except Exception:
            traceback.print_exc()
        time.sleep(30)


def start_scheduler() -> None:
    threading.Thread(target=scheduler_loop, daemon=True, name="scheduler").start()
    sync.start()


from . import catalogo, equipo  # noqa: E402  (al final: equipo también usa este módulo)
