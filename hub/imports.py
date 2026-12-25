"""Importación internacional de guitarras usadas (todo el mundo → Chile), cálculo aduanero chileno y comparación contra Chile."""
from __future__ import annotations

import hashlib
import ipaddress
import math
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from . import db, deal, fichas, photos, scoring

SOURCES = {
    "reverb": {"hosts": {"reverb.com", "www.reverb.com"}, "search": "/marketplace", "label": "Reverb", "country": None},
    "sweetwater": {"hosts": {"sweetwater.com", "www.sweetwater.com"}, "search": "/used/gear/electric-guitars", "label": "Sweetwater", "country": "US"},
    "guitarcenter": {"hosts": {"guitarcenter.com", "www.guitarcenter.com"}, "search": "/Used/Electric-Guitars.gc", "label": "Guitar Center", "country": "US"},
    "thomann": {
        "hosts": {"thomann.de", "www.thomann.de", "thomannmusic.com", "www.thomannmusic.com", "thomann.es", "www.thomann.es", "thomann.co.uk", "www.thomann.co.uk", "thomann.fr", "www.thomann.fr"},
        "search": "/electric_guitars.html",
        "label": "Thomann",
        "country": "DE",
    },
    "ebay": {
        "hosts": {"ebay.com", "www.ebay.com", "ebay.co.uk", "www.ebay.co.uk", "ebay.de", "www.ebay.de", "ebay.jp", "www.ebay.jp", "ebay.ca", "www.ebay.ca", "ebay.com.au", "www.ebay.com.au"},
        "search": "/sch/i.html",
        "label": "eBay",
        "country": None,
    },
    "digimart": {"hosts": {"digimart.net", "www.digimart.net"}, "search": "/search", "label": "Digimart", "country": "JP"},
    "ishibashi": {"hosts": {"ishibashi-music.jp", "www.ishibashi-music.jp", "store.ishibashi.co.jp"}, "search": "/", "label": "Ishibashi", "country": "JP"},
    "andertons": {"hosts": {"andertons.co.uk", "www.andertons.co.uk"}, "search": "/guitar-dept/electric-guitars", "label": "Andertons", "country": "GB"},
    "musicstore": {"hosts": {"musicstore.com", "www.musicstore.com", "musicstore.de", "www.musicstore.de"}, "search": "/en_OT/USD/Guitars/Electric-guitars", "label": "Music Store", "country": "DE"},
    "international": {"hosts": set(), "search": "/", "label": "Internacional", "country": None},
}

LOCAL_SOURCES = db.LOCAL_SOURCES

COUNTRY_NAMES = {
    "US": "EE. UU.",
    "JP": "Japón",
    "DE": "Alemania",
    "GB": "Reino Unido",
    "UK": "Reino Unido",
    "NL": "Países Bajos",
    "FR": "Francia",
    "IT": "Italia",
    "ES": "España",
    "PL": "Polonia",
    "SE": "Suecia",
    "FI": "Finlandia",
    "AT": "Austria",
    "BE": "Bélgica",
    "CH": "Suiza",
    "DK": "Dinamarca",
    "NO": "Noruega",
    "IE": "Irlanda",
    "PT": "Portugal",
    "CZ": "República Checa",
    "CA": "Canadá",
    "AU": "Australia",
    "NZ": "Nueva Zelanda",
    "KR": "Corea del Sur",
    "MX": "México",
    "BR": "Brasil",
    "AR": "Argentina",
    "TW": "Taiwán",
    "SG": "Singapur",
    "HK": "Hong Kong",
    "TH": "Tailandia",
    "IN": "India",
    "UA": "Ucrania",
    "ID": "Indonesia",
    "CN": "China",
    "RU": "Rusia",
    "ZA": "Sudáfrica",
    "IL": "Israel",
}

EU_COUNTRIES = {
    "DE", "NL", "FR", "ES", "IT", "PL", "SE", "FI", "AT", "BE", "DK", "IE", "PT",
    "CZ", "HU", "GR", "RO", "BG", "HR", "SK", "SI", "LT", "LV", "EE", "LU", "MT", "CY", "CH", "NO",
}

REVERB_REGIONS = {
    "US": "US_CON",
    "JP": "JP",
    "EU": "EUR_EU",
    "GB": "GB",
    "CA": "CA",
    "AU": "AU",
}

# Tasas de respaldo respecto a USD cuando una tienda publica en otra divisa.
_FALLBACK_TO_USD = {
    "USD": 1.0,
    "EUR": 1.09,
    "GBP": 1.27,
    "JPY": 1.0 / 155.0,
    "CAD": 0.72,
    "AUD": 0.65,
    "CHF": 1.13,
}

_USA_ORIGIN_RE = re.compile(
    r"\b(?:made in usa|miusa|usa[- ]made|american (?:pro|professional|ultra|original|standard|deluxe|vintage|performer|special)|"
    r"fender usa|gibson (?:usa|les paul|sg|explorer|flying v|custom)|prs (?:core|s2|custom 24|ce ?24|mccarty|silver sky usa)|"
    r"charvel usa|jackson usa|esp usa|kiesel|carvin|music man|ernie ball music man|ebmm|suhr|tom anderson|huber|knaggs)\b",
    re.I,
)
_NON_USA_ORIGIN_RE = re.compile(
    r"\b(?:japan|japon|japon[eé]s|mij|cij|fujigen|fgn|prestige|j\.?\s?custom|e-ii|indonesia|premium|mexico|mim|player ii?|"
    r"corea|korea|mik|china|vietnam|poland|polonia|mayones|blackat|aristides|netherlands|holanda|sweden|suecia|germany|alemania|uk|england)\b",
    re.I,
)


def guess_origin(title: str, description: str = "") -> str:
    """'usa' si hay señal clara de fabricación estadounidense (aplica TLC 0% con declaración); 'other' si no."""
    text = f"{title or ''} {(description or '')[:400]}"
    if _NON_USA_ORIGIN_RE.search(text):
        return "other"
    if _USA_ORIGIN_RE.search(text):
        return "usa"
    return "other"


def normalize_country(code: str | None) -> str | None:
    c = str(code or "").strip().upper()
    if c == "UK":
        c = "GB"
    if len(c) == 2 and c.isalpha():
        return c
    return None


def country_label(code: str | None) -> str | None:
    c = normalize_country(code)
    if not c:
        return None
    return COUNTRY_NAMES.get(c, c)


def region_of_country(code: str | None) -> str:
    c = normalize_country(code)
    if not c:
        return "OTHER"
    if c == "US":
        return "US"
    if c == "JP":
        return "JP"
    if c == "GB":
        return "GB"
    if c == "CA":
        return "CA"
    if c in ("AU", "NZ"):
        return "AU"
    if c in EU_COUNTRIES:
        return "EU"
    return "OTHER"


