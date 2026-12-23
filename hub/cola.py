"""Cola de análisis a fondo: qué guitarra se investiga primero y cuántas por día.

Investigar un modelo en internet y mirar sus fotos cuesta unas cien veces más que el puntaje rápido. Por eso no se hace en tandas:
cada pasada toma unas pocas, de la más importante a la menos importante, hasta el tope del día. Cuando la cola se vacía no se gasta nada más.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

from . import db, fichas, ranker, revision, scoring, scout, vara

FLOOR = 66  # ya con sus fotos vistas, desde aquí un buen precio la puede dejar entre las finalistas; bajo eso se analiza solo si la abres
SURE = 75  # estas no esperan al día siguiente aunque se haya usado el tope
ID_FLOOR = 60  # prioridad mínima para identificar un aviso mal descrito
RETRY_DAYS = 3  # si un análisis no resultó, no se insiste en cada pasada
_J_CUSTOM = re.compile(r"\bj[. -]?custom\b")
_NOT_WANTED = re.compile(r"ya tengo|mis propios|malas experiencias|evit[oa]|descartad", re.I)


def _codes(text: str) -> set[str]:
    flat = scout._text(text)
    return {re.sub(r"[^a-z0-9]", "", m) for m in [*scout._CODE.findall(flat), *_J_CUSTOM.findall(flat)]}


def wanted(settings: dict) -> dict[str, int]:
    """Modelos que nombra tu perfil → puntos: más si los pusiste como prioridad que si solo son un ejemplo de lo que te gusta.
    Las líneas de lo que ya tienes o evitas no cuentan."""
    out: dict[str, int] = {}
    for line in str(settings.get("buyer_profile") or "").splitlines():
        if not _NOT_WANTED.search(line):
            for code in _codes(line):
                out[code] = max(out.get(code, 0), 8 if re.search(r"prioridad|objetivo", line, re.I) else 3)
    mine = _codes(" ".join(str(g.get("modelo") or "") for g in settings.get("my_guitars") or []))
    return {c: p for c, p in out.items() if not (c in mine and re.search(r"\d", c))}


def _hours(row: dict) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(row["first_seen"])).total_seconds() / 3600
    except (KeyError, TypeError, ValueError):
        return 1e9


def _promising(row: dict) -> bool:
    """Confirmar el modelo sirve si, siendo lo que parece, te interesaría. La nota sin el tope de «sin datos» lo dice."""
    rows = ((row.get("ai") or {}).get("breakdown") or {}).get("rows")
    return not rows or sum(r[1] for r in rows) >= 45


def importance(row: dict, kind: str, base: float, targets: dict[str, int], sheets: dict[str, dict]) -> tuple[float, str]:
    """Puntos y motivo principal. Parte de la nota rápida y suma lo que hace urgente o barato mirarla ahora."""
    extra: list[tuple[float, str]] = []
    if row.get("favorite"):
        extra.append((30, "es tu favorita"))
    if row.get("stage"):
        extra.append((20, "la estás siguiendo"))
    if hit := max((targets.get(c, 0) for c in _codes(row.get("title") or "")), default=0):
        extra.append((hit, "es un modelo que buscas"))
    if (hours := _hours(row)) < 48:
        extra.append((6, "recién publicada"))
    elif hours < 168:
        extra.append((2, "publicada esta semana"))
    prices = [h.get("price") or 0 for h in row.get("price_history") or []][-2:]
    if len(prices) == 2 and scoring.FAKE_PRICE <= prices[1] < prices[0]:
        extra.append((5, "bajó de precio"))
    if kind == "evaluar" and fichas.fresh(sheets.get(scoring.model_key(row.get("ai")) or "")):
        extra.append((4, "su modelo ya está investigado"))  # cuesta un tercio
    why = max(extra, default=(0, ""))[1] or ("falta confirmar el modelo" if kind == "identificar" else "puntaje alto")
    if kind == "identificar" and why == "falta confirmar el modelo" and row["scout_info"]["bargain"]:
        why = "posible ganga mal descrita"
    return base + sum(x[0] for x in extra), why


def order(settings: dict, scope: str = "local") -> list[dict]:
    """Toda la cola, de la más a la menos importante. Cada fila: {row, kind, points, why, sure}."""
    tried = db.deep_recent(RETRY_DAYS)
    sheets, targets, doubted = db.get_fichas(), wanted(settings), vara.distrusted(settings)
    out: list[dict] = []

    def seen(row: dict) -> bool:
        """Primero el vistazo (revision.look), que cuesta cincuenta veces menos. Tus favoritas y las que sigues no esperan."""
        return bool(row.get("favorite") or row.get("stage") or row["ai"].get("mirada") is not None or f"mirada:{row['id']}" in tried
                    or not row.get("photos") or not db.is_local_source(row.get("source")))
    for row in db.top_unverified(500, FLOOR, scope=scope):
        if seen(row):
            out.append({"row": row, "kind": "evaluar", "base": scoring.raw(row)})
    if scope != "international":
        ids = {x["row"]["id"] for x in out}
        for row in scout.queue(db.list_listings(scope="local", limit=5000), settings, 500):
            info = scout.candidate(row, settings)
            if row["id"] not in ids and row.get("ai") and seen(row) and (row.get("favorite") or info["priority"] >= ID_FLOOR and _promising(row)):
                # Sin modelo no hay nota: se estima cuánto promete, siempre por debajo de una que ya se sabe que calza.
                out.append({"row": {**row, "scout_info": info}, "kind": "identificar", "base": min(72.0, 40 + info["priority"] * .3)})
    for x in out:
        x["points"], x["why"] = importance(x["row"], x["kind"], x.pop("base"), targets, sheets)
        if doubted((x["row"].get("ai") or {}).get("brand")) and not x["row"].get("favorite"):
            x["points"] -= 15
        x["sure"] = bool(x["row"].get("favorite")) or scoring.raw(x["row"]) >= SURE
    out.sort(key=lambda x: (-x["points"], x["row"]["id"]))
    # Varias del mismo modelo se turnan con el resto: si no, cinco iguales se llevan el día.
    count: dict[str, int] = {}
    for x in out:
        if model := scoring.model_key(x["row"].get("ai")):
            if not x["row"].get("favorite"):
                x["points"] -= 5 * count.get(model, 0)
            count[model] = count.get(model, 0) + 1
    out.sort(key=lambda x: (-x["points"], x["row"]["id"]))
    seen: set[str] = set()
    result = []
    for x in out:
        same = x["row"].get("dup_group") or x["row"]["id"]
        if same not in seen and x["row"]["id"] not in tried:
            seen.add(same)
            result.append(x)
    return result


def allowance(settings: dict) -> dict:
    """Cuántas quedan hoy. Si lo tiene que pagar tu plan de Claude, se hace la mitad."""
    day, why = max(0, int(settings.get("deep_per_day") or 0)), ""
    level = ranker.web_quota(settings) if day else "ok"
    if level == "scarce":
        day, why = math.ceil(day / 2), "ChatGPT y Google están sin cuota, así que hoy va a media marcha para cuidar tu plan de Claude."
    elif level == "none":
        why = "En pausa hasta que se renueve la cuota."
    used = db.deep_today()
    return {"per_day": day, "used": used, "left": 0 if level == "none" else max(0, day - used), "why": why, "paused": level == "none"}


def plan(settings: dict, scope: str = "local", limit: int | None = None) -> dict:
    """Lo que toca en esta pasada. Con `limit` lo pidió la persona: no cuenta el tope del día."""
    queue = order(settings, scope)
    if limit is not None:
        return {"rows": queue[:limit], "total": len(queue), "why": ""}
    quota = allowance(settings)
    step = max(2, math.ceil(quota["per_day"] / 3))  # repartidas en el día, para que lo recién llegado también alcance cupo
    rows = queue[:min(step, quota["left"])]
    if quota["per_day"] and not quota["paused"] and quota["used"] < 2 * quota["per_day"]:
        rows += [x for x in queue[len(rows):] if x["sure"]][:step - len(rows)]
    return {"rows": rows, "total": len(queue), **{k: quota[k] for k in ("per_day", "used", "why")}}


def status(settings: dict) -> dict:
    """Para mostrar en Ajustes: avance de hoy, qué viene y en qué se han ido los tokens."""
    queue, looks, quota = order(settings), revision.waiting(settings), allowance(settings)
    since = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")
    counts = db.stats("local")
    return {**quota, "pending": len(queue), "looks": {**revision.allowance(settings), "pending": len(looks)},
            "coverage": {k: counts[k] for k in ("total", "ranked", "read", "looked", "deep", "unread_ml")},
            "next": [{"id": row["id"], "title": (row.get("ai") or {}).get("display_title") or row["title"], "why": why}
                     for row, why in [*((x["row"], x["why"]) for x in queue[:3]), *((l, "revisar sus fotos") for l in looks[:5 - min(3, len(queue))])]],
            "use": db.ai_use(since)}
