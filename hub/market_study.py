"""Agente de Estudio de Mercado Global: referencias de precios nuevos, retención usado (%) y bandas por segmento.

En lugar de tasar cada guitarra aislada (donde un solo aviso caro afuera puede inflar el «precio justo» por encima
del precio nueva de tienda), este módulo combina:
  1. Telemetría real del mercado chileno calculada desde todos los avisos locales del Hub (P25 / mediana / P75 por
     marca y gama, p. ej. Ibanez Prestige, ESP LTD 1000, Jackson Pro, Gibson Studio, PRS SE), con 0 cuota IA.
  2. Un Agente Investigador de Mercado Global (Google WebSearch) que estudia precios nuevos en tiendas chilenas e
     internacionales y porcentajes reales de depreciación usado/nuevo por segmento (guardado por 30 días en SQLite).

Cada guitarra luego se apoya en este estudio para:
  - Fijar un techo máximo coherente respecto a su precio nueva de tienda (ej. ~70% justo, ~78% tope en estado 8/10).
  - Balancear los precios históricos usados sin que un dato aislado sea determinante.
  - Contrastar estimaciones de baja certeza contra la banda real de su segmento (Marca × Gama).
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any

from . import db, scoring

STUDY_KEY = "_market_study"
STUDY_MAX_AGE = timedelta(days=30)

# Base de referencia calibrada para el mercado chileno e internacional (funciona con 0 cuota IA desde el día 1,
# y el Agente de Estudio de Mercado Global la refina con búsqueda web real cuando se ejecuta).
DEFAULT_SEGMENTS: dict[str, dict[str, Any]] = {
    "ibanez_jcustom": {
        "label": "Ibanez J.Custom (Japón)",
        "used_ratio": 0.74,
        "max_ratio": 0.82,
        "new_clp_band": [3_200_000, 4_600_000],
        "used_clp_band": [2_100_000, 3_400_000],
    },
    "ibanez_signature_jp": {
        "label": "Ibanez Signature Japón (PIA / JEM / UV)",
        "used_ratio": 0.70,
        "max_ratio": 0.78,
        "new_clp_band": [2_500_000, 3_800_000],
        "used_clp_band": [1_700_000, 2_700_000],
    },
    "ibanez_prestige": {
        "label": "Ibanez Prestige (Japón)",
        "used_ratio": 0.70,
        "max_ratio": 0.78,
        "new_clp_band": [1_700_000, 2_900_000],
        "used_clp_band": [1_000_000, 2_000_000],
    },
    "ibanez_premium_axion": {
        "label": "Ibanez Premium / Axion / Iron Label",
        "used_ratio": 0.68,
        "max_ratio": 0.76,
        "new_clp_band": [1_000_000, 1_750_000],
        "used_clp_band": [650_000, 1_250_000],
    },
    "ibanez_standard": {
        "label": "Ibanez Standard (RG / S / RGA)",
        "used_ratio": 0.66,
        "max_ratio": 0.75,
        "new_clp_band": [420_000, 950_000],
        "used_clp_band": [260_000, 680_000],
    },
    "ibanez_gio": {
        "label": "Ibanez GIO (Entrada)",
        "used_ratio": 0.62,
        "max_ratio": 0.72,
        "new_clp_band": [220_000, 420_000],
        "used_clp_band": [130_000, 290_000],
    },
    "esp_custom_jp": {
        "label": "ESP Original / Custom Shop / USA",
        "used_ratio": 0.74,
        "max_ratio": 0.82,
        "new_clp_band": [3_800_000, 6_500_000],
        "used_clp_band": [2_400_000, 4_600_000],
    },
    "esp_eii": {
        "label": "ESP E-II (Japón)",
        "used_ratio": 0.70,
        "max_ratio": 0.78,
        "new_clp_band": [2_300_000, 3_400_000],
        "used_clp_band": [1_550_000, 2_450_000],
    },
    "esp_ltd_1000": {
        "label": "ESP LTD 1000 / Deluxe / Signature",
        "used_ratio": 0.68,
        "max_ratio": 0.76,
        "new_clp_band": [1_100_000, 1_850_000],
        "used_clp_band": [700_000, 1_300_000],
    },
    "esp_ltd_mid": {
        "label": "ESP LTD 200–600",
        "used_ratio": 0.65,
        "max_ratio": 0.74,
        "new_clp_band": [450_000, 1_050_000],
        "used_clp_band": [280_000, 720_000],
    },
    "esp_ltd_entry": {
        "label": "ESP LTD Entrada (10–100)",
        "used_ratio": 0.62,
        "max_ratio": 0.72,
        "new_clp_band": [220_000, 420_000],
        "used_clp_band": [130_000, 280_000],
    },
    "jackson_usa": {
        "label": "Jackson USA Select / Custom",
        "used_ratio": 0.74,
        "max_ratio": 0.82,
        "new_clp_band": [3_400_000, 5_500_000],
        "used_clp_band": [2_000_000, 3_800_000],
    },
    "jackson_pro_jp": {
        "label": "Jackson Pro / Japón (MJ / Stars)",
        "used_ratio": 0.69,
        "max_ratio": 0.77,
        "new_clp_band": [1_050_000, 2_400_000],
        "used_clp_band": [650_000, 1_650_000],
    },
    "jackson_entry": {
        "label": "Jackson JS / X Series",
        "used_ratio": 0.64,
        "max_ratio": 0.73,
        "new_clp_band": [250_000, 850_000],
        "used_clp_band": [160_000, 580_000],
    },
    "fender_usa": {
        "label": "Fender USA (AmPro / Ultra / Vintage)",
        "used_ratio": 0.72,
        "max_ratio": 0.80,
        "new_clp_band": [1_850_000, 3_000_000],
        "used_clp_band": [1_250_000, 2_200_000],
    },
    "fender_mim_jp": {
        "label": "Fender México / Japón (Player / Vintera)",
        "used_ratio": 0.69,
        "max_ratio": 0.77,
        "new_clp_band": [850_000, 1_550_000],
        "used_clp_band": [550_000, 1_100_000],
    },
    "squier": {
        "label": "Squier",
        "used_ratio": 0.64,
        "max_ratio": 0.73,
        "new_clp_band": [210_000, 580_000],
        "used_clp_band": [130_000, 400_000],
    },
    "gibson_custom_std": {
        "label": "Gibson Standard / Custom / Traditional",
        "used_ratio": 0.74,
        "max_ratio": 0.82,
        "new_clp_band": [2_600_000, 5_500_000],
        "used_clp_band": [1_850_000, 4_200_000],
    },
    "gibson_studio_tribute": {
        "label": "Gibson Studio / Tribute / SG",
        "used_ratio": 0.71,
        "max_ratio": 0.79,
        "new_clp_band": [1_550_000, 2_400_000],
        "used_clp_band": [1_000_000, 1_750_000],
    },
    "epiphone_pro": {
        "label": "Epiphone Prophecy / Inspired by Gibson",
        "used_ratio": 0.66,
        "max_ratio": 0.75,
        "new_clp_band": [650_000, 1_300_000],
        "used_clp_band": [420_000, 920_000],
    },
    "epiphone_std": {
        "label": "Epiphone Standard / Entrada",
        "used_ratio": 0.63,
        "max_ratio": 0.72,
        "new_clp_band": [240_000, 620_000],
        "used_clp_band": [150_000, 430_000],
    },
    "prs_core": {
        "label": "PRS Core / S2 (USA)",
        "used_ratio": 0.72,
        "max_ratio": 0.80,
        "new_clp_band": [2_100_000, 4_800_000],
        "used_clp_band": [1_400_000, 3_500_000],
    },
    "prs_se": {
        "label": "PRS SE",
        "used_ratio": 0.68,
        "max_ratio": 0.76,
        "new_clp_band": [750_000, 1_350_000],
        "used_clp_band": [500_000, 980_000],
    },
    "schecter_pro": {
        "label": "Schecter Korea / SLS / KM / USA",
        "used_ratio": 0.68,
        "max_ratio": 0.76,
        "new_clp_band": [1_100_000, 2_200_000],
        "used_clp_band": [700_000, 1_550_000],
    },
    "schecter_mid": {
        "label": "Schecter Omen / Demon / C-Series",
        "used_ratio": 0.64,
        "max_ratio": 0.73,
        "new_clp_band": [420_000, 950_000],
        "used_clp_band": [260_000, 650_000],
    },
    "charvel_pro": {
        "label": "Charvel Pro-Mod / Japón / USA",
        "used_ratio": 0.69,
        "max_ratio": 0.77,
        "new_clp_band": [950_000, 2_200_000],
        "used_clp_band": [620_000, 1_550_000],
    },
    "strandberg": {
        "label": "Strandberg Boden",
        "used_ratio": 0.72,
        "max_ratio": 0.80,
        "new_clp_band": [1_600_000, 3_200_000],
        "used_clp_band": [1_150_000, 2_400_000],
    },
    "mayones_boutique": {
        "label": "Boutique Europa / USA (Mayones / Aristides / Suhr / Caparison)",
        "used_ratio": 0.75,
        "max_ratio": 0.83,
        "new_clp_band": [3_000_000, 5_500_000],
        "used_clp_band": [2_100_000, 4_200_000],
    },
    "kiesel_carvin": {
        "label": "Kiesel / Carvin (USA)",
        "used_ratio": 0.71,
        "max_ratio": 0.79,
        "new_clp_band": [2_100_000, 3_800_000],
        "used_clp_band": [1_400_000, 2_700_000],
    },
    "musicman_usa": {
        "label": "Ernie Ball Music Man (USA)",
        "used_ratio": 0.74,
        "max_ratio": 0.82,
        "new_clp_band": [2_800_000, 4_500_000],
        "used_clp_band": [1_900_000, 3_400_000],
    },
    "sterling": {
        "label": "Sterling by Music Man",
        "used_ratio": 0.66,
        "max_ratio": 0.75,
        "new_clp_band": [450_000, 1_150_000],
        "used_clp_band": [280_000, 780_000],
    },
    "solar": {
        "label": "Solar Guitars",
        "used_ratio": 0.67,
        "max_ratio": 0.76,
        "new_clp_band": [750_000, 1_650_000],
        "used_clp_band": [480_000, 1_150_000],
    },
    "fgn_jp": {
        "label": "Japonesas clásicas (FGN / Tokai / Greco / Edwards / Burny)",
        "used_ratio": 0.71,
        "max_ratio": 0.80,
        "new_clp_band": [1_100_000, 2_200_000],
        "used_clp_band": [700_000, 1_600_000],
    },
    "mid_generic": {
        "label": "Gama media general (Cort / Yamaha / Sire / Harley Benton)",
        "used_ratio": 0.65,
        "max_ratio": 0.74,
        "new_clp_band": [300_000, 950_000],
        "used_clp_band": [180_000, 650_000],
    },
}

_VINTAGE_YEAR_RE = re.compile(r"\b(19[5-9]\d)\b")


def is_vintage_model(ficha: dict | None, text: str = "") -> bool:
    """Detecta modelos vintage/coleccionables (anteriores a ~1998) donde el tope de precio nueva no aplica igual."""
    f = ficha or {}
    anios = str(f.get("anios") or "")
    years = [int(y) for y in re.findall(r"\b(19\d{2}|20\d{2})\b", f"{anios} {text}")]
    if years and max(years) <= 1998:
        return True
    if re.search(r"\b(?:vintage|pre-?cbs|lawsuit|custom\s+shop\s+masterbuilt|masterbuilt|collector)\b", f"{f.get('nombre') or ''} {text}", re.I):
        return True
    return False


def classify_segment(
    brand: str | None = "",
    model: str | None = "",
    *,
    title: str = "",
    origin: str = "",
    ficha: dict | None = None,
) -> str:
    """Clasifica cualquier guitarra en su segmento de mercado (Marca × Gama) para cruzar con el Estudio Global."""
    f = ficha or {}
    b = scoring.canonical_brand(brand, title) or str(brand or "").strip()
    b_low = b.lower()
    txt = f"{b} {model or ''} {f.get('nombre') or ''} {title or ''} {origin or ''} {f.get('origen') or ''}".lower()

    if b_low == "ibanez":
        if re.search(r"\bj\.?\s*custom\b|\brg8[0-9]{3}|\brg8420|\brg8570|\brg8527", txt):
            return "ibanez_jcustom"
        if re.search(r"\b(?:pia\d*|jem\s*7|jem7|jem\s*jr|universe|uv\d{2,3}|js24\d*|js1000|js2410|thbb|tod10n?|lbm|k7|apex)\b", txt) and "jem jr" not in txt and "jemjr" not in txt:
            if re.search(r"\b(?:pia|jem7|jem\s*7|uv7|uv77|universe|js1000|js24|k7)\b", txt) or "jap" in txt:
                return "ibanez_signature_jp"
        if re.search(r"\bprestige\b|\bgenesis\b|\brg550\b|\brg570\b|\brg15\d{2}\b|\brg25\d{2}\b|\brg35\d{2}\b|\brg51\d{2}\b|\brg53\d{2}\b|\brgd\w*21\d{2}|\baz24\d{2}\b|\baz22\d{2}\b|\brg652|\brg752", txt) or "jap" in txt:
            return "ibanez_prestige"
        if re.search(r"\b(?:gio\b|(?:grg|grx|gsa|gax)\d*)", txt):
            return "ibanez_gio"
        if re.search(r"\b(?:premium|axion|iron\s*label|rgib|rgaix|rgix|rgit|rgdix|s671|q5\d|qx5\d|ichika|tod10)\b", txt):
            return "ibanez_premium_axion"
        return "ibanez_standard"

    if b_low == "esp":
        if re.search(r"\be-?ii\b|\be2\b", txt):
            return "esp_eii"
        return "esp_custom_jp"

    if b_low == "esp ltd":
        if re.search(r"\b(?:1000|1001|1007|1008|deluxe|ec-?1000|mh-?1000|h-?1001|m-?1000|te-?1000|sn-?1000|arrow-?1000|vulture|iron\s*cross|snakebyte|kh-?602|jm-?ii|jm-?2|sh-?7|sc-?607|sc-?608)\b", txt):
            return "esp_ltd_1000"
        if re.search(r"\b(?:ec-?10|ec-?50|ec-?100|m-?10|m-?50|m-?100|mh-?10|mh-?50|mh-?100|viper-?10|viper-?50|viper-?100|f-?10|f-?50)\b", txt):
            return "esp_ltd_entry"
        return "esp_ltd_mid"

    if b_low == "jackson":
        if re.search(r"\busa\b|\bselect\b|\bcustom\s*shop\b|\bsl1\b|\bsl2h\b|\brr1\b|\brr2\b|\bke2\b|\bkv2\b", txt):
            return "jackson_usa"
        if re.search(r"\b(?:pro\s*series|pro\s*plus|mj\s*series|stars|jap[oó]n|japan|dk2m|sl2|sl3|rr3|rr5|rr24|ke3|dinky\s*pro)\b", txt):
            return "jackson_pro_jp"
        return "jackson_entry"

    if b_low == "fender":
        if re.search(r"\b(?:usa|american|ultra|professional|am\s*pro|elite|deluxe\s*usa|vintage\s*ii|custom\s*shop|avri)\b", txt):
            return "fender_usa"
        return "fender_mim_jp"

    if b_low == "squier":
        return "squier"

    if b_low == "gibson":
        if re.search(r"\b(?:studio|tribute|faded|special|junior|sg\s*faded|sg\s*tribute|melody\s*maker)\b", txt):
            return "gibson_studio_tribute"
        return "gibson_custom_std"

    if b_low == "epiphone":
        if re.search(r"\b(?:prophecy|inspired\s*by\s*gibson|custom|1959|lazarus|kirk\s*hammett|adam\s*jones|matt\s*heafy|bjorn|extura|ghosthorse)\b", txt):
            return "epiphone_pro"
        return "epiphone_std"

    if b_low == "prs":
        if re.search(r"\bse\b", txt):
            return "prs_se"
        return "prs_core"

    if b_low == "schecter":
        if re.search(r"\b(?:usa|korea|corea|sls|elite|km-?[67]|hellraiser|blackjack|banshee|mach|reaper|apocalypse|sun\s*valley|nick\s*johnston|c-?1\s*platinum|c-?7\s*pro)\b", txt):
            return "schecter_pro"
        return "schecter_mid"

    if b_low == "charvel":
        return "charvel_pro"

    if b_low == "strandberg":
        return "strandberg"

    if b_low in ("mayones", "aristides", "suhr", "caparison", "abasi", "ormsby", "framus"):
        return "mayones_boutique"

    if b_low == "carvin / kiesel":
        return "kiesel_carvin"

    if b_low == "music man":
        return "musicman_usa"

    if b_low == "sterling by music man":
        return "sterling"

    if b_low == "solar":
        return "solar"

    if b_low in ("fgn / fujigen", "tokai", "greco", "edwards", "burny", "orville"):
        return "fgn_jp"

    return "mid_generic"


def _percentile(sorted_vals: list[int], pct: float) -> int:
    if not sorted_vals:
        return 0
    idx = (len(sorted_vals) - 1) * pct
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    val = sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac
    return int(round(val, -4))


def compute_local_segments(rows: list[dict] | None = None) -> dict[str, dict[str, Any]]:
    """Calcula P25 / mediana / P75 reales en Chile para cada segmento desde los avisos locales vigentes (0 cuota IA)."""
    if rows is None:
        rows = db.list_listings(scope="local", limit=5000)
    buckets: dict[str, list[int]] = {}
    for r in rows:
        price = r.get("price") or 0
        if price < scoring.FAKE_PRICE:
            continue
        ai = r.get("ai") or {}
        if ai.get("verdict") in ("no_es_guitarra", "sospechosa", "sin_datos"):
            continue
        seg = classify_segment(
            r.get("brand") or ai.get("brand"),
            ai.get("model"),
            title=r.get("title") or "",
            origin=ai.get("origin") or "",
        )
        # Lo publicado suele cerrarse ~5% más abajo
        buckets.setdefault(seg, []).append(int(round(price * 0.95)))

    out: dict[str, dict[str, Any]] = {}
    for seg, prices in buckets.items():
        prices.sort()
        out[seg] = {
            "local_n": len(prices),
            "local_p25": _percentile(prices, 0.25),
            "local_median": int(round(median(prices), -4)),
            "local_p75": _percentile(prices, 0.75),
        }
    return out


def is_fresh(study: dict | None) -> bool:
    at = (study or {}).get("ai_at")
    if not at:
        return False
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(at) < STUDY_MAX_AGE
    except ValueError:
        return False


def get_study(rows: list[dict] | None = None) -> dict[str, Any]:
    """Devuelve el estudio de mercado activo combinando la base + estudio IA guardado + telemetría local viva."""
    saved = db.get_fichas([STUDY_KEY]).get(STUDY_KEY) or {}
    saved_segs = saved.get("segments") if isinstance(saved.get("segments"), dict) else {}
    local_segs = compute_local_segments(rows)

    merged_segs: dict[str, dict[str, Any]] = {}
    for seg_id, base in DEFAULT_SEGMENTS.items():
        ai_s = saved_segs.get(seg_id) if isinstance(saved_segs.get(seg_id), dict) else {}
        loc_s = local_segs.get(seg_id) or {}
        used_ratio = float(ai_s.get("used_ratio") or base["used_ratio"])
        max_ratio = float(ai_s.get("max_ratio") or base["max_ratio"])
        used_ratio = max(0.50, min(0.85, used_ratio))
        max_ratio = max(used_ratio + 0.05, min(0.90, max_ratio))
        merged_segs[seg_id] = {
            "id": seg_id,
            "label": str(ai_s.get("label") or base["label"]),
            "used_ratio": round(used_ratio, 2),
            "max_ratio": round(max_ratio, 2),
            "new_clp_band": ai_s.get("new_clp_band") or base["new_clp_band"],
            "used_clp_band": ai_s.get("used_clp_band") or base["used_clp_band"],
            "note": str(ai_s.get("note") or ""),
            "local_n": int(loc_s.get("local_n") or 0),
            "local_p25": loc_s.get("local_p25"),
            "local_median": loc_s.get("local_median"),
            "local_p75": loc_s.get("local_p75"),
        }

    return {
        "ai_at": saved.get("ai_at"),
        "at": saved.get("at") or db.now(),
        "fresh": is_fresh(saved),
        "dollar_clp": saved.get("dollar_clp"),
        "summary": str(saved.get("summary") or "Usando referencia base calibrada + estadísticas reales de tus avisos en Chile. Pulsa «Actualizar estudio de mercado» para investigar precios nuevos en tiendas hoy."),
        "sources": saved.get("sources") or [],
        "segments": merged_segs,
    }


def segment_context(ficha: dict | None, model_key: str = "", study: dict | None = None, *, title: str = "") -> dict[str, Any]:
    """Contexto de segmento para una guitarra específica (retención usada %, tope nueva % y banda real de pares)."""
    f = ficha or {}
    brand = model_key.split(" ")[0] if model_key else ""
    model = model_key.partition(" ")[2] if model_key else ""
    seg_id = classify_segment(brand, model, title=title, origin=str(f.get("origen") or ""), ficha=f)
    st = study if isinstance(study, dict) and isinstance(study.get("segments"), dict) else get_study([])
    seg = st["segments"].get(seg_id) or DEFAULT_SEGMENTS["mid_generic"]
    vintage = is_vintage_model(f, title)

    # Banda de pares: prioriza datos reales de Chile si hay >= 4 ejemplares del mismo segmento; si no, la del estudio.
    if (seg.get("local_n") or 0) >= 4 and seg.get("local_p25") and seg.get("local_p75"):
        peer_low = int(seg["local_p25"])
        peer_mid = int(seg["local_median"])
        peer_high = int(seg["local_p75"])
        peer_n = int(seg["local_n"])
    else:
        band = seg.get("used_clp_band") or [200_000, 1_500_000]
        peer_low = int(band[0])
        peer_high = int(band[1])
        peer_mid = int(round((peer_low + peer_high) / 2, -4))
        peer_n = int(seg.get("local_n") or 0)

    return {
        "segment": seg_id,
        "label": seg.get("label") or seg_id,
        "used_ratio": 0.82 if vintage else float(seg.get("used_ratio") or 0.70),
        "max_ratio": 0.92 if vintage else float(seg.get("max_ratio") or 0.78),
        "peer_low": peer_low,
        "peer_mid": peer_mid,
        "peer_high": peer_high,
        "peer_n": peer_n,
        "is_vintage": vintage,
    }


MARKET_STUDY_SYSTEM = """Eres el Agente de Estudio de Mercado Global de guitarras eléctricas para Chile.
Recibes: el año actual, el dólar observado en CLP, y la lista de segmentos activos en el Hub con las medianas usadas actuales en Chile.
Usa search_web (3 a 5 búsquedas) para revisar precios NUEVOS actuales en tiendas chilenas (Audiomúsica, Fancy Music, Overdrive, Casa Amarilla, Mercado Libre tienda oficial) y tiendas internacionales de referencia (Sweetwater, Thomann, Reverb Price Guide) para los segmentos más importantes (Ibanez Prestige, Ibanez Signature PIA/JEM, Ibanez J.Custom, ESP E-II, ESP LTD 1000, Fender USA, Gibson Studio/Standard, Jackson Pro/USA, PRS SE, Strandberg, Solar, etc.).
Tu objetivo es calibrar para cada segmento:
- used_ratio: fracción justa de una guitarra usada en buen estado (8/10) respecto al precio NUEVA en tienda (entre 0.58 y 0.80; típico 0.65 entrada/media, 0.70 Prestige/Pro/Signature, 0.74 Custom/Boutique).
- max_ratio: techo máximo razonable de una usada en estado 8/10 frente a nueva de tienda (entre 0.70 y 0.85; nunca 1.0 para guitarras de producción actual).
- new_clp_band: [min_clp, max_clp] rango típico NUEVA en tienda en Chile (en CLP enteros).
- used_clp_band: [min_clp, max_clp] rango típico USADA en buen estado en Chile (en CLP enteros).
- note: 1 frase muy corta (máx. 90 caracteres) con la referencia real hallada (ej. "PIA3761 nueva ~$2.5M–$3.4M; usadas reales ~$1.8M–$2.4M").
Devuelve SOLO JSON con esta estructura exacta (sin texto fuera del JSON):
{"summary":"2 a 3 frases en español de Chile resumiendo el estado del mercado hoy y los ratios de depreciación.","sources":["https://..."],"segments":{"ibanez_prestige":{"used_ratio":0.70,"max_ratio":0.78,"new_clp_band":[1700000,2800000],"used_clp_band":[1050000,1950000],"note":"..."}}}"""


def run_study(settings: dict, log=lambda _m: None) -> dict[str, Any]:
    """Ejecuta el Agente de Estudio de Mercado Global con Google WebSearch y actualiza `_market_study`."""
    from . import fichas, ranker

    rate = fichas.dollar()
    local_segs = compute_local_segments()
    top_segs = sorted(
        DEFAULT_SEGMENTS.keys(),
        key=lambda k: (-(local_segs.get(k, {}).get("local_n") or 0), k),
    )[:18]
    ask = {
        "anio_actual": date.today().year,
        "dolar_clp": round(rate),
        "segmentos": [
            {
                "id": k,
                "nombre": DEFAULT_SEGMENTS[k]["label"],
                "muestras_chile": local_segs.get(k, {}).get("local_n", 0),
                "mediana_usada_chile_clp": local_segs.get(k, {}).get("local_median"),
                "rango_chile_p25_p75": [local_segs[k]["local_p25"], local_segs[k]["local_p75"]] if k in local_segs else None,
            }
            for k in top_segs
        ],
    }
    log("Estudio de mercado: investigando precios nuevos en tiendas y ratios usado/nuevo por gama…")
    res = ranker._call(
        json.dumps(ask, ensure_ascii=False),
        model=settings.get("research_model") or "gemini-helium-medium",
        system=MARKET_STUDY_SYSTEM,
        tools="WebSearch",
        timeout=300,
        task="research",
    )
    objs = ranker._extract_json_objects(str(res.get("result") or ""))
    got = next((o for o in objs if isinstance(o.get("segments"), dict)), None)
    if not got:
        raise ranker.ClaudeError("El agente de estudio de mercado no devolvió un JSON válido.")

    clean_segs: dict[str, dict[str, Any]] = {}
    for seg_id, raw in (got.get("segments") or {}).items():
        if seg_id not in DEFAULT_SEGMENTS or not isinstance(raw, dict):
            continue
        base = DEFAULT_SEGMENTS[seg_id]
        try:
            ur = float(raw.get("used_ratio", base["used_ratio"]))
        except (TypeError, ValueError):
            ur = base["used_ratio"]
        try:
            mr = float(raw.get("max_ratio", base["max_ratio"]))
        except (TypeError, ValueError):
            mr = base["max_ratio"]
        ur = round(max(0.55, min(0.82, ur)), 2)
        mr = round(max(ur + 0.05, min(0.88, mr)), 2)

        def _band(val, fallback):
            if isinstance(val, list) and len(val) == 2 and all(isinstance(x, (int, float)) and 80_000 <= x <= 20_000_000 for x in val):
                lo, hi = int(round(min(val), -4)), int(round(max(val), -4))
                if hi >= lo:
                    return [lo, hi]
            return fallback

        clean_segs[seg_id] = {
            "used_ratio": ur,
            "max_ratio": mr,
            "new_clp_band": _band(raw.get("new_clp_band"), base["new_clp_band"]),
            "used_clp_band": _band(raw.get("used_clp_band"), base["used_clp_band"]),
            "note": str(raw.get("note") or "").strip()[:140],
        }

    sources: list[str] = []
    for raw_u in (got.get("sources") or [])[:8]:
        if isinstance(raw_u, str) and raw_u.startswith("https://"):
            resolved = ranker.resolve_redirect_url(raw_u) or raw_u
            if resolved.startswith("https://") and resolved not in sources:
                sources.append(resolved)

    saved = {
        "ai_at": db.now(),
        "dollar_clp": round(rate),
        "summary": str(got.get("summary") or "").strip()[:600],
        "sources": sources[:6],
        "segments": clean_segs,
    }
    db.save_ficha(STUDY_KEY, saved)
    log(f"Estudio de mercado guardado: {len(clean_segs)} segmentos calibrados con {len(sources)} fuentes.")
    return {**get_study(), "ok": True, "updated_segments": len(clean_segs)}
