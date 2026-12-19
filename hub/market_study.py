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
    name_hint = f"{title or ''} {f.get('nombre') or ''}".strip()
    b = scoring.canonical_brand(brand, name_hint) or str(brand or "").strip()
    b_low = b.lower()
    txt = f"{b} {model or ''} {f.get('nombre') or ''} {title or ''} {origin or ''} {f.get('origen') or ''}".lower()

    # Si `model_key` vino sin espacio (ej. "aristides080s") o la marca venía vacía, detectamos marca desde `txt`.
    if b_low not in (
        "ibanez", "esp", "esp ltd", "jackson", "fender", "squier", "gibson", "epiphone", "prs",
        "schecter", "charvel", "strandberg", "mayones", "aristides", "suhr", "caparison", "abasi",
        "ormsby", "framus", "skervesen", "carvin / kiesel", "music man", "sterling by music man",
        "solar", "fgn / fujigen", "tokai", "greco", "edwards", "burny", "orville",
    ):
        for pat, canon_b in (
            (r"\b(?:aristides|mayones|suhr|caparison|skervesen|abasi|ormsby|framus|vigier|knaggs|tom\s+anderson|blackmachine|valravn|hapas|etherial|padalka|parker\s+fly)\b", "aristides"),
            (r"\bstrandberg\b", "strandberg"),
            (r"\b(?:kiesel|carvin)\b", "carvin / kiesel"),
            (r"\bibanez\b", "ibanez"),
            (r"\bjackson\b", "jackson"),
            (r"\bfender\b", "fender"),
            (r"\bgibson\b", "gibson"),
            (r"\b(?:esp\s+ltd|ltd)\b", "esp ltd"),
            (r"\besp\b", "esp"),
            (r"\bprs\b", "prs"),
            (r"\bschecter\b", "schecter"),
            (r"\bcharvel\b", "charvel"),
            (r"\bsolar\b", "solar"),
        ):
            if re.search(pat, txt):
                b_low = canon_b
                break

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

    if b_low in ("mayones", "aristides", "suhr", "caparison", "skervesen", "abasi", "ormsby", "framus"):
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

    # Respaldo inteligente por gama: una guitarra boutique/custom desconocida de US$2.000+ nunca es gama media Cort/Harley Benton.
    usd_mid = f.get("usd_mid") or (sum(f.get("usd") or []) / len(f.get("usd") or [1]) if f.get("usd") else 0)
    if (isinstance(usd_mid, (int, float)) and usd_mid >= 2000) or (isinstance(f.get("nuevo_clp"), (int, float)) and f["nuevo_clp"] >= 2_500_000):
        return "mayones_boutique"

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