def currency_rates_to_usd(rate_clp: float | None = None, euro_clp: float | None = None) -> dict[str, float]:
    rates = dict(_FALLBACK_TO_USD)
    usd = float(rate_clp or 0)
    eur = float(euro_clp or 0)
    if usd > 0 and eur > 0:
        rates["EUR"] = round(eur / usd, 4)
    return rates


def to_usd(amount: float, currency: str = "USD", *, rate_clp: float | None = None, euro_clp: float | None = None) -> float:
    cur = str(currency or "USD").strip().upper()
    if cur == "USD":
        return float(amount)
    rates = currency_rates_to_usd(rate_clp, euro_clp)
    factor = rates.get(cur)
    if not factor:
        raise ValueError(f"Moneda no soportada: {cur}.")
    return float(amount) * factor


def _default_country_for_url(source: str, url: str) -> str | None:
    host = (urlsplit(str(url or "")).hostname or "").lower()
    if source == "ebay":
        if host.endswith(".co.uk"):
            return "GB"
        if host.endswith(".de"):
            return "DE"
        if host.endswith(".jp"):
            return "JP"
        if host.endswith(".ca"):
            return "CA"
        if host.endswith(".com.au"):
            return "AU"
        return None
    if source == "international":
        if host.endswith(".jp"):
            return "JP"
        if host.endswith(".co.uk"):
            return "GB"
        if host.endswith(".de"):
            return "DE"
        if host.endswith(".fr"):
            return "FR"
        if host.endswith(".nl"):
            return "NL"
        if host.endswith(".es"):
            return "ES"
        if host.endswith(".ca"):
            return "CA"
        if host.endswith(".com.au"):
            return "AU"
        return None
    return (SOURCES.get(source) or {}).get("country")


def _is_public_external_host(host: str | None) -> bool:
    h = (host or "").strip().lower()
    if not h or "." not in h or h in ("localhost",) or h.endswith(".local"):
        return False
    if h == "facebook.com" or h.endswith(".facebook.com") or "mercadolibre." in h:
        return False
    try:
        ip = ipaddress.ip_address(h.strip("[]"))
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved)
    except ValueError:
        return True


def _allowed_url(url: str, source: str, search: bool = False) -> str:
    parsed = urlsplit(str(url or "").strip())
    if source not in SOURCES:
        raise ValueError("Tienda internacional no reconocida.")
    cfg = SOURCES[source]
    if parsed.scheme != "https" or parsed.username or parsed.password or not parsed.hostname:
        raise ValueError("Usa un enlace HTTPS válido.")
    host = parsed.hostname.lower()
    if source == "international":
        if not _is_public_external_host(host):
            raise ValueError("Usa un enlace HTTPS de una tienda internacional válida (no local).")
        path = parsed.path.rstrip("/") or "/"
        if not search and path == "/" and not parsed.query:
            raise ValueError("Pega el enlace directo al aviso o producto.")
        return urlunsplit(("https", parsed.netloc.lower(), path, parsed.query, ""))

    if host not in cfg["hosts"]:
        raise ValueError("El enlace no pertenece a la tienda permitida.")
    path = parsed.path.rstrip("/") or "/"
    low = path.lower()
    if search:
        if source == "reverb":
            ok = low in ("/marketplace", "/c/electric-guitars") or low.startswith("/c/electric-guitars/") or low.startswith("/marketplace/")
        elif source == "sweetwater":
            ok = low == cfg["search"].lower() or low.startswith("/used/gear/electric-guitars")
        elif source == "guitarcenter":
            ok = low == cfg["search"].lower() or low.startswith("/used/")
        else:
            ok = True
        if not ok:
            raise ValueError("Abre la búsqueda de guitarras usadas de esa tienda.")
    elif source == "sweetwater":
        if not low.startswith("/used/") or low == cfg["search"].lower():
            raise ValueError("El enlace no parece un producto usado de Sweetwater.")
    elif source == "guitarcenter" and (not low.startswith("/used/") or not low.endswith(".gc") or low == cfg["search"].lower()):
        raise ValueError("El enlace no parece un producto usado de Guitar Center.")
    elif source == "reverb" and not re.fullmatch(r"/(?:[a-z-]+/)?item/\d+[^/]*", path, re.I):
        raise ValueError("El enlace no parece un producto de Reverb.")
    elif source == "ebay" and not re.match(r"^/itm/\d+", low):
        raise ValueError("El enlace no parece un producto de eBay.")
    elif source == "digimart" and not re.match(r"^/cat\d+/shop\d+/ds\d+", low):
        raise ValueError("El enlace no parece un producto de Digimart.")
    elif source in ("thomann", "ishibashi", "andertons", "musicstore") and path == "/":
        raise ValueError("Pega el enlace directo al producto.")
    return urlunsplit(("https", parsed.netloc.lower(), path, "", ""))


