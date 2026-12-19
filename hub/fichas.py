"""Fichas por modelo: especificaciones y precios investigados en internet, con sus fuentes.

Claude de memoria se equivoca («MS» no siempre es multiescala, no toda LTD trae Fishman). Cada modelo se investiga una vez,
se guarda, y de ahí salen los datos que la app afirma. El valor combina lo investigado con los avisos reales de Chile.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from statistics import median

import httpx

from . import db, photos, ranker, scoring

MAX_AGE = timedelta(days=90)  # las especificaciones no cambian; los precios sí
PER_CALL = 3
DOLLAR_FALLBACK = 1000.0


def fresh(ficha: dict | None) -> bool:
    return bool(ficha) and "ok" in ficha and datetime.now(timezone.utc) - datetime.fromisoformat(ficha["at"]) < MAX_AGE


def dollar() -> float:
    """Dólar observado del día (mindicador.cl, dato público). Si no responde, el último conocido."""
    saved = db.get_fichas(["_dolar"]).get("_dolar")
    if saved and datetime.now(timezone.utc) - datetime.fromisoformat(saved["at"]) < timedelta(hours=20):
        return saved["valor"]
    try:
        value = float(httpx.get("https://mindicador.cl/api/dolar", timeout=8, verify=photos._ssl_context()).json()["serie"][0]["valor"])
        if 300 < value < 3000:
            db.save_ficha("_dolar", {"valor": value})
            return value
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, OSError):
        pass
    return saved["valor"] if saved else DOLLAR_FALLBACK


def euro() -> float | None:
    """Euro observado en CLP (Mindicador). Se usa para convertir anuncios publicados en EUR."""
    saved = db.get_fichas(["_euro"]).get("_euro")
    if saved and datetime.now(timezone.utc) - datetime.fromisoformat(saved["at"]) < timedelta(hours=20):
        return float(saved["valor"])
    try:
        value = float(httpx.get("https://mindicador.cl/api/euro", timeout=8, verify=photos._ssl_context()).json()["serie"][0]["valor"])
        if 300 < value < 3000:
            db.save_ficha("_euro", {"valor": value})
            return value
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, OSError):
        pass
    return float(saved["valor"]) if saved else None


def canon(key: str, ficha: dict | None) -> str:
    """Nombre único del modelo: «SE Holcomb 7» y «Mark Holcomb SVN» llegan a la misma ficha, así que comparten precios."""
    if not ficha or not ficha.get("ok") or not ficha.get("nombre"):
        return key
    brand = key.split(" ")[0]
    name = re.sub(r"\(.*?\)", " ", ficha["nombre"])
    name = re.sub(rf"^\s*{re.escape(brand)}\b", " ", name, flags=re.I)
    return scoring.model_key({"brand": brand, "model": name, "verdict": "buena"}) or key


def market_factor(sheets: dict[str, dict], asks: dict[str, list[int]], rate: float) -> float:
    """Cuánto más (o menos) se pide en Chile que afuera por los mismos modelos. Con pocos casos, se asume lo mismo."""
    ratios = []
    for key, f in sheets.items():
        local = value(None, asks.get(key, []), rate)
        abroad = value(f, [], rate)
        if local and abroad and .5 < local["valor"] / abroad["valor"] < 2:
            ratios.append(local["valor"] / abroad["valor"])
    return max(.8, min(1.4, median(ratios))) if len(ratios) >= 6 else 1.0


def mixed(usd: list) -> bool:
    """Un rango tan amplio junta versiones distintas (RR3 de US$549 con Jackson Stars de US$2.144): su promedio no es el precio de ninguna."""
    return len(usd or []) == 2 and max(usd) > min(usd) * 2.2


def _certainty(asks: list[int], local: float | None, abroad: float | None, usd: list, ficha: dict | None) -> str:
    """Cuánto respaldo tiene el precio: cuántos precios reales hay y si coinciden entre sí."""
    n = (ficha or {}).get("usd_n") or 0 if abroad else 0  # avisos distintos, recientes y con fecha conocida
    tight = bool(usd) and max(usd) <= min(usd) * 1.6
    agree = bool(local and abroad) and .7 < local / abroad < 1.4
    if (n >= 3 and tight and (agree or len(asks) < 3)) or (n >= 2 and len(asks) >= 3 and agree):
        return "alta"
    return "media" if (n >= 2 and max(usd) <= min(usd) * 2.2) or len(asks) >= 3 else "baja"


def value(ficha: dict | None, asks: list[int], rate: float, factor: float = 1.0) -> dict | None:
    """Valor del modelo en buen estado y de dónde sale. None si no hay con qué respaldarlo."""
    # Los rangos antiguos se anotaron sin comprobar cada precio ni su fecha (los había de hace 10 años): ya no cuentan.
    usd = [x for x in ((ficha or {}).get("usd") or [] if (ficha or {}).get("precios_at") else []) if isinstance(x, (int, float)) and 50 < x < 20000][:2]
    mid = ficha.get("usd_mid") if usd else None  # centro de los precios hallados uno por uno
    abroad = (mid or sum(usd) / len(usd)) * rate * factor if usd else None
    asks = sorted(p for p in asks if p >= 50_000)
    local = median(asks) * .95 if len(asks) >= 2 else None  # lo publicado suele cerrarse algo más abajo
    if local and abroad:
        w = .65 if len(asks) >= 3 else .4
        if mixed(usd):
            w, usd = 1.0, []
        # Si discrepan mucho, en internet se encontró otra versión: con varios avisos locales mandan ellos.
        if len(asks) >= 3 and not .6 < local / abroad < 1.7:
            w, usd = 1.0, []
        total = local * w + abroad * (1 - w)
    elif local or abroad:
        total = local or abroad
    else:
        return None
    return {"certeza": _certainty(asks if local else [], local, abroad if usd else None, usd, ficha), "valor": int(round(total, -4)), "at": (ficha or {}).get("precios_at"), "avisos": len(asks) if local else 0, "mediana": int(median(asks)) if local else None,
            "usd": usd, "dolar": round(rate) if usd else None, "factor": round(factor, 2) if usd else None}


def value_international(ficha: dict | None, intl_asks_usd: list[float], rate: float, factor: float = 1.0) -> dict | None:
    """Valor usado afuera (en USD sin recargo de mercado chileno) para evaluar avisos internacionales sin mezclar con Chile."""
    usd = [x for x in ((ficha or {}).get("usd") or [] if (ficha or {}).get("precios_at") else []) if isinstance(x, (int, float)) and 50 < x < 20000][:2]
    ficha_n = ((ficha or {}).get("usd_n") or 0) if usd else 0
    ficha_mid = ((ficha or {}).get("usd_mid") or (sum(usd) / len(usd))) if usd else None
    if mixed(usd):
        ficha_mid, usd, ficha_n = None, [], 0

    clean_asks = sorted(float(u) for u in (intl_asks_usd or []) if isinstance(u, (int, float)) and 50 <= u <= 100_000)
    asks_mid = median(clean_asks) * .95 if len(clean_asks) >= 3 else None

    if ficha_mid and asks_mid:
        # Con ficha comprobada (≥2 precios recientes/vendidos), manda la ficha para evitar sesgo de avisos caros sin vender.
        w_ficha = 1.0 if ficha_n >= 2 else .5
        usd_val = ficha_mid * w_ficha + asks_mid * (1 - w_ficha)
    elif ficha_mid:
        usd_val = ficha_mid
    elif asks_mid:
        usd_val = asks_mid
    else:
        return None

    tight_f = bool(usd) and max(usd) <= min(usd) * 1.6
    agree = bool(ficha_mid and asks_mid) and .7 < asks_mid / ficha_mid < 1.4
    tight_a = bool(clean_asks) and max(clean_asks) <= min(clean_asks) * 2.2
    if (ficha_n >= 3 and tight_f) or (ficha_n >= 2 and len(clean_asks) >= 3 and agree):
        certeza = "alta"
    elif (ficha_n >= 2 and max(usd) <= min(usd) * 2.2) or (len(clean_asks) >= 3 and tight_a):
        certeza = "media"
    else:
        certeza = "baja"

    return {
        "certeza": certeza,
        "valor": int(round(usd_val * rate * factor, -4)),  # referencia equivalente usada en Chile
        "usd_mid": round(usd_val, 2),                      # valor justo usado afuera en USD (sin factor Chile)
        "at": (ficha or {}).get("precios_at"),
        "avisos": 0,
        "avisos_intl": len(clean_asks) if asks_mid else 0,
        "mediana_usd": int(round(median(clean_asks))) if asks_mid else None,
        "usd": usd,
        "dolar": round(rate),
        "factor": round(factor, 2),
        "scope": "international",
    }


def priced(ficha: dict | None) -> bool:
    """¿Ya se buscó su precio, comprobando cifra por cifra, hace menos de 45 días?"""
    at = (ficha or {}).get("precios_at")
    return bool(at) and datetime.now(timezone.utc) - datetime.fromisoformat(at) < timedelta(days=45)


def ensure(listings: list[dict], settings: dict, log, only_prices: bool = False) -> None:
    """Primero se identifica cada modelo; recién entonces se busca el precio de esa versión. Lo que no se pudo identificar no se tasa."""
    from .equipo import guarded

    groups: dict[str, list[dict]] = {}
    for l in listings:
        if key := scoring.model_key(l.get("ai")):
            groups.setdefault(key, []).append(l)
    known = db.get_fichas(list(groups))
    todo = [(k, g) for k, g in groups.items() if not fresh(known.get(k))]
    if todo and not only_prices:
        from . import jobs
        log(f"Investigador: identificando {len(todo)} modelos en internet…")
        done_r = [0]
        jobs.progress(0, len(todo), "Investigando modelos")

        def run_r(b):
            _research(b, settings, log)
            done_r[0] += len(b)
            jobs.progress(done_r[0], len(todo), "Investigando modelos")

        ranker.parallel(guarded(run_r, log, "Investigador"), [todo[i:i + PER_CALL] for i in range(0, len(todo), PER_CALL)], 3)
        known = db.get_fichas(list(groups))
    ready = [(k, g) for k, g in groups.items() if (known.get(k) or {}).get("ok") and not priced(known[k])]
    if ready:
        from . import jobs
        log(f"Tasador: buscando el precio usado de {len(ready)} modelos ya identificados…")
        done_p = [0]
        jobs.progress(0, len(ready), "Tasando precios afuera")

        def run_p(kg):
            reprice(kg[0], known[kg[0]], [l["title"][:90] for l in kg[1][:4]], settings, log)
            done_p[0] += 1
            jobs.progress(done_p[0], len(ready), "Tasando precios afuera")

        ranker.parallel(guarded(run_p, log, "Tasador"), ready, 4)


def reprice(key: str, ficha: dict, titles: list[str], settings: dict, log=lambda _msg: None, question: str = "") -> dict:
    got = ranker.price(ficha, titles, settings, question)
    db.merge_ficha(key, {**got, "precios_at": db.now()})
    log(f"  Tasador · {ficha.get('nombre')}: " + (f"{got['usd_n']} precios recientes comprobados, US${got['usd'][0]}–{got['usd'][1]}." if got["usd"] else "ningún precio reciente comprobado de esa versión."))
    return got


def _ask(batch: list[tuple[str, list[dict]]]) -> list[dict]:
    return [{"m": i, "marca": g[0]["ai"]["brand"], "modelo": g[0]["ai"]["model"], "titulos": [l["title"][:90] for l in g[:4]]} for i, (_, g) in enumerate(batch)]


def enrich_ficha_images(key: str, ficha: dict | None = None, *, limit: int = 6, force: bool = False) -> list[dict]:
    """Extrae y guarda fotos reales de producto desde las fuentes autorizadas (`src` y `precios`) de la ficha (0 cuota IA)."""
    sheet = ficha if isinstance(ficha, dict) else db.get_fichas([key]).get(key)
    if not sheet:
        return []
    cached = sheet.get("imagenes")
    if isinstance(cached, list) and cached and not force:
        return cached[:limit]
    page_urls: list[str] = []
    for raw_u in [*(sheet.get("src") or []), *(p.get("url") for p in (sheet.get("precios") or [])[:2] if isinstance(p, dict))]:
        if isinstance(raw_u, str) and raw_u.startswith("https://"):
            resolved = ranker.resolve_redirect_url(raw_u) or raw_u
            if resolved.startswith("https://") and resolved not in page_urls:
                page_urls.append(resolved)
    found: list[dict] = []
    seen: set[str] = set()
    for page_u in page_urls[:4]:
        for im in photos.extract_page_images(page_u, limit=4):
            u = im.get("url")
            if u and u not in seen:
                seen.add(u)
                found.append(im)
            if len(found) >= limit:
                break
        if len(found) >= limit:
            break
    if found:
        db.merge_ficha(key, {"imagenes": found})
    return found[:limit]


def _research(batch: list[tuple[str, list[dict]]], settings: dict, log) -> None:
    for i, got in ranker.research(_ask(batch), settings).items():
        key, group = batch[i]
        db.merge_ficha(key, got)
        if got.get("ok") and got.get("src"):
            try:
                enrich_ficha_images(key, got, force=True)
            except Exception:
                pass
        log(f"  Investigador · {got.get('nombre') or group[0]['ai']['model']}: " + (f"{len(got['src'])} fuentes." if got["ok"] else "sin datos confiables."))