def _listing_age_days(r: dict, now_dt: datetime) -> int | None:
    for key in ("posted_at", "published_at", "first_seen", "updated_at"):
        raw = r.get(key)
        if not raw or not isinstance(raw, str):
            continue
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            days = int((now_dt - dt).total_seconds() // 86400)
            if 0 <= days <= 1500:
                return days
        except ValueError:
            continue
    return None


def _has_price_drop(r: dict) -> bool:
    hist = r.get("price_history")
    if isinstance(hist, list) and len(hist) >= 2:
        prices = [h.get("price") for h in hist if isinstance(h, dict) and isinstance(h.get("price"), (int, float))]
        if len(prices) >= 2 and prices[-1] < prices[-2]:
            return True
    return False


def compute_local_segments(rows: list[dict] | None = None) -> dict[str, dict[str, Any]]:
    """Calcula telemetría comercial real en Chile por segmento (0 cuota IA): P25/mediana/P75, dispersión IQR %, antigüedad y rebajas."""
    if rows is None:
        rows = db.list_listings(scope="local", limit=5000)
    now_dt = datetime.now(timezone.utc)
    buckets: dict[str, list[int]] = {}
    ages: dict[str, list[int]] = {}
    drops: dict[str, int] = {}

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
        age = _listing_age_days(r, now_dt)
        if age is not None:
            ages.setdefault(seg, []).append(age)
        if _has_price_drop(r):
            drops[seg] = drops.get(seg, 0) + 1

    out: dict[str, dict[str, Any]] = {}
    for seg, prices in buckets.items():
        prices.sort()
        p25 = _percentile(prices, 0.25)
        med = int(round(median(prices), -4))
        p75 = _percentile(prices, 0.75)
        iqr_pct = round(((p75 - p25) / med) * 100) if med > 0 and len(prices) >= 3 else 0
        seg_ages = ages.get(seg) or []
        stale_n = sum(1 for d in seg_ages if d >= 45)
        stale_pct = round((stale_n / len(seg_ages)) * 100) if seg_ages else 0
        med_days = int(round(median(seg_ages))) if seg_ages else None
        drop_pct = round((drops.get(seg, 0) / len(prices)) * 100) if prices else 0
        out[seg] = {
            "local_n": len(prices),
            "local_p25": p25,
            "local_median": med,
            "local_p75": p75,
            "iqr_pct": iqr_pct,
            "stale_pct": stale_pct,
            "median_days": med_days,
            "drop_pct": drop_pct,
        }
    return out


def _default_commercial_profile(seg_id: str, base: dict[str, Any], loc: dict[str, Any]) -> tuple[str, float, str]:
    """Deriva liquidez ('alta'|'media'|'baja'), spread típico de negociación (bid-ask) y grado de retención ('A'|'B'|'C')."""
    ur = float(base.get("used_ratio") or 0.68)
    grade = "A" if ur >= 0.71 else "B" if ur >= 0.66 else "C"
    high_ticket = (base.get("used_clp_band") or [0, 0])[0] >= 1_400_000
    n = int(loc.get("local_n") or 0)
    stale = int(loc.get("stale_pct") or 0)
    if high_ticket or (n <= 4 and stale >= 35):
        liq, spread = "baja", 0.12
    elif n >= 15 and stale < 35:
        liq, spread = "alta", 0.07
    else:
        liq, spread = "media", 0.09
    if stale >= 50:
        spread = min(0.16, round(spread + 0.03, 2))
    return liq, spread, grade


def _fmt_clp_short(val: int | float | None) -> str:
    if not val:
        return "—"
    v = int(round(val))
    if v >= 1_000_000:
        m = v / 1_000_000
        return f"${m:.2f}M".replace(".00", "")
    return f"${round(v / 1000)}k"


def _build_quantitative_diagnosis(merged_segs: dict[str, dict[str, Any]], saved: dict[str, Any]) -> dict[str, Any]:
    """Construye el diagnóstico técnico comercial (combinando telemetría cuantitativa real en Chile + análisis IA si existe)."""
    active = [s for s in merged_segs.values() if (s.get("local_n") or 0) > 0]
    total_n = sum(int(s.get("local_n") or 0) for s in active)
    weighted_stale = round(sum((s.get("stale_pct") or 0) * s["local_n"] for s in active) / total_n) if total_n else 0
    weighted_drop = round(sum((s.get("drop_pct") or 0) * s["local_n"] for s in active) / total_n) if total_n else 0
    iqr_vals = [s["iqr_pct"] for s in active if s.get("local_n", 0) >= 4 and s.get("iqr_pct")]
    avg_iqr = round(median(iqr_vals)) if iqr_vals else 0

    overpriced: list[tuple[float, dict[str, Any]]] = []
    liquid_leaders: list[dict[str, Any]] = []
    stale_leaders: list[dict[str, Any]] = []
    for s in active:
        band = s.get("used_clp_band") or [0, 0]
        mid_ref = (band[0] + band[1]) / 2 if band[1] else 0
        if s["local_n"] >= 4 and s.get("local_median") and mid_ref > 0:
            prem = (s["local_median"] / mid_ref) - 1.0
            if prem >= 0.12:
                overpriced.append((prem, s))
        if s["local_n"] >= 8:
            liquid_leaders.append(s)
        if s["local_n"] >= 4 and (s.get("stale_pct") or 0) >= 30:
            stale_leaders.append(s)
    overpriced.sort(key=lambda x: -x[0])
    liquid_leaders.sort(key=lambda s: (s.get("iqr_pct") or 99, -s["local_n"]))
    stale_leaders.sort(key=lambda s: -(s.get("stale_pct") or 0))

    # Régimen cuantitativo del mercado
    if weighted_stale >= 30 or weighted_drop >= 10:
        quant_regime = "comprador"
        quant_reason = f"Inventario lento ({weighted_stale}% sobre 45 días, {weighted_drop}% con rebajas): el comprador tiene palanca clara para contraofertar 8%–14% bajo el publicado."
    elif len(overpriced) >= 4 and weighted_stale < 15:
        quant_regime = "vendedor"
        quant_reason = "Oferta ajustada y precios pedidos por sobre referencia histórica: conviene exigir respaldo de precio nueva en tienda antes de pagar prima."
    else:
        quant_regime = "equilibrado"
        quant_reason = f"Liquidez estable ({total_n} avisos activos en {len(active)} segmentos, dispersión IQR media {avg_iqr}%): los cierres reales se concentran 6%–10% bajo el precio pedido."

    quant_findings: list[str] = []
    if overpriced:
        top_o = ", ".join(f"{s['label']} (+{round(p * 100)}% sobre banda)" for p, s in overpriced[:3])
        quant_findings.append(f"Prima de precio pedido (asking inflation) detectada en: {top_o}. Aplica techo de tienda nueva antes de negociar.")
    if stale_leaders:
        top_st = ", ".join(f"{s['label']} ({s['stale_pct']}% >45 días)" for s in stale_leaders[:3])
        quant_findings.append(f"Mayor inventario pegado (alta palanca de contraoferta): {top_st}.")
    if liquid_leaders:
        top_lq = ", ".join(f"{s['label']} (mediana {_fmt_clp_short(s['local_median'])}, n={s['local_n']})" for s in liquid_leaders[:3])
        quant_findings.append(f"Segmentos con mejor profundidad y referencia más confiable en Chile: {top_lq}.")
    if avg_iqr >= 35:
        quant_findings.append(f"Alta dispersión de precios (IQR medio {avg_iqr}%): conviven avisos muy inflados con oportunidades reales en el cuartil inferior (P25).")

    quant_playbook = [
        "Regla de costo de reposición: ninguna guitarra de producción actual usada (8/10) justifica pagar >75%–78% de su precio nueva en tienda chilena con garantía.",
        "Descuento bid-ask real: en gamas altas/boutique (liquidez baja), el precio de cierre suele estar 10%–15% por debajo del publicado; en gama media líquida, 6%–9%.",
        "Evita sesgo de supervivencia: los avisos caros en Reverb o Facebook pasan meses visibles y distorsionan la percepción; prioriza el cuartil P25–mediana y ventas cerradas.",
    ]

    ai_diag = saved.get("diagnosis") if isinstance(saved.get("diagnosis"), dict) else {}
    regime = ai_diag.get("market_regime") if ai_diag.get("market_regime") in ("comprador", "equilibrado", "vendedor") else quant_regime
    return {
        "source": "ai+telemetry" if ai_diag.get("executive_summary") else "telemetry",
        "market_regime": regime,
        "regime_reason": str(ai_diag.get("regime_reason") or quant_reason),
        "executive_summary": str(ai_diag.get("executive_summary") or saved.get("summary") or f"Mercado chileno analizado sobre {total_n} avisos vigentes en {len(active)} segmentos activos (inventario >45 días: {weighted_stale}%, rebajas recientes: {weighted_drop}%, dispersión IQR media: {avg_iqr}%)."),
        "key_findings": [str(x) for x in (ai_diag.get("key_findings") or quant_findings)[:6] if str(x).strip()],
        "negotiation_playbook": [str(x) for x in (ai_diag.get("negotiation_playbook") or quant_playbook)[:5] if str(x).strip()],
        "kpis": {
            "total_listings": total_n,
            "active_segments": len(active),
            "stale_pct": weighted_stale,
            "drop_pct": weighted_drop,
            "avg_iqr_pct": avg_iqr,
        },
    }


def is_fresh(study: dict | None) -> bool:
    at = (study or {}).get("ai_at")
    if not at:
        return False
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(at) < STUDY_MAX_AGE
    except ValueError:
        return False


def get_study(rows: list[dict] | None = None) -> dict[str, Any]:
    """Devuelve el estudio de mercado activo combinando la base + estudio IA guardado + telemetría local viva + diagnóstico comercial."""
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
        def_liq, def_spread, def_grade = _default_commercial_profile(seg_id, base, loc_s)
        liq = ai_s.get("liquidity") if ai_s.get("liquidity") in ("alta", "media", "baja") else def_liq
        grade = ai_s.get("retention_grade") if ai_s.get("retention_grade") in ("A", "B", "C") else def_grade
        try:
            spread = float(ai_s.get("bid_ask_discount")) if ai_s.get("bid_ask_discount") is not None else def_spread
        except (TypeError, ValueError):
            spread = def_spread
        spread = round(max(0.04, min(0.22, spread)), 2)

        merged_segs[seg_id] = {
            "id": seg_id,
            "label": str(ai_s.get("label") or base["label"]),
            "used_ratio": round(used_ratio, 2),
            "max_ratio": round(max_ratio, 2),
            "liquidity": liq,
            "bid_ask_discount": spread,
            "retention_grade": grade,
            "new_clp_band": ai_s.get("new_clp_band") or base["new_clp_band"],
            "used_clp_band": ai_s.get("used_clp_band") or base["used_clp_band"],
            "note": str(ai_s.get("note") or ""),
            "ai_updated": bool(ai_s),
            "local_n": int(loc_s.get("local_n") or 0),
            "local_p25": loc_s.get("local_p25"),
            "local_median": loc_s.get("local_median"),
            "local_p75": loc_s.get("local_p75"),
            "iqr_pct": int(loc_s.get("iqr_pct") or 0),
            "stale_pct": int(loc_s.get("stale_pct") or 0),
            "median_days": loc_s.get("median_days"),
            "drop_pct": int(loc_s.get("drop_pct") or 0),
        }

    diagnosis = _build_quantitative_diagnosis(merged_segs, saved)
    return {
        "ai_at": saved.get("ai_at"),
        "at": saved.get("at") or db.now(),
        "fresh": is_fresh(saved),
        "dollar_clp": saved.get("dollar_clp"),
        "summary": diagnosis["executive_summary"],
        "diagnosis": diagnosis,
        "sources": saved.get("sources") or [],
        "segments": merged_segs,
    }


def segment_context(ficha: dict | None, model_key: str = "", study: dict | None = None, *, title: str = "") -> dict[str, Any]:
    """Contexto de segmento para una guitarra específica (retención usada %, tope nueva %, banda real y perfil comercial)."""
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
        "liquidity": seg.get("liquidity") or "media",
        "retention_grade": seg.get("retention_grade") or "B",
        "bid_ask_discount": float(seg.get("bid_ask_discount") or 0.09),
        "note": str(seg.get("note") or ""),
        "peer_low": peer_low,
        "peer_mid": peer_mid,
        "peer_high": peer_high,
        "peer_n": peer_n,
        "is_vintage": vintage,
    }