def detect_source(url: str) -> str | None:
    parsed = urlsplit(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    for key, cfg in SOURCES.items():
        if key != "international" and host in cfg["hosts"]:
            return key
    return None


def detect_or_generic_source(url: str) -> str | None:
    found = detect_source(url)
    if found:
        return found
    parsed = urlsplit(str(url or "").strip())
    if parsed.scheme == "https" and _is_public_external_host(parsed.hostname):
        return "international"
    return None


def _num(val, default: float, lo: float, hi: float) -> float:
    if isinstance(val, bool) or val is None or val == "":
        return default
    try:
        n = float(val)
    except (ValueError, TypeError):
        return default
    if not math.isfinite(n):
        return default
    return max(lo, min(n, hi))


def _config(settings: dict | None = None) -> dict:
    settings = settings or db.get_settings()
    return {
        "freight_usd": _num(settings.get("import_freight_usd"), 220.0, 0.0, 5000.0),
        "us_shipping_usd": _num(settings.get("import_us_shipping_usd"), 45.0, 0.0, 1000.0),
        "insurance_pct": _num(settings.get("import_insurance_pct"), 2.0, 0.0, 25.0),
        "courier_fee_usd": _num(settings.get("import_courier_fee_usd"), 25.0, 0.0, 1000.0),
        "customs_broker_clp": int(_num(settings.get("import_customs_broker_clp"), 0.0, 0.0, 5_000_000.0)),
        "tlc_usa": bool(settings.get("import_tlc_usa", True)),
        "other_clp": int(_num(settings.get("import_other_clp"), 0.0, 0.0, 5_000_000.0)),
    }


def estimate(
    price_usd: float,
    rate: float | None = None,
    settings: dict | None = None,
    *,
    origin: str = "other",
    source: str | None = None,
    us_shipping_usd: float | None = None,
    direct_shipping_usd: float | None = None,
) -> dict:
    """Costo puesto en Chile con reglas reales de Aduanas de Chile (TLC EE. UU., <US$500, usado 6%+3%, IVA 19%)."""
    cfg = _config(settings)
    rate = float(rate or fichas.dollar())
    price_usd = max(0.0, float(price_usd))
    if direct_shipping_usd is not None:
        shipping_mode = "direct"
        us_ship = 0.0
        fob_usd = price_usd
        freight_usd = _num(direct_shipping_usd, cfg["freight_usd"], 0.0, 5000.0)
    else:
        shipping_mode = "courier"
        # Sweetwater y Guitar Center suelen incluir envío doméstico gratis a casilla; Reverb suele cobrar.
        if us_shipping_usd is None:
            us_ship = cfg["us_shipping_usd"] if source == "reverb" else 0.0
        else:
            us_ship = _num(us_shipping_usd, 0.0, 0.0, 1000.0)
        fob_usd = price_usd + us_ship
        freight_usd = cfg["freight_usd"]

    insurance_usd = price_usd * cfg["insurance_pct"] / 100.0
    cif_usd = fob_usd + freight_usd + insurance_usd

    is_usa = origin == "usa"
    if is_usa and cfg["tlc_usa"]:
        duty_rate, surcharge_rate = 0.0, 0.0
        tax_mode = "tlc_usa"
        tax_label = "TLC Chile–EE. UU. (0 % arancel con declaración de origen)"
    elif fob_usd < 500.0:
        duty_rate, surcharge_rate = 0.0, 0.0
        tax_mode = "under_500"
        tax_label = "Bajo US$500 FOB (exento de arancel 6 %, solo IVA 19 %)"
    else:
        duty_rate, surcharge_rate = 0.06, 0.03
        tax_mode = "general_used"
        tax_label = "Régimen general usado (6 % ad valorem + 3 % recargo)"

    duty_usd = cif_usd * duty_rate
    used_surcharge_usd = cif_usd * surcharge_rate
    vat_usd = (cif_usd + duty_usd + used_surcharge_usd) * 0.19
    courier_fee_usd = cfg["courier_fee_usd"]
    requires_broker = fob_usd >= 1000.0
    broker_clp = cfg["customs_broker_clp"] if requires_broker else 0
    total_usd = cif_usd + duty_usd + used_surcharge_usd + vat_usd + courier_fee_usd
    landed_clp = round(total_usd * rate + cfg["other_clp"] + broker_clp)
    effective_rate = round(landed_clp / price_usd) if price_usd > 0 else round(rate)
    overhead_pct = round((landed_clp / (price_usd * rate) - 1) * 100, 1) if price_usd > 0 and rate > 0 else 0.0

    return {
        "price_usd": round(price_usd, 2),
        "us_shipping_usd": round(us_ship, 2),
        "shipping_mode": shipping_mode,
        "fob_usd": round(fob_usd, 2),
        "freight_usd": round(freight_usd, 2),
        "insurance_usd": round(insurance_usd, 2),
        "cif_usd": round(cif_usd, 2),
        "duty_usd": round(duty_usd, 2),
        "used_surcharge_usd": round(used_surcharge_usd, 2),
        "vat_usd": round(vat_usd, 2),
        "courier_fee_usd": round(courier_fee_usd, 2),
        "customs_broker_clp": broker_clp,
        "other_clp": cfg["other_clp"],
        "rate_clp": round(rate, 2),
        "effective_rate_clp": effective_rate,
        "overhead_pct": overhead_pct,
        "total_usd": round(total_usd, 2),
        "landed_clp": landed_clp,
        "origin": "usa" if is_usa else "other",
        "tax_mode": tax_mode,
        "tax_label": tax_label,
        "requires_broker": requires_broker,
        "assumptions": "Estimación referencial; TLC exige declaración de origen USA; sobre US$1.000 FOB puede requerir Agente de Aduanas (DIN).",
    }


def fair_landed_for(
    listing: dict,
    fair_chile_clp: int | None,
    est: float,
    settings: dict | None = None,
    *,
    rate: float | None = None,
    market_factor: float = 1.0,
    basis: dict | None = None,
) -> tuple[int | None, int | None]:
    """Costo justo estimado puesto en Chile de importar un ejemplar a precio justo de mercado afuera.

    Devuelve (fair_landed_clp, fair_abroad_usd). Así se compara manzana con manzana:
    el costo real puesto en Chile de este aviso frente al costo normal de importar ese mismo modelo.
    """
    if not fair_chile_clp:
        return None, None
    settings = settings or db.get_settings()
    attrs = listing.get("attributes") or {}
    imp = attrs.get("Importación") if isinstance(attrs.get("Importación"), dict) else {}
    r_rate = float(imp.get("rate_clp") or rate or fichas.dollar())
    if r_rate <= 0:
        return None, None
    origin = (
        imp.get("origin")
        or attrs.get("Origen importación")
        or guess_origin(listing.get("title") or "", listing.get("description") or "")
    )
    cond = scoring.condition_factor(float(est))
    if basis and basis.get("usd_mid") and not basis.get("otra_version"):
        fair_abroad_usd = float(basis["usd_mid"]) * cond
    else:
        mf = max(0.8, min(1.4, float(market_factor or 1.0)))
        fair_abroad_usd = fair_chile_clp / (r_rate * mf)
    if fair_abroad_usd <= 0:
        return None, None
    cfg = _config(settings)
    est_fair = estimate(
        fair_abroad_usd,
        r_rate,
        settings,
        origin=origin,
        source="reverb",
        us_shipping_usd=cfg["us_shipping_usd"],
    )
    fair_landed = int(round(est_fair["landed_clp"], -4)) or None
    return fair_landed, int(round(fair_abroad_usd)) or None


def apply_scoring(
    ai: dict,
    listing: dict,
    settings: dict,
    *,
    rate: float | None = None,
    market_factor: float = 1.0,
    basis: dict | None = None,
) -> dict:
    """Aplica scoring.apply usando valor local en Chile o costo justo importado para avisos internacionales."""
    ai = {**{k: v for k, v in ai.items() if k != "evitado"}, **({"evitado": True} if scoring.avoided(listing, settings) else {})}
    if db.is_local_source(listing.get("source")):
        return scoring.apply({**ai, "trato": deal.of(listing, settings, ai)}, listing.get("price"), settings)
    p = {**ai["parts"], **(ai.get("level") or {})}
    fair_chile = scoring.fair_price(p["base"], p["est"])
    fair_landed, fair_usd = fair_landed_for(
        listing,
        fair_chile,
        p["est"],
        settings,
        rate=rate,
        market_factor=market_factor,
        basis=basis,
    )
    return scoring.apply(
        ai,
        listing.get("price"),
        settings,
        fair_override=fair_landed,
        fair_chile_clp=fair_chile,
        fair_abroad_usd=fair_usd,
    )


def _safe_photos(urls: list[str] | None) -> list[str]:
    out: list[str] = []
    for raw in (urls or []):
        u = str(raw or "").strip()
        if u and photos.allowed(u) and u not in out:
            out.append(u)
    return out


def _location_text(source: str, url: str, seller_country: str | None) -> str:
    store = SOURCES[source]["label"]
    if source == "international":
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
        store = host or store
    cname = country_label(seller_country)
    return f"{store} · {cname}" if cname else f"{store} · Internacional"


def _upsert_import_item(
    *,
    source: str,
    url: str,
    title: str,
    usd: float,
    condition: str | None = None,
    description: str | None = None,
    photo_url: str | None = None,
    photo_urls: list[str] | None = None,
    us_shipping_usd: float | None = None,
    direct_shipping_usd: float | None = None,
    origin: str | None = None,
    seller_country: str | None = None,
    seller: str | None = None,
    currency: str = "USD",
    original_price: float | None = None,
    query: str = "importación internacional",
    settings: dict | None = None,
    rate: float | None = None,
) -> tuple[dict, bool]:
    settings = settings or db.get_settings()
    rate = float(rate or fichas.dollar())
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    existing = db.get_listing(f"{source}:{key}")
    old_attrs = (existing or {}).get("attributes") or {}
    chosen_origin = origin if origin in ("usa", "other") else (
        old_attrs.get("Origen importación")
        or guess_origin(title, description or "")
    )
    chosen_country = normalize_country(seller_country) or normalize_country(old_attrs.get("País vendedor")) or _default_country_for_url(source, url)
    calc = estimate(
        usd, rate, settings,
        origin=chosen_origin, source=source,
        us_shipping_usd=us_shipping_usd,
        direct_shipping_usd=direct_shipping_usd,
    )
    attrs = {
        "Importación": calc,
        "Precio USD": round(usd, 2),
        "Precio USA USD": round(usd, 2),  # compatibilidad hacia atrás
        "Tienda": source,
        "Origen importación": chosen_origin,
        "Moneda origen": str(currency or "USD").upper(),
    }
    if original_price is not None and math.isfinite(original_price) and original_price > 0:
        attrs["Precio origen"] = round(float(original_price), 2)
    if chosen_country:
        attrs["País vendedor"] = chosen_country
        attrs["País vendedor nombre"] = country_label(chosen_country) or chosen_country
    if direct_shipping_usd is not None:
        attrs["Envío directo USD"] = round(_num(direct_shipping_usd, 0.0, 0.0, 5000.0), 2)
    if us_shipping_usd is not None:
        val_ship = round(_num(us_shipping_usd, 0.0, 0.0, 1000.0), 2)
        attrs["Envío origen USD"] = val_ship
        attrs["Envío USA USD"] = val_ship
    if condition:
        attrs["Estado"] = str(condition).strip()[:60]
    pic_list = _safe_photos(photo_urls if photo_urls else ([photo_url] if photo_url else []))
    item = {
        "source": source,
        "external_id": key,
        "url": url,
        "title": title,
        "price": calc["landed_clp"],
        "currency": "CLP",
        "location": _location_text(source, url, chosen_country),
        "description": description or None,
        "photos": pic_list,
        "seller": seller or None,
        "attributes": attrs,
        "has_detail": bool(description or len(pic_list) > 1),
    }
    return db.upsert_listing(item, query)


def capture(source: str, page_url: str, items: list[dict]) -> dict:
    if source not in SOURCES or source == "international":
        raise ValueError("Tienda no autorizada.")
    _allowed_url(page_url, source, search=True)
    settings = db.get_settings()
    rate = fichas.dollar()
    euro_clp = fichas.euro()
    found, new, rejected = 0, 0, 0
    for raw in items[:250]:
        try:
            title = re.sub(r"\s+", " ", str(raw.get("title") or "")).strip()[:220]
            cur = str(raw.get("currency") or "USD").strip().upper()
            raw_price = float(raw.get("price_usd"))
            usd = to_usd(raw_price, cur, rate_clp=rate, euro_clp=euro_clp) if cur != "USD" else raw_price
            if not math.isfinite(usd) or len(title) < 3 or not 50 <= usd <= 100000:
                raise ValueError
            url = _allowed_url(str(raw.get("url") or ""), source)
            ship = raw.get("us_shipping_usd")
            us_ship = float(ship) if ship is not None and ship != "" else None
            if us_ship is not None:
                if cur != "USD":
                    us_ship = to_usd(us_ship, cur, rate_clp=rate, euro_clp=euro_clp)
                if not math.isfinite(us_ship) or us_ship < 0 or us_ship > 1000:
                    us_ship = None
        except (ValueError, TypeError, OverflowError):
            rejected += 1
            continue
        _, created = _upsert_import_item(
            source=source,
            url=url,
            title=title,
            usd=usd,
            condition=raw.get("condition"),
            description=raw.get("description"),
            photo_url=raw.get("photo_url"),
            us_shipping_usd=us_ship,
            origin=raw.get("origin"),
            seller_country=raw.get("seller_country"),
            currency=cur,
            original_price=raw_price if cur != "USD" else None,
            settings=settings,
            rate=rate,
        )
        found += 1
        new += int(created)
    return {"found": found, "new": new, "rejected": rejected, "rate_clp": round(rate, 2)}


def add_manual(
    *,
    title: str,
    price_usd: float,
    url: str,
    source: str | None = None,
    condition: str | None = None,
    us_shipping_usd: float | None = None,
    direct_shipping_usd: float | None = None,
    origin: str | None = None,
    seller_country: str | None = None,
    currency: str = "USD",
    photo_url: str | None = None,
    description: str | None = None,
) -> dict:
    """Agrega manualmente una guitarra de cualquier tienda internacional (Reverb, Thomann, Digimart, eBay, Sweetwater, GC u otra)."""
    source = source or detect_or_generic_source(url)
    if source not in SOURCES:
        raise ValueError("Usa un enlace HTTPS válido de una tienda internacional (Reverb, Thomann, Digimart, eBay, Sweetwater, Guitar Center u otra).")
    clean_url = _allowed_url(url, source)
    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()[:220]
    if len(clean_title) < 3:
        raise ValueError("Ingresa el nombre o modelo de la guitarra.")
    cur = str(currency or "USD").strip().upper()
    rate = fichas.dollar()
    euro_clp = fichas.euro()
    if not math.isfinite(price_usd) or price_usd <= 0:
        raise ValueError("Ingresa un precio válido mayor a cero.")
    usd = to_usd(price_usd, cur, rate_clp=rate, euro_clp=euro_clp)
    if not math.isfinite(usd) or not 50 <= usd <= 100000:
        raise ValueError("El precio equivalente debe estar entre US$50 y US$100.000.")
    ship_us = to_usd(us_shipping_usd, cur, rate_clp=rate, euro_clp=euro_clp) if us_shipping_usd is not None else None
    ship_direct = to_usd(direct_shipping_usd, cur, rate_clp=rate, euro_clp=euro_clp) if direct_shipping_usd is not None else None
    row, created = _upsert_import_item(
        source=source,
        url=clean_url,
        title=clean_title,
        usd=usd,
        condition=condition,
        description=description,
        photo_url=photo_url,
        us_shipping_usd=ship_us,
        direct_shipping_usd=ship_direct,
        origin=origin,
        seller_country=seller_country,
        currency=cur,
        original_price=price_usd if cur != "USD" else None,
        query="importación manual",
        rate=rate,
    )
    return {"item": row, "created": created}


def set_item_origin(lid: str, origin: str) -> dict:
    """Cambia origen ('usa' TLC 0% vs 'other' 6%+3%) de una guitarra importada y recalcula sin gastar cuota."""
    if origin not in ("usa", "other"):
        raise ValueError("Origen inválido.")
    row = db.get_listing(lid)
    if not row or db.is_local_source(row["source"]):
        raise LookupError("Guitarra importada no encontrada.")
    attrs = dict(row.get("attributes") or {})
    usd = float(attrs.get("Precio USD") or attrs.get("Precio USA USD") or 0)
    if usd <= 0:
        raise ValueError("El aviso no tiene precio en USD.")
    us_ship = attrs.get("Envío origen USD") if attrs.get("Envío origen USD") is not None else attrs.get("Envío USA USD")
    direct_ship = attrs.get("Envío directo USD")
    calc = estimate(usd, origin=origin, source=row["source"], us_shipping_usd=us_ship, direct_shipping_usd=direct_ship)
    attrs["Importación"] = calc
    attrs["Origen importación"] = origin
    return db.update_import_cost(lid, calc["landed_clp"], attrs)


def recalculate(settings: dict | None = None) -> dict:
    """Recalcula el costo puesto en Chile de todas las importadas sin marcar ai_stale ni falsear bajas de precio."""
    settings = settings or db.get_settings()
    rate = fichas.dollar()
    updated = 0
    for row in db.list_listings(scope="international", limit=5000, show_hidden=True):
        attrs = dict(row.get("attributes") or {})
        raw_usd = attrs.get("Precio USD") if attrs.get("Precio USD") is not None else attrs.get("Precio USA USD")
        try:
            usd = float(raw_usd)
        except (ValueError, TypeError):
            continue
        origin = attrs.get("Origen importación") or guess_origin(row["title"], row.get("description") or "")
        us_ship = attrs.get("Envío origen USD") if attrs.get("Envío origen USD") is not None else attrs.get("Envío USA USD")
        direct_ship = attrs.get("Envío directo USD")
        calc = estimate(usd, rate, settings, origin=origin, source=row["source"], us_shipping_usd=us_ship, direct_shipping_usd=direct_ship)
        attrs.update({
            "Importación": calc,
            "Precio USD": round(usd, 2),
            "Precio USA USD": round(usd, 2),
            "Tienda": row["source"],
            "Origen importación": origin,
        })
        db.update_import_cost(row["id"], calc["landed_clp"], attrs)
        updated += 1
    return {"updated": updated, "rate_clp": round(rate, 2)}


def _chile_index() -> tuple[dict[str, list[dict]], dict[str, dict], float]:
    """Índice de precios locales (solo Chile) por clave de modelo, para comparar cada guitarra importada."""
    raw_fichas = db.get_fichas()
    asks: dict[str, list[int]] = {}
    local_rows: dict[str, list[dict]] = {}
    sheets: dict[str, dict] = {}
    for row in db.list_listings(scope="local", limit=5000):
        k = scoring.model_key(row.get("ai"))
        if not k:
            continue
        sheet = raw_fichas.get(k)
        ck = fichas.canon(k, sheet)
        if sheet:
            sheets.setdefault(ck, sheet)
        local_rows.setdefault(ck, []).append(row)
        if (row.get("price") or 0) >= scoring.FAKE_PRICE:
            asks.setdefault(ck, []).append(row["price"])
    rate = fichas.dollar()
    factor = fichas.market_factor(sheets, asks, rate)
    values = {ck: fichas.value(sheets.get(ck), asks.get(ck, []), rate, factor) for ck in set(local_rows) | set(sheets)}
    return local_rows, values, rate


def _match_chile(row: dict, local_rows: dict[str, list[dict]], values: dict[str, dict | None], raw_fichas: dict[str, dict]) -> dict:
    """Compara una guitarra importada contra el valor usado en Chile del mismo modelo."""
    ai = row.get("ai") or {}
    key = scoring.model_key(ai)
    if not key:
        tokens = set(re.findall(r"[a-z0-9]{3,}", row["title"].lower()))
        best_ck, best_hits = None, 0
        for ck in local_rows:
            ck_words = set(re.findall(r"[a-z0-9]{3,}", ck))
            if ck_words and ck_words <= tokens and len(ck_words) > best_hits:
                best_ck, best_hits = ck, len(ck_words)
        ck = best_ck
    else:
        ck = fichas.canon(key, raw_fichas.get(key))

    if not ck:
        return {"chile_valor": None, "chile_count": 0, "diff_clp": None, "diff_pct": None, "import_verdict": "sin_comparar", "chile_best": None}

    matches = local_rows.get(ck) or []
    val = values.get(ck)
    chile_ref = (val or {}).get("valor") or ((ai.get("fair_chile_clp") or ai.get("fair_price_clp")) if ai.get("price_basis") else None)
    best_local = min((m for m in matches if (m.get("price") or 0) >= scoring.FAKE_PRICE), key=lambda m: m["price"], default=None)
    if not chile_ref and best_local:
        chile_ref = best_local["price"]

    landed = row.get("price") or 0
    if not chile_ref or landed <= 0:
        return {
            "chile_valor": None,
            "chile_count": len(matches),
            "diff_clp": None,
            "diff_pct": None,
            "import_verdict": "solo_afuera" if not matches else "sin_comparar",
            "chile_best": best_local and {"id": best_local["id"], "title": best_local["title"], "price": best_local["price"]},
        }

    diff_clp = round(chile_ref - landed)  # positivo = más barata importada
    diff_pct = round((diff_clp / chile_ref) * 100, 1)
    verdict = "vale_pena" if diff_pct >= 10 else "mas_cara" if diff_pct <= -10 else "similar"
    return {
        "chile_valor": int(chile_ref),
        "chile_certainty": (val or {}).get("certeza"),
        "chile_count": len(matches),
        "diff_clp": diff_clp,
        "diff_pct": diff_pct,
        "import_verdict": verdict,
        "chile_best": best_local and {"id": best_local["id"], "title": best_local["title"], "price": best_local["price"]},
    }


def list_with_comparison() -> list[dict]:
    """Todas las guitarras internacionales con su desglose de costos y comparación frente a Chile."""
    raw_fichas = db.get_fichas()
    local_rows, values, _ = _chile_index()
    rows = db.list_listings(scope="international", sort="score", limit=5000)
    out = []
    for row in rows:
        attrs = row.get("attributes") or {}
        comp = _match_chile(row, local_rows, values, raw_fichas)
        seller_country = normalize_country(attrs.get("País vendedor")) or _default_country_for_url(row["source"], row["url"])
        est = attrs.get("Importación") or {}
        out.append({
            "id": row["id"],
            "title": row["title"],
            "display_title": (row.get("ai") or {}).get("display_title") or (row.get("ai") or {}).get("std_name") or row["title"],
            "std_name": (row.get("ai") or {}).get("std_name"),
            "source": row["source"],
            "url": row["url"],
            "location": row.get("location"),
            "photo": (row.get("photos") or [None])[0],
            "condition": attrs.get("Estado"),
            "origin": attrs.get("Origen importación") or guess_origin(row["title"], row.get("description") or ""),
            "seller_country": seller_country,
            "seller_country_name": attrs.get("País vendedor nombre") or country_label(seller_country),
            "region": region_of_country(seller_country),
            "currency": attrs.get("Moneda origen") or "USD",
            "original_price": attrs.get("Precio origen"),
            "price_usd": attrs.get("Precio USD") if attrs.get("Precio USD") is not None else attrs.get("Precio USA USD"),
            "us_shipping_usd": attrs.get("Envío origen USD") if attrs.get("Envío origen USD") is not None else attrs.get("Envío USA USD"),
            "direct_shipping_usd": attrs.get("Envío directo USD"),
            "shipping_mode": est.get("shipping_mode") or "courier",
            "landed_clp": row.get("price"),
            "estimate": est,
            "score": row.get("ai_score"),
            "verdict": (row.get("ai") or {}).get("verdict"),
            "headline": (row.get("ai") or {}).get("headline"),
            "stale": row.get("ai_stale"),
            "first_seen": row.get("first_seen"),
            **comp,
        })
    out.sort(key=lambda r: (
        r["score"] is None and r["diff_pct"] is None,
        -(r["score"] or 0),
        -(r["diff_pct"] if r["diff_pct"] is not None else -999),
        r["first_seen"] or "",
    ))
    return out


_USED_SLUGS = {"mint", "mint-inventory", "excellent", "very-good", "good", "fair", "poor"}
_ELECTRIC_EXCLUDE = re.compile(r"\b(?:neck only|body only|pickup|pickups|humbucker|case only|gig bag only|bridge only|tremolo arm|pickguard|knob|strap|bass guitar|acoustic)\b", re.I)


def _extract_reverb_country(it: dict) -> str | None:
    loc = it.get("location") if isinstance(it.get("location"), dict) else {}
    shop = it.get("shop") if isinstance(it.get("shop"), dict) else {}
    addr = shop.get("address") if isinstance(shop.get("address"), dict) else {}
    ship = it.get("shipping") if isinstance(it.get("shipping"), dict) else {}
    for candidate in (
        loc.get("country_code"),
        addr.get("country_code"),
        ship.get("origin_country_code"),
        it.get("origin_country_code"),
    ):
        if code := normalize_country(candidate):
            return code
    return None


def _extract_reverb_shipping(it: dict, seller_country: str | None, rate_clp: float, euro_clp: float | None) -> tuple[float | None, float | None]:
    """Devuelve (us_shipping_usd, direct_shipping_usd). Prioriza envío directo a Chile si existe."""
    shipping = it.get("shipping") or {}
    rates = shipping.get("rates") or []
    by_region: dict[str, float] = {}
    for rate in rates:
        if not isinstance(rate, dict):
            continue
        reg = str(rate.get("region_code") or "").upper()
        r_obj = rate.get("rate") or {}
        cur = str(r_obj.get("currency") or "USD").upper()
        try:
            amt = float(r_obj.get("amount") or 0)
            usd_amt = to_usd(amt, cur, rate_clp=rate_clp, euro_clp=euro_clp) if cur != "USD" else amt
            if math.isfinite(usd_amt) and 0 <= usd_amt <= 2000:
                by_region.setdefault(reg, round(usd_amt, 2))
        except (ValueError, TypeError):
            continue

    # Envío directo a Chile (o Sudamérica / resto del mundo si el vendedor no está en EE. UU.)
    for direct_key in ("CL", "SA"):
        if direct_key in by_region:
            return None, by_region[direct_key]
    if seller_country and seller_country != "US":
        for direct_key in ("XX", "ROW"):
            if direct_key in by_region:
                return None, by_region[direct_key]
    for us_key in ("US_CON", "US"):
        if us_key in by_region:
            return by_region[us_key], None
    for fallback_key in ("XX", "ROW"):
        if fallback_key in by_region:
            return None, by_region[fallback_key]
    return None, None


def search_reverb_api(query: str, min_usd: float, max_usd: float, limit: int = 30, region: str = "") -> list[dict]:
    """Consulta la API pública oficial de Reverb (v3, sin API key): avisos usados de todo el mundo con país real, fotos y envío."""
    headers = {"Accept": "application/hal+json", "Accept-Version": "3.0", "User-Agent": "GuitarHub/2.1"}
    params: dict[str, object] = {
        "query": query,
        "currency": "USD",
        "price_min": int(max(0, min_usd)),
        "price_max": int(max(50, max_usd)),
        "per_page": min(50, max(15, limit * 2)),
    }
    reg = str(region or "").strip().upper()
    if reg:
        params["item_region"] = REVERB_REGIONS.get(reg, reg)

    try:
        r = httpx.get("https://api.reverb.com/api/listings/all", params=params, headers=headers, timeout=18, verify=photos._ssl_context())
        if r.status_code != 200:
            return []
        data = r.json()
    except (httpx.HTTPError, ValueError, OSError):
        return []

    rate_clp = fichas.dollar()
    euro_clp = fichas.euro()
    out: list[dict] = []
    for it in data.get("listings") or []:
        if not isinstance(it, dict):
            continue
        cond = it.get("condition") or {}
        slug = str(cond.get("slug") or "").lower()
        if slug == "brand-new" or (slug and slug not in _USED_SLUGS):
            continue
        title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()[:220]
        if len(title) < 3 or _ELECTRIC_EXCLUDE.search(title):
            continue
        cats = " ".join(str(c.get("full_name") or c.get("name") or "") for c in (it.get("categories") or []) if isinstance(c, dict)).lower()
        if cats and not any(k in cats for k in ("electric guitar", "solid body", "semi-hollow", "hollow body")):
            continue

        buyer_price = it.get("buyer_price") if isinstance(it.get("buyer_price"), dict) else {}
        price_obj = it.get("price") if isinstance(it.get("price"), dict) else {}
        chosen_price = buyer_price if str(buyer_price.get("currency") or "").upper() == "USD" else price_obj
        cur = str(chosen_price.get("currency") or "USD").upper()
        try:
            raw_amt = float(chosen_price.get("amount") or 0)
            usd = to_usd(raw_amt, cur, rate_clp=rate_clp, euro_clp=euro_clp) if cur != "USD" else raw_amt
        except (ValueError, TypeError):
            continue
        if not (min_usd <= usd <= max_usd) or usd < 50:
            continue
        web_url = str(((it.get("_links") or {}).get("web") or {}).get("href") or "")
        try:
            clean_url = _allowed_url(web_url, "reverb")
        except ValueError:
            continue

        seller_country = _extract_reverb_country(it)
        us_ship, direct_ship = _extract_reverb_shipping(it, seller_country, rate_clp, euro_clp)

        photo_urls: list[str] = []
        for ph in (it.get("photos") or [])[:8]:
            links = (ph.get("_links") or {}) if isinstance(ph, dict) else {}
            u = (links.get("large_crop") or links.get("full") or {}).get("href")
            if u and photos.allowed(u) and u not in photo_urls:
                photo_urls.append(u)

        raw_desc = str(it.get("description") or "")
        desc = re.sub(r"\s+", " ", BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True))[:2000] if raw_desc else None
        shop_name = str(it.get("shop_name") or (it.get("shop") or {}).get("name") or "").strip()[:100] or None
        origin_text = f"{title} {it.get('make') or ''} {it.get('model') or ''} {desc or ''}"
        origin = guess_origin(origin_text)
        out.append({
            "source": "reverb",
            "url": clean_url,
            "title": title,
            "price_usd": round(usd, 2),
            "currency": cur,
            "original_price": raw_amt if cur != "USD" else None,
            "condition": str(cond.get("display_name") or "").strip()[:60] or None,
            "us_shipping_usd": us_ship,
            "direct_shipping_usd": direct_ship,
            "photo_urls": photo_urls,
            "description": desc,
            "origin": origin,
            "seller_country": seller_country,
            "seller": shop_name,
        })
        if len(out) >= limit:
            break
    return out


