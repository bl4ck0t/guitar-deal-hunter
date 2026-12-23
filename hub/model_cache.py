"""Biblioteca persistente de modelos evaluados (caché + preferencias del usuario).

Guarda en SQLite (`models`) la evaluación base por modelo (calce, nivel, valor usado, tope,
nombre estandarizado) y las notas de modelo del usuario (ej. «no me gusta el diseño»).
Así los avisos nuevos de modelos ya conocidos se puntúan al instante con 0 cuota IA, y toda
preferencia sobre un modelo se hereda automáticamente en futuras publicaciones.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from statistics import median

from . import db, fichas, imports, revision, scoring

# Señales de que este ejemplar tiene algo especial que conviene que revise la IA y no la caché rápida.
_COMPLEX_RE = re.compile(
    r"(?:\b(?:upgrade(?:s)?|upgradeada|modificad[ao]s?|pastillas?\s+cambiadas?|c[aá]psulas?\s+cambiadas?|"
    r"repintad[ao]|para\s+reparar|da[ñn]ad[ao]|quebrad[ao]|fisura|grieta|rot[ao]|proyecto|"
    r"luthier|custom\s+shop|sin\s+pastillas|cuerpo\s+solo|m[aá]stil\s+solo|neck\s+only|body\s+only|"
    r"r[eé]plicas?|copia|clon|imitaci[oó]n|no\s+original|tipo|estilo|busco|compro|"
    r"pack|combo|zurda|left[- ]?handed)|(?:\+|\by|\bcon|\bmas|\bm[aá]s)\s*(?:ampli(?:ficador)?|amp|pedal(?:es|era)?|interfaz))\b",
    re.I,
)
_BRAND_ALIASES = {
    "esp": "esp_ltd",
    "ltd": "esp_ltd",
}


def _norm(s: str | None) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(s or "").lower()) if not unicodedata.combining(c))


def _brand_family(brand: str | None) -> str:
    words = re.findall(r"[a-z0-9]+", _norm(brand))
    if not words:
        return ""
    return _BRAND_ALIASES.get(words[0], words[0])


def _brands_in_text(text: str) -> set[str]:
    norm = _norm(text)
    tokens = set(re.findall(r"[a-z0-9]+", norm))
    out = {_BRAND_ALIASES.get(t, t) for t in tokens if len(t) >= 3}
    if "music man" in norm or "ebmm" in tokens:
        out.add("music")
    return out


def profile_hash(settings: dict) -> str:
    """Huella de lo que decide el calce. Tasar una guitarra tuya o cambiarle la foto no bota lo ya evaluado."""
    from . import vara
    mine = sorted(str(scoring.build_key(g.get("marca"), g.get("modelo"))) for g in settings.get("my_guitars") or [] if g.get("tipo") != "equipo")
    return hashlib.sha256(json.dumps([vara.mark(settings), mine]).encode()).hexdigest()[:16]


def sync_catalog(rows: list[dict], raw_fichas: dict[str, dict], settings: dict) -> dict[str, dict]:
    """Sincroniza la tabla `models` a partir de los avisos ya evaluados (1 sola transacción, 0 cuota IA)."""
    p_hash = profile_hash(settings)
    by_key: dict[str, list[dict]] = {}
    for l in rows:
        ai = l.get("ai") or {}
        if not ai.get("parts") or ai.get("verdict") not in scoring.PRICED or ai.get("from_cache"):
            continue
        raw_k = scoring.model_key(ai)
        if not raw_k:
            continue
        ck = fichas.canon(raw_k, raw_fichas.get(raw_k))
        by_key.setdefault(ck, []).append(l)

    entries: list[dict] = []
    for ck, group in by_key.items():
        # Usa `before_note` cuando exista para que castigos de un vendedor puntual no contaminen el modelo.
        parts_list = [(l["ai"].get("before_note") or l["ai"]["parts"]) for l in group]
        cals = [float(p["cal"]) for p in parts_list if p.get("cal") is not None]
        nivs = [float(p["niv"]) for p in parts_list if p.get("niv") is not None]
        bases = [int(p["base"]) for p in parts_list if p.get("base")]
        if not cals or not nivs or not bases:
            continue
        topes = [float(p["tope"]) for p in parts_list if p.get("tope") is not None and not p.get("descartada")]
        shared_tope = None
        if topes:
            yes, no = len(topes), len(parts_list) - len(topes)
            if yes > no or (yes == no and median(cals) <= 4):
                shared_tope = min(topes)

        # Prefiere un ejemplar verificado para metadatos limpios (marca, modelo, origen, pros/cons).
        best = max(group, key=lambda l: (bool(l["ai"].get("verified")), float(l.get("ai_score") or 0)))
        bai = best["ai"]
        ficha = raw_fichas.get(scoring.model_key(bai) or "") or raw_fichas.get(ck)
        std_name, _ = scoring.standardize_name(best, ficha)
        entries.append({
            "key": ck,
            "std_name": std_name or bai.get("std_name") or f"{bai.get('brand') or ''} {bai.get('model') or ''}".strip() or ck,
            "brand": bai.get("brand"),
            "model": bai.get("model"),
            "origin": bai.get("origin"),
            "cal": round(float(median(cals)), 2),
            "niv": round(float(median(nivs)), 2),
            "base_clp": int(round(float(median(bases)), -4)) or int(median(bases)),
            "tope": shared_tope,
            "headline": str(bai.get("headline") or "")[:160],
            "pros": list(bai.get("pros") or [])[:2],
            "cons": list(bai.get("cons") or [])[:2],
            "sample_count": len(group),
            "verified": any(bool(l["ai"].get("verified")) for l in group),
            "profile_hash": p_hash,
        })

    if entries:
        db.upsert_models_bulk(entries)
    return db.get_models_map()


# Palabras que separan versiones de un mismo modelo: si el aviso nombra una que la biblioteca no, puede ser otra guitarra.
_VERSIONS = {name: re.compile(rx) for name, rx in {
    "se": r"\bse\b(?! (?:vend|remat|perm|camb|ofre|busc|regal|entreg|envi|acept|us)\w*)", "s2": r"\bs2\b", "méxico": r"\bmim\b|\bmexic\w*", "japón": r"\bmij\b|\bcij\b|\bjapan\w*|\bjapon\w*", "eeuu": r"\busa\b|\bamerican[ao]?\b", "player": r"\bplayer\b",
    "ii": r"\bii\b|\b2\b", "plus": r"\bplus\b", "deluxe": r"\bdeluxe\b", "ultra": r"\bultra\b", "elite": r"\belite\b", "professional": r"\bprofessional\b|\bpro\b", "performer": r"\bperformer\b",
    "special": r"\bspecial\b", "studio": r"\bstudio\b", "custom": r"\bcustom\b(?! shop)", "custom shop": r"\bcustom shop\b", "standard": r"\bstandard\b", "classic": r"\bclassic\b", "junior": r"\bjunior\b|\bjr\b",
    "vintage": r"\bvintage\b|\bvintera\b|\bavri\b|\breissue\b", "affinity": r"\baffinity\b|\bbullet\b", "squier": r"\bsquier\b", "ltd": r"\bltd\b", "e-ii": r"\be-?ii\b", "prestige": r"\bprestige\b", "premium": r"\bpremium\b",
    "j.custom": r"\bj[. -]?custom\b", "genesis": r"\bgenesis\b", "firma": r"\bsignature\b|\bkirk\b|\bpetrucci\b|\bsatriani\b|\bvai\b", "hsh": r"\bhsh\b", "hss": r"\bhss\b", "hh": r"\bhh\b", "sss": r"\bsss\b",
    "floyd": r"\bfr\b|\bfloyd\b", "ht": r"\bht\b|\bhardtail\b", "evertune": r"\bevertune\b", "multiescala": r"\bms\b|\bmulti-?(?:escala|scale)\b|\bfanned\b",
    "zurda": r"\bzurd[ao]\b|\blefty\b|\bleft[- ]?hand", "barítono": r"\bbariton\w*", "7": r"\b7\b|\bsiete\b", "8": r"\b8\b|\bocho\b"}.items()}
# Las que cambian la guitarra aunque el código sea el mismo: tienen que venir en el aviso, no basta con que las diga la biblioteca.
_DISTINCT = {"se", "s2", "squier", "genesis", "custom shop", "j.custom", "floyd", "ht", "evertune", "multiescala", "zurda", "barítono", "7", "8"}
# Lo que un título puede agregar sin cambiar qué guitarra es.
_PLAIN = frozenset("""guitarra guitarras guitar electrica electricas electrico electric serie series vendo vende venta ventas permuto permuta permutas cambio vop vp v o p u y e a de del la el los las
    un una en con sin se solo remato oferta urgente conversable impecable excelente buen buena perfecto perfecta estado condiciones muy como nueva nuevo casi poco uso usada usado original cuerdas 6 seis color
    negra negro black blanca blanco white roja rojo red azul blue verde green amarilla amarillo yellow gris gray grey cafe brown natural dorada gold plateada silver morada purple rosada pink mate matte satin gloss
    burst sunburst case hardcase estuche funda bolso bag gigbag""".split())


@lru_cache(maxsize=8192)
def _versions(text: str) -> frozenset[str]:
    flat = _norm(text)
    return frozenset(k for k, rx in _VERSIONS.items() if rx.search(flat))


def same_version(title: str, name: str, *, has_code: bool) -> bool:
    """¿El título y el modelo de la biblioteca nombran la misma versión? Con un código igual, importa lo que el título agrega y lo que cambia la guitarra."""
    ours, theirs = _versions(title), _versions(name)
    return ours <= theirs and not (theirs - ours) & _DISTINCT if has_code else ours == theirs


@lru_cache(maxsize=8192)
def _words(text: str) -> frozenset[str]:
    out = frozenset(scoring._key_words(text))
    return out - {"esp"} if "ltd" in out else out


@lru_cache(maxsize=8192)
def _own_code(name: str) -> str | None:
    """El código que nombra al modelo por sí solo («rg5170b», «ec1000»). «Custom 22» no: también hay una SE."""
    codes = [w for w in scoring._key_words(name) if scoring._is_code(w) and re.search(r"[a-z]", w) and not re.match(r"[a-z]{5,}\d", w)]
    return max(codes, key=len, default=None)


def is_model(listing: dict, entry: dict) -> bool:
    """¿El aviso es, sin ninguna duda, ese modelo de la biblioteca? Si el título dice algo más, o el precio no calza, lo lee la IA: son unos 500 tokens."""
    title, desc = str(listing.get("title") or ""), str(listing.get("description") or "").strip()
    price, base = listing.get("price") or 0, entry.get("base_clp") or 0
    name = f"{entry.get('std_name') or ''} {entry.get('model') or ''}"
    code, words = _own_code(name), _words(title)
    if code not in words if code else desc or words - _PLAIN != _words(name) - _PLAIN:
        return False
    if _COMPLEX_RE.search(title) or _COMPLEX_RE.search(desc[:400]):
        return False
    if price >= scoring.FAKE_PRICE and base and not .4 * base <= price <= 2 * base:  # a ese precio suele ser otra versión
        return False
    return not code or same_version(title, name, has_code=True)


def match_cached_model(listing: dict, catalog: dict[str, dict], p_hash: str) -> dict | None:
    """El modelo de la biblioteca que corresponde al aviso, solo si coincide de forma clara e inequívoca."""
    if not catalog or listing.get("notes") or listing.get("note_thread") or not (brands := _brands_in_text(str(listing.get("title") or ""))):
        return None
    hits = [e for e in catalog.values() if e.get("profile_hash") == p_hash and e.get("cal") is not None and e.get("niv") is not None and e.get("base_clp")
            and _brand_family(e.get("brand")) in brands and is_model(listing, e)]
    # Si calzan dos modelos distintos, mejor no adivinar.
    return hits[0] if len(hits) == 1 else None


def known_text(name: str) -> dict:
    """Textos de un aviso puntuado solo por su modelo: no se repite lo que se dijo de otra guitarra (sus golpes, su dueño, su permuta)."""
    line = f"{re.sub(r' +', ' ', name).strip() or 'Modelo conocido'}: nota según su modelo; este aviso todavía no se ha leído a fondo."
    return {"headline": line, "summary": line, "pros": [], "cons": [], "red_flags": []}


def build_cached_ai(listing: dict, entry: dict, settings: dict, *, rate: float | None = None, market_factor: float = 1.0) -> dict:
    """Construye el análisis completo de un aviso nuevo reutilizando la evaluación memorizada del modelo (0 tokens IA)."""
    no_trade = revision.trade(listing) is False
    base_parts = {
        "cal": float(entry["cal"]),
        "niv": float(entry["niv"]),
        "est": 8.0,
        "base": int(entry["base_clp"]),
        "riesgo": 0.0,
        "nota": 0.0,
        "tope": float(entry["tope"]) if entry.get("tope") is not None else None,
        "sin_permuta": no_trade,
    }
    parts = dict(base_parts)
    has_pref = abs(float(entry.get("user_nota") or 0)) > 0 or bool(entry.get("user_discard"))
    if has_pref:
        parts["nota"] = float(entry.get("user_nota") or 0.0)
        if entry.get("user_discard"):
            parts["descartada"] = True
            parts["tope"] = min(30.0, 30.0 if parts["tope"] is None else parts["tope"])

    res = {
        "parts": parts,
        **({"before_note": base_parts} if has_pref else {}),
        "verdict": "precio_justo",
        "brand": entry.get("brand"),
        "model": entry.get("model"),
        "origin": entry.get("origin"),
        **known_text(entry.get("std_name") or f"{entry.get('brand') or ''} {entry.get('model') or ''}"),
        "llm": "Caché · modelo conocido",
        "from_cache": True,
        "at": db.now(),
    }
    scored = imports.apply_scoring(res, listing, settings, rate=rate, market_factor=market_factor)
    std_name, display_title = scoring.standardize_name({**listing, "ai": scored})
    if std_name:
        scored["std_name"] = std_name
    if display_title:
        scored["display_title"] = display_title
    return scored