def selling_strategies(
    fair_clp: int | float,
    seg_ctx: dict[str, Any] | None = None,
    *,
    nueva_clp: int | float | None = None,
    current_ask: int | float | None = None,
    on_sale: bool = False,
) -> dict[str, Any]:
    """Asesor comercial para publicar tus propias guitarras según objetivo (efectivo rápido, óptima, paciente máx. profit, permuta)."""
    v = int(round(float(fair_clp or 0)))
    if v <= 0:
        return {}
    r10 = lambda x: max(10_000, int(round(float(x) / 10_000) * 10_000))
    ctx = seg_ctx or {}
    liq = str(ctx.get("liquidity") or "media")
    grade = str(ctx.get("retention_grade") or "B")
    spread = float(ctx.get("bid_ask_discount") or 0.09)
    vintage = bool(ctx.get("is_vintage"))
    n_clp = int(round(float(nueva_clp))) if nueva_clp and float(nueva_clp) >= 80_000 else None

    # 1) Venta rápida (efectivo ya): entra agresiva para cortar la fila
    fast_mult = 0.90 if liq == "alta" else 0.88 if liq == "media" else 0.85
    fast_ask = r10(v * fast_mult)
    fast_close_lo = r10(fast_ask * 0.94)
    fast_close_hi = fast_ask
    fast_time = "3–10 días" if liq == "alta" else "1–2 semanas" if liq == "media" else "2–4 semanas"

    # 2) Venta óptima (precio justo + colchón real de negociación bid-ask)
    opt_ask = r10(v / max(0.80, 1.0 - spread))
    if n_clp and not vintage:
        opt_ask = min(opt_ask, r10(n_clp * 0.86))
    opt_close_lo = r10(v * 0.96)
    opt_close_hi = r10(v * 1.03)
    opt_time = "2–3 semanas" if liq == "alta" else "3–6 semanas" if liq == "media" else "1–2 meses"

    # 3) Venta paciente (máximo retorno): apunta a la parte alta sin quedar ridícula frente a tienda nueva
    pat_mult = 1.18 if liq == "alta" else 1.22 if liq == "media" else 1.25
    raw_pat = r10(v * pat_mult)
    tope_tienda = False
    if n_clp and not vintage:
        cap_store = r10(n_clp * 0.92)
        if raw_pat > cap_store:
            pat_ask = max(opt_ask, cap_store)
            tope_tienda = True
        else:
            pat_ask = raw_pat
    else:
        pat_ask = raw_pat
    pat_close_lo = r10(v * 1.06)
    pat_close_hi = r10(min(pat_ask * 0.96, v * 1.16))
    if pat_close_hi < pat_close_lo:
        pat_close_hi = pat_ask
    pat_time = "1–2 meses" if liq == "alta" else "2–4 meses" if liq == "media" else "3–6+ meses"

    # 4) Valor de referencia en permuta (estándar +11% sobre efectivo en Chile)
    trade_ask = r10(v * 1.11)
    if n_clp and not vintage:
        trade_ask = min(trade_ask, r10(n_clp * 0.90))

    estrategias = [
        {
            "id": "rapida",
            "nombre": "Venta rápida · efectivo ya",
            "icono": "⚡",
            "publicar": fast_ask,
            "cierre_min": fast_close_lo,
            "cierre_max": fast_close_hi,
            "tiempo": fast_time,
            "modo": "venta",
            "tactica": "Entra bajo la mediana para cerrar sin esperas; aclara «solo efectivo/transferencia, precio firme».",
        },
        {
            "id": "equilibrada",
            "nombre": "Venta óptima · precio justo",
            "icono": "⚖️",
            "publicar": opt_ask,
            "cierre_min": opt_close_lo,
            "cierre_max": opt_close_hi,
            "tiempo": opt_time,
            "modo": "venta",
            "tactica": f"Incorpora el margen real de regateo en Chile (~{round(spread * 100)}%) para cerrar en torno al valor justo.",
        },
        {
            "id": "paciente",
            "nombre": "Venta paciente · máx. profit",
            "icono": "💎",
            "publicar": pat_ask,
            "cierre_min": pat_close_lo,
            "cierre_max": pat_close_hi,
            "tiempo": pat_time,
            "modo": "venta",
            "tope_tienda": tope_tienda,
            "tactica": (
                "Acotada bajo el precio de tienda nueva para no perder credibilidad; ideal si no te urge vender."
                if tope_tienda
                else "Sin apuro: apunta al comprador específico que busca este ejemplar y acepta esperar ofertas serias."
            ),
        },
        {
            "id": "permuta",
            "nombre": "Referencia en permuta",
            "icono": "⇄",
            "publicar": trade_ask,
            "cierre_min": v,
            "cierre_max": trade_ask,
            "tiempo": "Según cruce",
            "modo": "permuta",
            "tactica": "Estándar del mercado chileno (+10–12% sobre efectivo) para cruzar diferencias con otras guitarras.",
        },
    ]

    diagnostico = None
    if on_sale and current_ask and float(current_ask) >= 10_000:
        ask_i = int(round(float(current_ask)))
        diff_pct = round(((ask_i - v) / v) * 100)
        if n_clp and not vintage and ask_i >= n_clp * 0.95:
            est_match, msg, tone = "sobre_tienda", "Sobre o pegado al precio nueva en tienda: riesgo alto de quedar sin interesados.", "neg"
        elif ask_i <= fast_ask * 1.02:
            est_match, msg, tone = "rapida", "Calza con «Venta rápida»: muy competitiva, debiera moverse pronto.", "pos"
        elif ask_i <= opt_ask * 1.05:
            est_match, msg, tone = "equilibrada", "Calza con «Venta óptima»: buen equilibrio entre velocidad y margen de negociación.", "pos"
        elif ask_i <= pat_ask * 1.06:
            est_match, msg, tone = "paciente", "Calza con «Venta paciente (máx. profit)»: requiere paciencia hasta encontrar al comprador indicado.", "mid"
        else:
            est_match, msg, tone = "muy_caro", "Por sobre incluso la estrategia paciente: espera meses de espera o contraofertas fuertes.", "neg"
        diagnostico = {"estrategia": est_match, "diff": diff_pct, "nota": msg, "tono": tone}

    return {
        "estrategias": estrategias,
        "diagnostico_aviso": diagnostico,
        "perfil_comercial": {
            "segmento": ctx.get("label") or "Mercado general",
            "liquidez": liq,
            "retencion": grade,
            "spread_pct": round(spread * 100),
            "banda_chile": [ctx["peer_low"], ctx["peer_high"]] if ctx.get("peer_low") and ctx.get("peer_high") else None,
            "nueva_clp": n_clp,
            "nota": str(ctx.get("note") or ""),
        },
    }