def _reverb_item_id(url: str) -> str | None:
    m = re.search(r"/item/(\d+)", str(url or ""))
    return m.group(1) if m else None


def fetch_reverb_detail(url: str) -> dict | None:
    """Lee el detalle público de un aviso de Reverb: galería completa de fotos, país real y tienda."""
    item_id = _reverb_item_id(url)
    if not item_id:
        return None
    headers = {"Accept": "application/hal+json", "Accept-Version": "3.0", "User-Agent": "GuitarHub/2.1"}
    try:
        r = httpx.get(f"https://api.reverb.com/api/listings/{item_id}", headers=headers, timeout=15, verify=photos._ssl_context())
        if r.status_code != 200:
            return None
        it = r.json()
    except (httpx.HTTPError, ValueError, OSError):
        return None
    if not isinstance(it, dict):
        return None

    photo_urls: list[str] = []
    for ph in (it.get("photos") or [])[:10]:
        links = (ph.get("_links") or {}) if isinstance(ph, dict) else {}
        u = (links.get("large_crop") or links.get("full") or {}).get("href")
        if u and photos.allowed(u) and u not in photo_urls:
            photo_urls.append(u)

    seller_country = _extract_reverb_country(it)
    shop_name = str(it.get("shop_name") or (it.get("shop") or {}).get("name") or "").strip()[:100] or None
    rate_clp = fichas.dollar()
    euro_clp = fichas.euro()
    us_ship, direct_ship = _extract_reverb_shipping(it, seller_country, rate_clp, euro_clp)

    buyer_price = it.get("buyer_price") if isinstance(it.get("buyer_price"), dict) else {}
    price_obj = it.get("price") if isinstance(it.get("price"), dict) else {}
    chosen_price = buyer_price if str(buyer_price.get("currency") or "").upper() == "USD" else price_obj
    cur = str(chosen_price.get("currency") or "USD").upper()
    price_usd = None
    try:
        raw_amt = float(chosen_price.get("amount") or 0)
        if raw_amt > 0:
            price_usd = round(to_usd(raw_amt, cur, rate_clp=rate_clp, euro_clp=euro_clp) if cur != "USD" else raw_amt, 2)
    except (ValueError, TypeError):
        price_usd = None

    state_slug = str((it.get("state") or {}).get("slug") or "").lower()
    sold = state_slug in ("sold", "ended", "suspended")
    return {
        "photo_urls": photo_urls,
        "seller_country": seller_country,
        "seller": shop_name,
        "us_shipping_usd": us_ship,
        "direct_shipping_usd": direct_ship,
        "price_usd": price_usd,
        "sold": sold,
        "state": state_slug,
    }


