"""Fichas por modelo: especificaciones y precios investigados en internet, con sus fuentes.

Claude de memoria se equivoca («MS» no siempre es multiescala, no toda LTD trae Fishman). Cada modelo se investiga una vez,
se guarda, y de ahí salen los datos que la app afirma. El valor combina lo investigado con los avisos reales de Chile.
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from statistics import median

import httpx

from . import db, market_study, photos, ranker, scoring

MAX_AGE = timedelta(days=90)  # las especificaciones no cambian; los precios sí
PER_CALL = 3
PRICES_V = 2  # versión de la búsqueda de precios: desde la 2 siempre busca primero el de la guitarra nueva
NEW_IN_CHILE = 1.06  # lo que cuesta una nueva en tiendas chilenas frente a afuera, medido con los modelos que se hallaron en ambas
CLOSES = .95  # lo publicado suele cerrarse algo más abajo
LIKE_NEW = .9  # usados desde este porcentaje de la nueva no se creen
DOLLAR_FALLBACK = 1000.0


def fresh(ficha: dict | None) -> bool:
    return bool(ficha) and "ok" in ficha and datetime.now(timezone.utc) - datetime.fromisoformat(ficha["at"]) < MAX_AGE


_no_rate: dict[str, float] = {}  # moneda → cuándo falló: con el sitio caído no se espera de nuevo en cada recálculo


def _daily(name: str, url: str, read: Callable[[dict], object]):
    """Dato público que se consulta una vez al día. Si no responde, el último conocido."""
    saved = db.get_fichas([f"_{name}"]).get(f"_{name}")
    if saved and datetime.now(timezone.utc) - datetime.fromisoformat(saved["at"]) < timedelta(hours=20):
        return saved["valor"]
    if time.monotonic() - _no_rate.get(name, -1e9) > 1800:
        try:
            if value := read(httpx.get(url, timeout=4, verify=photos._ssl_context()).json()):
                db.save_ficha(f"_{name}", {"valor": value})
                return value
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, ZeroDivisionError, OSError):
            pass
        _no_rate[name] = time.monotonic()
    return saved["valor"] if saved else None


def _observed(name: str) -> float | None:
    """Valor del día en pesos (mindicador.cl)."""
    return _daily(name, f"https://mindicador.cl/api/{name}", lambda d: v if 300 < (v := float(d["serie"][0]["valor"])) < 3000 else None)


def dollar() -> float:
    return _observed("dolar") or DOLLAR_FALLBACK


def euro() -> float | None:
    """Para convertir anuncios publicados en EUR."""
    return _observed("euro")


def in_dollars(coin: str) -> float | None:
    """Cuántos dólares vale una unidad de esa moneda (frankfurter.dev, con los datos del Banco Central Europeo)."""
    if coin == "USD":
        return 1.0
    rates = _daily("monedas", "https://api.frankfurter.dev/v1/latest?base=USD", lambda d: {k: float(v) for k, v in d["rates"].items()})
    return 1 / rates[coin] if rates and coin in rates else None


def canon(key: str, ficha: dict | None) -> str:
    """Nombre único del modelo: «SE Holcomb 7» y «Mark Holcomb SVN» llegan a la misma ficha, así que comparten precios."""
    if not ficha or not ficha.get("ok") or not ficha.get("nombre"):
        return key
    brand, version = key.split(" ")[0], key.partition(" @")[2] or None
    name = re.sub(r"\(.*?\)", " ", ficha["nombre"])
    name = re.sub(rf"^\s*{re.escape(brand)}\b", " ", name, flags=re.I)
    return scoring.model_key({"brand": brand, "model": name, "verdict": "buena", "version": version}) or key


def other_version(basis: dict, own: int | None, verified: bool) -> bool:
    """¿El aviso es de otra versión que la que se tasó? Pasa con nombres vagos, réplicas y copias («Dean Flying V», «PRS no original»): lo que se ve
    en el aviso vale menos de la mitad o más del doble. Ahí el precio del modelo no sirve, salvo que lo respalden ventas y nadie haya mirado las fotos."""
    if not own or .5 <= own / basis["valor"] <= 2:
        return False
    return verified or basis["certeza"] == "baja"


def add_ask(asks: dict[str, list[int]], seen: dict[tuple, list], key: str, listing: dict) -> None:
    """Suma lo que pide un aviso. El mismo aviso publicado de nuevo (mismo modelo y precio, y mismo vendedor o alguno sin nombre) cuenta una vez."""
    price, seller = listing.get("price") or 0, listing.get("seller")
    if price < scoring.FAKE_PRICE:
        return
    sellers = seen.setdefault((key, price), [])
    if not sellers or seller and None not in sellers and seller not in sellers:
        asks.setdefault(key, []).append(price)
    sellers.append(seller or None)


def market_factor(sheets: dict[str, dict], asks: dict[str, list[int]], rate: float) -> float:
    """Cuánto más (o menos) se paga una usada en Chile que afuera, medido con los modelos que tienen varios avisos aquí. Con pocos casos, se asume lo mismo."""
    ratios = []
    for key, f in sheets.items():
        prices, guess = [p for p in asks.get(key, []) if p >= 50_000], f.get("tasada") or {}
        found = f.get("usd_mid") if f.get("precios_at") and (f.get("usd_n") or 0) >= 2 and not mixed(f.get("usd")) else None
        if len(prices) >= 3 and (abroad := found or guess.get("usada")) and .5 < (r := median(prices) * CLOSES / (abroad * rate)) < 2:
            ratios.append(r)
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


def _retail_reference(ficha: dict | None, rate: float, factor: float) -> tuple[int | None, str | None, str | None]:
    """Precio referencia NUEVA en tienda (prioriza tienda chilena CLP; si no, retail USD convertido)."""
    if not isinstance(ficha, dict):
        return None, None, None
    n_clp = ficha.get("nuevo_clp")
    n_url = ficha.get("nuevo_url") if isinstance(ficha.get("nuevo_url"), str) else None
    if isinstance(n_clp, (int, float)) and not isinstance(n_clp, bool) and 80_000 <= n_clp <= 25_000_000:
        return int(round(n_clp, -4)), "chile", n_url
    n_usd = ficha.get("nuevo_usd")
    if isinstance(n_usd, (int, float)) and not isinstance(n_usd, bool) and 100 <= n_usd <= 25_000:
        return int(round(float(n_usd) * float(rate) * min(max(float(factor or 1.0), .9), NEW_IN_CHILE), -4)), "global", n_url
    return None, None, None


def _center(proof: list[tuple[float, float]]) -> float | None:
    """Centro de varios precios según cuánto se le cree a cada uno. Con tres o más, el que se escapa del resto no cuenta."""
    if len(proof) >= 3:
        mid = median(v for v, _ in proof)
        proof = [(v, w) for v, w in proof if mid / 1.7 < v < mid * 1.7]
    weight = sum(w for _, w in proof)
    return round(math.exp(sum(w * math.log(v) for v, w in proof) / weight), 2) if weight else None


def _new_reference(ficha: dict | None, guess: dict, rate: float, factor: float) -> tuple[int | None, str | None, str | None, str | None]:
    """(precio nueva en Chile, de dónde, enlace, tipo). El tipo es None si es el modelo exacto a precio de hoy; si no, reemplazo, antiguo o estimada.
    Una cifra de internet que no calza con lo que cuesta esa serie es de otra versión, de una oferta vieja o de una usada: manda la tasación."""
    price, src, url = _retail_reference(ficha, rate, factor)
    kind = (ficha or {}).get("nuevo_de") if price else None
    if usd := guess.get("nueva"):
        known = int(round(usd * rate * min(max(float(factor or 1.0), .9), NEW_IN_CHILE), -4))
        if not price or kind == "antiguo" or (guess.get("seguro") or 1) >= 2 and not .7 < price / known < 1.45:
            return known, "global", None, "estimada"
    return price, src, url, kind


def value(
    ficha: dict | None,
    asks: list[int],
    rate: float,
    factor: float = 1.0,
    *,
    study: dict | None = None,
    model_key: str = "",
    title: str = "",
) -> dict | None:
    """Valor justo usado en buen estado y de dónde sale. None si no hay con qué respaldarlo.

    Una sola regla para todas las guitarras. Contrasta:
    1) Lo que se halló usada (avisos de Chile + ventas de afuera),
    2) La NUEVA menos lo que pierde al usarse (~30% según segmento), buscada en tiendas o, si no, tasada (`tasacion.py`),
    3) Banda del segmento en el estudio de mercado global (ej. todas las Ibanez Prestige en Chile).
    """
    # Los rangos antiguos se anotaron sin comprobar cada precio ni su fecha (los había de hace 10 años): ya no cuentan.
    usd = [x for x in ((ficha or {}).get("usd") or [] if (ficha or {}).get("precios_at") else []) if isinstance(x, (int, float)) and 50 < x < 20000][:2]
    mid = ficha.get("usd_mid") if usd else None  # centro de los precios hallados uno por uno
    asks = sorted(p for p in asks if p >= 50_000)
    guess = (ficha or {}).get("tasada") or {}
    sure = (guess.get("seguro") or 1) / 3
    vintage = market_study.is_vintage_model(ficha, f"{model_key} {title}")
    nuevo_ref, nuevo_src, nuevo_url, nuevo_de = _new_reference(ficha, guess, rate, factor)
    seg_ctx = market_study.segment_context(ficha, model_key, study, title=title) if (study is not None or nuevo_ref is not None) else None
    used_ratio = float(seg_ctx["used_ratio"]) if seg_ctx else 0.70
    max_ratio = float(seg_ctx["max_ratio"]) if seg_ctx else 0.78

    # En segmentos boutique / ilíquidos en Chile (liquidez baja) el recargo sobre lo que se paga afuera NO aplica:
    # hay pocos compradores en efectivo para tickets altos, así que el precio real en Chile tiende a <= 1.0× Reverb USA.
    eff_factor = float(factor)
    if seg_ctx and seg_ctx.get("liquidity") == "baja" and not vintage:
        raw_abroad = (mid or sum(usd) / len(usd)) * rate if usd else 0
        over = int(seg_ctx.get("peer_n") or 0) >= 6 and raw_abroad > (seg_ctx.get("peer_high") or 1e12)
        eff_factor = min(eff_factor, 0.94 if over else 1.0)

    # 1) Lo que se halló usada: avisos de Chile y ventas de afuera.
    local = median(asks) * CLOSES if len(asks) >= 2 else None
    abroad = (mid or sum(usd) / len(usd)) * rate * eff_factor if usd else None
    if local and abroad and (mixed(usd) or len(asks) >= 3 and not .6 < local / abroad < 1.7):
        abroad, usd = None, []  # en internet se encontró otra versión: mandan los avisos
    found = [(v, w) for v, w in ((local, .6 * min(len(asks), 6) if len(asks) >= 3 else 1.0), (abroad, max(.5, .5 * min((ficha or {}).get("usd_n") or 0, 4)))) if v]
    hallada = _center(found)

    # 2) Lo que debería valer usada: la nueva menos lo que pierde al usarse.
    retail_fair = round(nuevo_ref * used_ratio, -4) if nuevo_ref else None
    # Un precio de lista viejo no corrige a los usados de hoy, y a una vintage no la compara nadie con una nueva.
    ruler = None if vintage or nuevo_de == "antiguo" else nuevo_ref
    trusted = len(asks) >= 3 and nuevo_de == "estimada" and asks[-1 - len(asks) // 4] <= asks[len(asks) // 4] * 1.5  # varios avisos que coinciden pesan más que una nueva que solo se estimó

    # 3) El contraste. Nadie paga por una usada casi lo de una nueva: esos precios son de nuevas o avisos inflados, y no cuentan.
    contrast = None
    if hallada and ruler:
        contrast = "parece_nueva" if hallada >= ruler * LIKE_NEW and not trusted else "mas_cara" if hallada > retail_fair * 1.15 else "mas_barata" if hallada < retail_fair * .85 else "coincide"
        if not trusted:
            found = [(v, w) for v, w in found if v < ruler * LIKE_NEW]
    fits = lambda v: not (trusted and local) or local / 1.5 < v < local * 1.5  # y si no calzan con ellos, la que falla es la estimación
    proof = list(found)
    # Si aún se vende nueva, nueva y usada tasadas pesan igual; si la nueva es solo un equivalente, pesa más la usada. Medido contra avisos de 87 modelos.
    appraised = [(guess["usada"] * rate * eff_factor, 3.0 if guess.get("tipo") == "E" else 1.0)] if guess.get("usada") else []
    if ruler:
        appraised = [(v, w) for v, w in appraised if v < ruler * LIKE_NEW]
    if ruler or retail_fair and not vintage and not found:
        if nuevo_de == "estimada":
            appraised.append((retail_fair, 1.0))
        elif fits(retail_fair):
            proof.append((retail_fair, 1.0 if nuevo_de == "reemplazo" else 1.5))
    # La nueva y la usada tasadas vienen de la misma fuente: cuentan como una sola voz, no como dos contra los avisos.
    if (one := _center(appraised)) and fits(one):
        proof.append((one, 1.2 * sure))
    total = _center(proof)
    if total is None:
        return None

    tope_nueva = contrast == "parece_nueva"
    if ruler and not trusted and total > ruler * max_ratio:
        total, tope_nueva = round(ruler * max_ratio, -4), True

    certeza = _certainty(asks if local else [], local, abroad, usd, ficha)
    exact_new = nuevo_ref is not None and nuevo_de is None
    if contrast == "parece_nueva":
        certeza = "media" if exact_new else "baja"
    elif not hallada:
        certeza = "media" if nuevo_src == "chile" and exact_new else "baja"
    elif certeza == "baja" and (tope_nueva and exact_new or contrast == "coincide" and local):
        certeza = "media"  # dos fuentes que no se conocen dicen lo mismo

    ajustado_segmento = False
    if seg_ctx and not vintage and not nuevo_ref:
        peer_n = int(seg_ctx.get("peer_n") or 0)
        p_low = seg_ctx.get("peer_low")
        p_high = seg_ctx.get("peer_high")
        if certeza == "baja" and peer_n >= 4 and p_low and p_high:
            if total > p_high * 1.45:
                total = total * 0.60 + (p_high * 1.25) * 0.40
                ajustado_segmento = True
            elif total < p_low * 0.60:
                total = total * 0.60 + (p_low * 0.80) * 0.40
                ajustado_segmento = True
        elif local is None and seg_ctx.get("liquidity") == "baja" and peer_n >= 6 and p_high and total > p_high * 1.15:
            # Sin comparables locales del modelo exacto en un segmento ilíquido, anclamos parcialmente al P75 real de Chile.
            total = total * 0.55 + (p_high * 1.05) * 0.45
            ajustado_segmento = True

    out = {
        "certeza": certeza,
        "valor": int(round(total, -4)),
        "at": (ficha or {}).get("precios_at"),
        "avisos": len(asks) if local else 0,
        "mediana": int(median(asks)) if local else None,
        "usd": usd,
        "dolar": round(rate) if usd else None,
        "factor": round(eff_factor, 2) if usd else None,
    }
    if nuevo_ref is not None:
        out["nueva_clp"] = nuevo_ref
        out["nueva_src"] = nuevo_src
        if nuevo_url:
            out["nueva_url"] = nuevo_url
        out["ratio_usado"] = round(used_ratio, 2)
        out["usada_estimada"] = int(retail_fair)
        if hallada:
            out["usada_hallada"] = int(round(hallada, -4))
        if contrast:
            out["contraste"] = contrast
        if nuevo_de:
            out["nueva_de"] = nuevo_de
    if tope_nueva:
        out["tope_nueva"] = True
    if seg_ctx:
        out["segmento"] = seg_ctx["label"]
        out["ratio_usado"] = round(used_ratio, 2)
        if seg_ctx.get("liquidity"):
            out["liquidez_segmento"] = seg_ctx["liquidity"]
        if seg_ctx.get("retention_grade"):
            out["retencion_segmento"] = seg_ctx["retention_grade"]
        if seg_ctx.get("bid_ask_discount"):
            out["spread_negociacion"] = round(float(seg_ctx["bid_ask_discount"]), 2)
        if seg_ctx.get("note"):
            out["nota_segmento"] = seg_ctx["note"]
        if seg_ctx.get("peer_low") and seg_ctx.get("peer_high"):
            out["banda_segmento"] = [int(seg_ctx["peer_low"]), int(seg_ctx["peer_high"])]
        if seg_ctx.get("peer_n"):
            out["muestras_segmento"] = int(seg_ctx["peer_n"])
    if ajustado_segmento:
        out["ajustado_segmento"] = True
    return out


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
    if not ((ficha or {}).get("nuevo_clp") or (ficha or {}).get("nuevo_usd") or ((ficha or {}).get("precios_v") or 0) >= PRICES_V):
        return False  # se buscó cuando todavía no se exigía el precio de la nueva para contrastar
    return bool(at) and datetime.now(timezone.utc) - datetime.fromisoformat(at) < timedelta(days=45)


def ensure(listings: list[dict], settings: dict, log, only_prices: bool = False, *, retry_failed: bool = False, prices: bool = True) -> None:
    """Primero se identifica cada modelo; recién entonces se busca el precio de esa versión. Lo que no se pudo identificar no se tasa.
    Con prices=False queda solo identificado: el precio se busca después, y solo si la guitarra resulta buena."""
    from .equipo import guarded

    groups: dict[str, list[dict]] = {}
    for l in listings:
        if key := scoring.model_key(l.get("ai")):
            groups.setdefault(key, []).append(l)
    known = db.get_fichas(list(groups))
    todo = [(k, g) for k, g in groups.items() if not fresh(known.get(k)) or (retry_failed and not known[k].get("ok"))]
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
    ready = [(k, g) for k, g in groups.items() if prices and (known.get(k) or {}).get("ok") and not priced(known[k])]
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
    import time as _time
    t0 = _time.monotonic()
    got = ranker.price(ficha, titles, settings, question)
    clean = dict.fromkeys(("nuevo_clp", "nuevo_usd", "nuevo_url", "nuevo_de")) if got.get("nuevo_clp") or got.get("nuevo_usd") else {}  # la referencia nueva se cambia entera
    if not got.get("usd") and ficha.get("usd") and fresh({**ficha, "at": ficha.get("precios_at")}):  # esta vez no halló usadas: valen las que ya se comprobaron hace poco
        got = {**{k: v for k, v in got.items() if k not in ("precios", "usd", "usd_mid", "usd_n")}, **{k: ficha.get(k) for k in ("precios", "usd", "usd_mid", "usd_n")}}
    db.merge_ficha(key, {**clean, **got, "precios_at": db.now(), "precios_v": PRICES_V})
    sold_n = sum(1 for p in (got.get("precios") or []) if p.get("vendida") and p.get("misma"))
    parts = [
        f"{got['usd_n']} usados comprobados ({sold_n} vendidos), US${got['usd'][0]}–{got['usd'][-1]}"
        if got.get("usd")
        else "sin precios usados recientes comprobados"
    ]
    if got.get("nuevo_de"):
        parts.append("referencia nueva: " + ("modelo que la reemplaza" if got["nuevo_de"] == "reemplazo" else "precio de lista antiguo"))
    if got.get("nuevo_clp"):
        parts.append(f"nueva Chile ${got['nuevo_clp']:,}".replace(",", "."))
    elif got.get("nuevo_usd"):
        parts.append(f"nueva US${got['nuevo_usd']}")
    if got.get("descontinuada"):
        parts.append("descontinuada")
    parts.append(f"{_time.monotonic() - t0:.1f} s")
    log(f"  Tasador · {ficha.get('nombre') or key}: " + " · ".join(parts) + ".")
    return got


def confirmed(ai: dict) -> dict:
    """El país que comprobó el comprador, para que se investigue esa versión y no otra con el mismo nombre."""
    made = (ai.get("confirmado") or {}).get("origen")
    return {"origen_confirmado": made} if made else {}


def _ask(batch: list[tuple[str, list[dict]]]) -> list[dict]:
    return [{"m": i, "marca": g[0]["ai"]["brand"], "modelo": g[0]["ai"]["model"], "titulos": [l["title"][:90] for l in g[:4]], **confirmed(g[0]["ai"])} for i, (_, g) in enumerate(batch)]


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