def buying_strategy(
    listing: dict,
    ficha: dict | None = None,
    study: dict | None = None,
) -> dict[str, Any] | None:
    """Estrategia del Economista para COMPRAR un aviso ajeno (apertura, tope máximo, reventa rápida y palanca real)."""
    ai = listing.get("ai") if isinstance(listing.get("ai"), dict) else {}
    if ai.get("verdict") == "no_es_guitarra":
        return None
    ask = int(listing.get("price") or 0)
    if ask < scoring.FAKE_PRICE:
        return None

    pb = ai.get("price_basis") if isinstance(ai.get("price_basis"), dict) else {}
    brand = listing.get("brand") or ai.get("brand") or ""
    model = ai.get("model") or ""
    mk = scoring.model_key(ai) or f"{brand} {model}".strip().lower()
    st = study if isinstance(study, dict) else get_study()
    seg_ctx = segment_context(ficha, mk, st, title=str(listing.get("title") or ""))

    fair = int(ai.get("fair_price_clp") or 0)
    estimado_seg = False
    if not fair and seg_ctx.get("peer_mid"):
        fair = int(seg_ctx["peer_mid"])
        estimado_seg = True
    if not fair:
        return None

    r10 = lambda x: max(10_000, int(round(float(x) / 10_000) * 10_000))
    now_dt = datetime.now(timezone.utc)
    days = _listing_age_days(listing, now_dt)
    dropped = _has_price_drop(listing)
    liq = str(pb.get("liquidez_segmento") or seg_ctx.get("liquidity") or "media")
    grade = str(pb.get("retencion_segmento") or seg_ctx.get("retention_grade") or "B")
    spread = float(pb.get("spread_negociacion") or seg_ctx.get("bid_ask_discount") or 0.09)
    vintage = bool(seg_ctx.get("is_vintage"))

    n_clp = pb.get("nueva_clp")
    if not n_clp and isinstance(ficha, dict) and ficha.get("nuevo_clp"):
        n_clp = int(round(float(ficha["nuevo_clp"]), -4))

    # Palanca real de negociación del comprador
    extra_disc = 0.0
    reasons: list[str] = []
    if days is not None and days >= 90:
        extra_disc += 0.06
        reasons.append(f"{days} días publicada sin venderse")
    elif days is not None and days >= 45:
        extra_disc += 0.03
        reasons.append(f"{days} días publicada")
    if dropped:
        extra_disc += 0.02
        reasons.append("vendedor ya bajó el precio")
    if liq == "baja":
        extra_disc += 0.02
        if not reasons:
            reasons.append("mercado poco líquido")

    if extra_disc >= 0.06:
        palanca = "alta"
    elif extra_disc >= 0.02:
        palanca = "media"
    else:
        palanca = "baja"

    # Tope máximo disciplinado: no pagar sobre valor justo ni sobre techo de tienda nueva (salvo vintage)
    store_cap = r10(n_clp * float(seg_ctx.get("max_ratio") or 0.78)) if (n_clp and not vintage) else None
    tope_ref = min(fair, store_cap) if store_cap else fair
    tope_max = r10(min(ask, tope_ref))

    # Oferta de apertura realista según palanca y spread del segmento
    open_disc = min(0.24, spread + extra_disc)
    base_for_open = min(ask, tope_ref)
    abrir_en = r10(max(base_for_open * (1.0 - open_disc), ask * 0.72, tope_ref * 0.74))
    if abrir_en > tope_max:
        abrir_en = r10(tope_max * 0.94)

    # Reventa rápida si mañana necesitas liquidarla en efectivo (en segmentos ilíquidos en Chile se castiga más)
    fast_mult = 0.89 if liq == "alta" else 0.85 if liq == "media" else 0.80
    reventa_rapida = r10(tope_ref * fast_mult)
    peer_n = int(pb.get("muestras_segmento") or seg_ctx.get("peer_n") or 0)
    peer_hi = (pb.get("banda_segmento") or [None, seg_ctx.get("peer_high")])[1]
    if liq == "baja" and peer_n >= 6 and peer_hi and not vintage and not pb.get("avisos"):
        reventa_rapida = min(reventa_rapida, r10(float(peer_hi) * 1.02))

    ratio = ask / tope_ref if tope_ref else 1.0
    if n_clp and not vintage and ask >= n_clp * 0.92:
        veredicto = f"Precio pegado a tienda nueva (${n_clp:,}). No pagues sobre ${tope_max:,}; abre firme en ${abrir_en:,}.".replace(",", ".")
    elif ratio <= 0.85:
        veredicto = f"Bajo valor de mercado (−{round((1 - ratio) * 100)}%). Conviene verificar estado y cerrar cerca de ${abrir_en:,}–${tope_max:,} antes que vuele.".replace(",", ".")
    elif ratio <= 1.03:
        veredicto = f"En zona justa. Abre en ${abrir_en:,} aprovechando el margen habitual (~{round(open_disc * 100)}%) y fija tope en ${tope_max:,}.".replace(",", ".")
    else:
        veredicto = f"Sobre valor justo (+{round((ratio - 1) * 100)}%). Contraoferta firme en ${abrir_en:,}; si no baja hacia ${tope_max:,}, mejor pasar.".replace(",", ".")

    return {
        "abrir_en": abrir_en,
        "tope_max": tope_max,
        "reventa_rapida": reventa_rapida,
        "ahorro_objetivo": max(0, ask - abrir_en),
        "palanca": palanca,
        "palanca_razon": " · ".join(reasons) if reasons else f"spread habitual del segmento (~{round(spread * 100)}%)",
        "veredicto": veredicto,
        "dias_publicada": days,
        "segmento": pb.get("segmento") or seg_ctx.get("label") or "Mercado general",
        "liquidez": liq,
        "retencion": grade,
        "spread_pct": round(spread * 100),
        "banda_chile": pb.get("banda_segmento") or ([seg_ctx["peer_low"], seg_ctx["peer_high"]] if seg_ctx.get("peer_low") else None),
        "nueva_clp": n_clp,
        "nueva_url": pb.get("nueva_url") or ((ficha or {}).get("nuevo_url") if isinstance(ficha, dict) else None),
        "tope_nueva": bool(pb.get("tope_nueva")),
        "certeza": pb.get("certeza") or ("baja" if estimado_seg else "media"),
        "estimado_segmento": estimado_seg,
    }