def recheck_reverb(row: dict, settings: dict | None = None, rate: float | None = None) -> dict:
    """Consulta en vivo precio actual y disponibilidad de un aviso de Reverb (0 tokens IA)."""
    got = fetch_reverb_detail(row["url"])
    if not got:
        return {"ok": False, "changed": False, "sold": False, "message": "No pude consultar Reverb para este aviso."}
    settings = settings or db.get_settings()
    rate = float(rate or fichas.dollar())
    attrs = dict(row.get("attributes") or {})
    old_price = row.get("price")
    old_usd = attrs.get("Precio USD") if attrs.get("Precio USD") is not None else attrs.get("Precio USA USD")
    usd = got.get("price_usd") or old_usd
    sold = bool(got.get("sold"))
    if sold:
        attrs["Vendido"] = True
    else:
        attrs.pop("Vendido", None)
    country = got.get("seller_country") or normalize_country(attrs.get("País vendedor"))
    if country:
        attrs["País vendedor"] = country
        attrs["País vendedor nombre"] = country_label(country) or country
    if got.get("direct_shipping_usd") is not None:
        attrs["Envío directo USD"] = round(got["direct_shipping_usd"], 2)
    elif got.get("us_shipping_usd") is not None:
        attrs["Envío origen USD"] = round(got["us_shipping_usd"], 2)
        attrs["Envío USA USD"] = round(got["us_shipping_usd"], 2)

    new_price = old_price
    if usd:
        origin = attrs.get("Origen importación") or guess_origin(row["title"], row.get("description") or "")
        calc = estimate(
            float(usd), rate, settings,
            origin=origin, source="reverb",
            us_shipping_usd=attrs.get("Envío origen USD"),
            direct_shipping_usd=attrs.get("Envío directo USD"),
        )
        attrs["Importación"] = calc
        attrs["Precio USD"] = round(float(usd), 2)
        attrs["Precio USA USD"] = round(float(usd), 2)
        new_price = calc["landed_clp"]

    usd_changed = bool(usd and old_usd and abs(float(usd) - float(old_usd)) >= 1.0)
    if new_price and usd_changed:
        db.update_price(row["id"], new_price, attrs)
    elif new_price:
        db.update_import_cost(row["id"], new_price, attrs)
    if sold:
        msg = "Figura como vendido o finalizado en Reverb."
    elif usd_changed and old_price and new_price:
        a, b = f"${old_price:,}".replace(",", "."), f"${new_price:,}".replace(",", ".")
        msg = f"Cambió de precio: US${round(float(old_usd))} → US${round(float(usd))} ({a} → {b})."
    else:
        msg = "Sigue publicado al mismo precio en Reverb."
    return {"ok": True, "changed": usd_changed, "sold": sold, "message": msg}


