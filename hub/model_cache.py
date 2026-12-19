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
from statistics import median

from . import db, fichas, imports, scoring

# Señales de que este ejemplar tiene algo especial que conviene que revise la IA y no la caché rápida.
_COMPLEX_RE = re.compile(
    r"\b(?:upgrade(?:s)?|upgradeada|modificad[ao]s?|pastillas?\s+cambiadas?|c[aá]psulas?\s+cambiadas?|"
    r"repintad[ao]|para\s+reparar|da[ñn]ad[ao]|quebrad[ao]|fisura|grieta|rot[ao]|proyecto|"
    r"luthier|custom\s+shop|sin\s+pastillas|cuerpo\s+solo|m[aá]stil\s+solo|neck\s+only|body\s+only|"
    r"pack\s+guitarra|\+\s*(?:ampli(?:ficador)?|amp|pedal(?:es|era)?|interfaz)|zurda|left[- ]?handed)\b",
    re.I,
)
_NO_TRADE_RE = re.compile(
    r"\b(?:no|sin|ni)\s+(?:acepto\s+|hago\s+|se\s+)?(?:permut|cambio)|\bsol[oa]\s+(?:la\s+)?venta\b|"
    r"\bno\s+trades?\b|\bcash\s+only\b|\bnot\s+interested\s+in\s+trades?\b",
    re.I,
)
_BRAND_ALIASES = {
    "esp": "esp_ltd",
    "ltd": "esp_ltd",
}


def _norm(s: str | None) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(s or "").lower()) if not unicodedata.combining(c))


def _compact_codes(text: str) -> str:
    """Compacta códigos separados con espacio o guión: «EC-1000» / «RG 5170B» → «ec1000» / «rg5170b»."""
    return re.sub(r"(?<=[a-z])[\s-]+(?=\d{2,})", "", _norm(text))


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
    """Huella del perfil y setup actual: si cambia el perfil, el calce en caché caduca automáticamente."""
    blob = json.dumps(
        {
            "p": (settings.get("buyer_profile") or "").strip(),
            "g": settings.get("my_guitars") or [],
            "r": settings.get("my_roles") or [],
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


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


def _model_code(entry: dict) -> str | None:
    """Extrae el código alfanumérico distintivo del modelo (ej. «rg5170b», «ec1000», «js32», «rgdr4327r»)."""
    compact = _compact_codes(f"{entry.get('model') or ''} {entry.get('std_name') or ''}")
    codes = [
        w for w in re.findall(r"[a-z0-9]+", compact)
        if re.search(r"[a-z]", w) and re.search(r"\d{2,}", w) and not re.fullmatch(r"(?:19|20)\d\d", w) and len(w) >= 3
    ]
    if not codes:
        return None
    # Prefiere el código más específico (más largo).
    return max(codes, key=len)


def match_cached_model(listing: dict, catalog: dict[str, dict], p_hash: str) -> dict | None:
    """Devuelve un modelo de la biblioteca SOLO si el aviso coincide de forma clara e inequívoca (0 falsos positivos)."""
    if not catalog or listing.get("notes") or (listing.get("note_thread") or []):
        return None
    title = str(listing.get("title") or "").strip()
    desc = str(listing.get("description") or "").strip()
    if len(title) < 6:
        return None
    if _COMPLEX_RE.search(title) or _COMPLEX_RE.search(desc[:400]):
        return None

    title_brands = _brands_in_text(title)
    if not title_brands:
        return None
    compact_title = _compact_codes(title)
    title_tokens = set(re.findall(r"[a-z0-9]+", compact_title))
    title_has_genesis = "genesis" in title_tokens
    norm_title = _norm(title)

    hits: list[tuple[int, int, dict]] = []  # (specificity, sample_count, entry)
    for entry in catalog.values():
        if entry.get("profile_hash") != p_hash:
            continue
        if entry.get("cal") is None or entry.get("niv") is None or not entry.get("base_clp"):
            continue
        bf = _brand_family(entry.get("brand"))
        if not bf or bf not in title_brands:
            continue
        entry_genesis = "genesis" in _norm(f"{entry.get('std_name') or ''} {entry.get('model') or ''}")
        if entry_genesis != title_has_genesis:
            continue

        code = _model_code(entry)
        std_norm = _norm(entry.get("std_name"))
        if code and code in title_tokens:
            # Si es una serie con variantes de 7/8 cuerdas, exige que coincidan las cuerdas si aparecen en el modelo.
            if re.search(r"\b7\b", std_norm) and not re.search(r"(?:7|siete)", norm_title):
                continue
            if re.search(r"\b8\b", std_norm) and not re.search(r"(?:8|ocho)", norm_title):
                continue
            hits.append((len(code) + 20, int(entry.get("sample_count") or 1), entry))
        elif std_norm and len(std_norm) >= 10 and std_norm in norm_title:
            hits.append((len(std_norm), int(entry.get("sample_count") or 1), entry))

    if not hits:
        return None
    hits.sort(key=lambda x: (-x[0], -x[1]))
    # Si empatan dos modelos distintos con igual especificidad, mejor no adivinar: que lo evalúe la IA.
    if len(hits) >= 2 and hits[0][0] == hits[1][0] and hits[0][2]["key"] != hits[1][2]["key"]:
        return None
    return hits[0][2]


def build_cached_ai(listing: dict, entry: dict, settings: dict, *, rate: float | None = None, market_factor: float = 1.0) -> dict:
    """Construye el análisis completo de un aviso nuevo reutilizando la evaluación memorizada del modelo (0 tokens IA)."""
    txt = f"{listing.get('title') or ''} {(listing.get('description') or '')[:500]}"
    no_trade = bool(_NO_TRADE_RE.search(txt))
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
        "headline": entry.get("headline") or f"{entry.get('std_name') or 'Modelo conocido'} (desde biblioteca).",
        "summary": entry.get("headline") or "",
        "pros": list(entry.get("pros") or [])[:2],
        "cons": list(entry.get("cons") or [])[:2],
        "red_flags": [],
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