MARKET_STUDY_SYSTEM = """Eres el Economista Jefe y Tasador Senior de Mercado Secundario de Instrumentos Musicales para Chile (nivel consultora / mesa de valoración profesional).
Recibes JSON con: año actual, dólar observado CLP, y la telemetría real en vivo del inventario usado en Chile por segmento (cantidad de avisos, mediana, P25–P75, dispersión IQR %, % de avisos pegados >45 días, y % de avisos con rebajas de precio).

MARCO TÉCNICO DE COMERCIO QUE DEBES APLICAR:
1. Arbitraje de Costo de Reposición (Replacement Cost Arbitrage): contrasta el precio NUEVA en tienda chilena (Audiomúsica, Fancy Music, Overdrive, Casa Amarilla, ML tienda oficial) y el costo landed importado (retail USD Sweetwater/Thomann + flete + arancel 6% o TLC USA 0% + IVA 19%) contra lo que se pide usado en Chile. Ninguna guitarra de producción actual usada (8/10, sin garantía de tienda) puede valer razonablemente ≥ 100% del precio nueva.
2. Curvas de Depreciación por Elasticidad y Gama:
   - Entrada / masiva (GIO, JS, Squier Bullet/Affinity): alta depreciación (58%–64% usado, techo ~72%).
   - Gama media continua (LTD 1000, PRS SE, Fender MIM, Ibanez Premium/Axion): depreciación estándar (65%–69% usado, techo ~75%).
   - Gama alta de producción Japón/USA (Ibanez Prestige, ESP E-II, Fender USA, Gibson Standard, Jackson Pro MIJ): curva plana de retención (69%–72% usado, techo ~78%).
   - Boutique / Custom Shop / Signature MIJ (Ibanez J.Custom, PIA/JEM, ESP Original, Strandberg, Mayones, Aristides): mayor retención teórica (72%–76%), PERO mercado ilíquido en Chile con spread bid-ask amplio (10%–15% de descuento real al cerrar).
3. Sesgo de Supervivencia y Microestructura (Asking vs Closing): los avisos sobrevalorados permanecen meses publicados e inflan el promedio visible; las señales de antigüedad (>45 días) y rebajas revelan el poder real de negociación del comprador.

INVESTIGACIÓN WEB (usa search_web en 4 a 6 búsquedas concretas):
- Verifica precios NUEVOS actuales en tiendas chilenas y globales para los segmentos con mayor peso en el inventario (Ibanez Prestige, PIA/JEM, J.Custom, ESP E-II, LTD 1000, Fender USA, Gibson Studio/Standard, Jackson, PRS SE, Strandberg, etc.).

Devuelve SOLO un objeto JSON válido (sin markdown ni texto fuera del JSON) con esta estructura exacta:
{
  "summary": "2 a 3 frases ejecutivas en español de Chile con la tesis macro actual.",
  "diagnosis": {
    "market_regime": "comprador|equilibrado|vendedor",
    "regime_reason": "1 a 2 frases explicando el balance de oferta/demanda, tipo de cambio y liquidez en Chile.",
    "executive_summary": "3 a 4 frases técnicas y claras resumiendo ciclo del mercado chileno, relación tienda nueva vs usado, y dónde está el mejor valor hoy.",
    "key_findings": [
      "Hallazgo 1 concreto con cifras reales halladas en tiendas vs mercado usado...",
      "Hallazgo 2 sobre arbitraje retail/importación o gamas sobrevaloradas...",
      "Hallazgo 3 sobre liquidez, inventario estancado o retención de valor...",
      "Hallazgo 4 práctico para priorizar compras o permutas..."
    ],
    "negotiation_playbook": [
      "Regla táctica 1 con porcentajes concretos de contraoferta según liquidez...",
      "Regla táctica 2 sobre cómo usar el precio nueva en tienda como ancla...",
      "Regla táctica 3 sobre cómo filtrar avisos inflados / sesgo de supervivencia..."
    ]
  },
  "sources": ["https://..."],
  "segments": {
    "ibanez_prestige": {
      "used_ratio": 0.70,
      "max_ratio": 0.78,
      "liquidity": "media",
      "bid_ask_discount": 0.09,
      "retention_grade": "A",
      "new_clp_band": [1700000, 2800000],
      "used_clp_band": [1050000, 1950000],
      "note": "Máx. 110 caracteres: referencia nueva real y diagnóstico comercial del segmento."
    }
  }
}"""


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
                "dispersion_iqr_pct": local_segs.get(k, {}).get("iqr_pct"),
                "avisos_pegados_45d_pct": local_segs.get(k, {}).get("stale_pct"),
                "avisos_con_rebaja_pct": local_segs.get(k, {}).get("drop_pct"),
            }
            for k in top_segs
        ],
    }
    log("Estudio de mercado: investigando precios nuevos en tiendas, arbitraje de reposición y curvas de depreciación…")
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
        liq = raw.get("liquidity") if raw.get("liquidity") in ("alta", "media", "baja") else None
        grade = raw.get("retention_grade") if raw.get("retention_grade") in ("A", "B", "C") else None
        try:
            spread = round(max(0.04, min(0.22, float(raw["bid_ask_discount"]))), 2) if raw.get("bid_ask_discount") is not None else None
        except (TypeError, ValueError):
            spread = None

        def _band(val, fallback):
            if isinstance(val, list) and len(val) == 2 and all(isinstance(x, (int, float)) and 80_000 <= x <= 20_000_000 for x in val):
                lo, hi = int(round(min(val), -4)), int(round(max(val), -4))
                if hi >= lo:
                    return [lo, hi]
            return fallback

        entry: dict[str, Any] = {
            "used_ratio": ur,
            "max_ratio": mr,
            "new_clp_band": _band(raw.get("new_clp_band"), base["new_clp_band"]),
            "used_clp_band": _band(raw.get("used_clp_band"), base["used_clp_band"]),
            "note": str(raw.get("note") or "").strip()[:160],
        }
        if liq:
            entry["liquidity"] = liq
        if grade:
            entry["retention_grade"] = grade
        if spread is not None:
            entry["bid_ask_discount"] = spread
        clean_segs[seg_id] = entry

    raw_diag = got.get("diagnosis") if isinstance(got.get("diagnosis"), dict) else {}
    clean_diag: dict[str, Any] = {}
    if raw_diag.get("market_regime") in ("comprador", "equilibrado", "vendedor"):
        clean_diag["market_regime"] = raw_diag["market_regime"]
    if raw_diag.get("regime_reason"):
        clean_diag["regime_reason"] = str(raw_diag["regime_reason"]).strip()[:360]
    if raw_diag.get("executive_summary"):
        clean_diag["executive_summary"] = str(raw_diag["executive_summary"]).strip()[:900]
    if isinstance(raw_diag.get("key_findings"), list):
        clean_diag["key_findings"] = [str(x).strip()[:260] for x in raw_diag["key_findings"][:6] if str(x).strip()]
    if isinstance(raw_diag.get("negotiation_playbook"), list):
        clean_diag["negotiation_playbook"] = [str(x).strip()[:260] for x in raw_diag["negotiation_playbook"][:5] if str(x).strip()]

    sources: list[str] = []
    for raw_u in (got.get("sources") or [])[:8]:
        if isinstance(raw_u, str) and raw_u.startswith("https://"):
            resolved = ranker.resolve_redirect_url(raw_u) or raw_u
            if resolved.startswith("https://") and resolved not in sources:
                sources.append(resolved)

    saved = {
        "ai_at": db.now(),
        "dollar_clp": round(rate),
        "summary": str(got.get("summary") or clean_diag.get("executive_summary") or "").strip()[:600],
        "diagnosis": clean_diag,
        "sources": sources[:6],
        "segments": clean_segs,
    }
    db.save_ficha(STUDY_KEY, saved)
    log(f"Estudio de mercado guardado: {len(clean_segs)} segmentos calibrados con {len(sources)} fuentes.")
    return {**get_study(), "ok": True, "updated_segments": len(clean_segs)}