def recheck_all_reverb(log=lambda _m: None, *, only_stale_hours: int = 0, limit: int = 60) -> dict:
    """Actualiza precio y disponibilidad de guitarras de Reverb guardadas (sin cuota IA)."""
    from . import jobs
    if only_stale_hours > 0:
        rows = db.stale_reverb_listings(max_age_hours=only_stale_hours, limit=limit)
    else:
        rows = [r for r in db.list_listings(scope="international", limit=5000) if r.get("source") == "reverb"]
    if not rows:
        return {"checked": 0, "changed": 0, "sold": 0}
    settings = db.get_settings()
    rate = fichas.dollar()
    log(f"Revisando precios y disponibilidad de {len(rows)} avisos de Reverb…")
    checked = changed = sold = 0
    jobs.progress(0, len(rows), "Actualizando precios Reverb")

    def one(row: dict) -> dict:
        return recheck_reverb(row, settings=settings, rate=rate)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for res in pool.map(one, rows):
            checked += 1
            if res.get("changed"):
                changed += 1
            if res.get("sold"):
                sold += 1
            jobs.progress(checked, len(rows), "Actualizando precios Reverb")
    jobs.recompute()
    msg = f"Reverb: {checked} revisados · {changed} cambiaron de precio · {sold} vendidos/finalizados."
    log(msg)
    return {"checked": checked, "changed": changed, "sold": sold, "message": msg}


def enrich_reverb_rows(rows: list[dict], *, cache_cover: bool = True, max_workers: int = 6) -> dict:
    """Completa país real, tienda, galería de fotos y caché local de portada para avisos de Reverb (sin gastar cuota IA)."""
    reverb_rows = [r for r in rows if r and r.get("source") == "reverb"]
    if not reverb_rows:
        return {"enriched": 0, "cached": 0}
    settings = db.get_settings()
    rate = fichas.dollar()
    enriched, cached = 0, 0

    def work(row: dict) -> tuple[bool, bool]:
        got_detail = fetch_reverb_detail(row["url"])
        did_enrich = False
        cover_url = (row.get("photos") or [None])[0]
        if got_detail:
            p_urls = got_detail.get("photo_urls") or row.get("photos") or []
            if p_urls:
                cover_url = p_urls[0]
            attrs = dict(row.get("attributes") or {})
            country = got_detail.get("seller_country") or normalize_country(attrs.get("País vendedor"))
            usd = attrs.get("Precio USD") if attrs.get("Precio USD") is not None else attrs.get("Precio USA USD")
            if country:
                attrs["País vendedor"] = country
                attrs["País vendedor nombre"] = country_label(country) or country
            direct_ship = got_detail.get("direct_shipping_usd")
            us_ship = got_detail.get("us_shipping_usd")
            if direct_ship is not None:
                attrs["Envío directo USD"] = round(direct_ship, 2)
            elif us_ship is not None:
                attrs["Envío origen USD"] = round(us_ship, 2)
                attrs["Envío USA USD"] = round(us_ship, 2)
            new_price = row.get("price")
            if usd:
                origin = attrs.get("Origen importación") or guess_origin(row["title"], row.get("description") or "")
                calc = estimate(
                    float(usd), rate, settings,
                    origin=origin, source="reverb",
                    us_shipping_usd=attrs.get("Envío origen USD"),
                    direct_shipping_usd=attrs.get("Envío directo USD"),
                )
                attrs["Importación"] = calc
                new_price = calc["landed_clp"]
            # Guardar fotos, ubicación real y tienda sin marcar ai_stale si ya tiene análisis.
            db.upsert_listing({
                "source": "reverb",
                "external_id": row["external_id"],
                "url": row["url"],
                "title": row["title"],
                "location": _location_text("reverb", row["url"], country),
                "seller": got_detail.get("seller") or row.get("seller"),
                "photos": p_urls,
                "has_detail": True,
            })
            if new_price:
                db.update_import_cost(row["id"], new_price, attrs)
            if row.get("ai") and not row.get("ai_stale"):
                db.update_listing(row["id"], ai_stale=False)
            did_enrich = True
        did_cache = False
        if cache_cover and cover_url:
            did_cache = photos.fetch_cached(cover_url) is not None
        return did_enrich, did_cache

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for e, c in pool.map(work, reverb_rows):
            enriched += int(e)
            cached += int(c)
    return {"enriched": enriched, "cached": cached}


def discover(query: str, min_usd: float, max_usd: float, log=lambda _m: None, region: str = "") -> dict:
    """Busca avisos usados reales en Reverb a nivel mundial (API pública oficial, 0 tokens)."""
    clean_q = re.sub(r"\s+", " ", str(query or "")).strip()[:120]
    if len(clean_q) < 2:
        raise ValueError("Escribe qué modelo buscar (ej. Ibanez RG5170B).")
    min_usd = _num(min_usd, 0.0, 0.0, 50000.0)
    max_usd = _num(max_usd, 3500.0, max(50.0, min_usd + 1), 100000.0)
    clean_reg = str(region or "").strip().upper()
    settings = db.get_settings()
    rate = fichas.dollar()
    saved, created_n, skipped = 0, 0, 0

    reg_label = country_label(clean_reg) or ({"EU": "Europa"}.get(clean_reg) if clean_reg else "Todo el mundo")
    log(f"Consultando Reverb ({reg_label}) en vivo para «{clean_q}» (US${int(min_usd)}–{int(max_usd)})…")
    reverb_rows = search_reverb_api(clean_q, min_usd, max_usd, limit=30, region=clean_reg)
    q_tag = f"Internacional ({reg_label}): {clean_q}" if clean_reg else f"Internacional: {clean_q}"
    saved_rows: list[dict] = []
    for item in reverb_rows:
        p_urls = item.get("photo_urls") or []
        row, is_new = _upsert_import_item(
            source="reverb",
            url=item["url"],
            title=item["title"],
            usd=item["price_usd"],
            condition=item.get("condition"),
            description=item.get("description"),
            photo_urls=p_urls,
            us_shipping_usd=item.get("us_shipping_usd"),
            direct_shipping_usd=item.get("direct_shipping_usd"),
            origin=item.get("origin"),
            seller_country=item.get("seller_country"),
            seller=item.get("seller"),
            currency=item.get("currency") or "USD",
            original_price=item.get("original_price"),
            query=q_tag,
            settings=settings,
            rate=rate,
        )
        if row:
            saved_rows.append(row)
        saved += 1
        created_n += int(is_new)

    if saved_rows:
        enrich_reverb_rows(saved_rows, cache_cover=True)

    log(f"Reverb ({reg_label}): {saved} guitarras usadas encontradas ({created_n} nuevas).")
    return {"found": saved, "new": created_n, "skipped": skipped, "rate_clp": round(rate, 2), "region": clean_reg}
