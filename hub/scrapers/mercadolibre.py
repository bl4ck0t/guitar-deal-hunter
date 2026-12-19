"""Mercado Libre Chile: lectura de páginas que el usuario abre.

Mercado Libre cerró su API pública de búsqueda y pide iniciar sesión a las visitas automáticas, así que
el Hub no lo consulta por su cuenta. Los avisos llegan desde la ventana de la app (`hub/ml_window.py`)
o desde la extensión de Chrome, con la página que el usuario tiene abierta.
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

from .common import SourceBlocked, clean_text, parse_price

SOURCE = "mercadolibre"
CATEGORY_URL = "https://listado.mercadolibre.cl/instrumentos/guitarras/electricas/usado/"
ID_RES = (re.compile(r"[?&#]wid=(MLC)(\d+)"), re.compile(r"/(MLC)-(\d+)"), re.compile(r"\b(MLC)(\d{6,})\b"))


def item_id(url: str) -> str | None:
    for rx in ID_RES:
        m = rx.search(url or "")
        if m:
            return m.group(1) + m.group(2)
    return None


def _marketplace_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    return parsed.scheme == "https" and bool(re.fullmatch(r"(?:[a-z0-9-]+\.)*mercadoli[bv]re\.(?:cl|com(?:\.[a-z]{2})?)", host))


def _img(tag) -> str | None:
    if not tag:
        return None
    for attr in ("data-zoom", "data-src", "src"):
        v = tag.get(attr)
        if v and v.startswith("http") and "data:image" not in v:
            return v
    return None


def _hi_res(url: str) -> str:
    # D_Q_NP_..-V.webp (miniatura) -> D_NQ_NP_..-O.webp (original)
    return re.sub(r"-[A-Z]\.(webp|jpg|jpeg|png)$", r"-O.\1", url.replace("D_Q_NP_", "D_NQ_NP_"))


# ------------------------------------------------------------------ parsers
def parse_search_html(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    out: dict[str, dict] = {}
    cards = soup.select(".poly-card") or soup.select("li.ui-search-layout__item")
    for card in cards:
        link = card.select_one("a.poly-component__title, h3 a, a.ui-search-link, a[href*='MLC']")
        if not link or not link.get("href"):
            continue
        href = urljoin("https://www.mercadolibre.cl/", link["href"])
        if not _marketplace_url(href):
            continue
        iid = item_id(href)
        if not iid:
            continue
        price_tag = card.select_one(".poly-price__current .andes-money-amount__fraction") or card.select_one(".andes-money-amount__fraction")
        cond = card.select_one(".poly-component__item-condition")
        loc = card.select_one(".poly-component__location, .ui-search-item__location")
        attrs = {"Estado": cond.get_text(strip=True)} if cond else {}
        img = _img(card.select_one("img.poly-component__picture, img"))
        out[iid] = dict(
            source=SOURCE, external_id=iid, url=href.split("#")[0],
            title=link.get_text(" ", strip=True), price=parse_price(price_tag.get_text() if price_tag else None),
            currency="CLP", location=loc.get_text(" ", strip=True) if loc else None,
            photos=[_hi_res(img)] if img else [], attributes=attrs,
        )
    return list(out.values())


def parse_item_html(html: str, url: str, known_id: str | None = None) -> dict | None:
    iid = known_id or item_id(url)
    soup = BeautifulSoup(html, "html.parser")
    product: dict = {}
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for d in data if isinstance(data, list) else [data]:
            if isinstance(d, dict) and d.get("@type") == "Product":
                product = d
    if not iid:
        canon = soup.find("link", rel="canonical")
        iid = item_id(canon["href"]) if canon else None
        iid = iid or (product.get("sku") if re.fullmatch(r"MLC\d+", str(product.get("sku", ""))) else None)
    if not iid:
        return None

    title_tag = soup.select_one("h1.ui-pdp-title")
    title = title_tag.get_text(" ", strip=True) if title_tag else product.get("name")
    price = None
    # Priorizar el precio actual visible del bloque principal (evita leer el precio tachado o de productos relacionados).
    main_meta = soup.select_one('.ui-pdp-price__second-line meta[itemprop="price"]')
    if main_meta:
        price = parse_price(main_meta.get("content"))
    if price is None:
        frac = soup.select_one(".ui-pdp-price__second-line .andes-money-amount__fraction")
        price = parse_price(frac.get_text() if frac else None)
    if price is None:
        meta_price = soup.select_one('meta[itemprop="price"]')
        if meta_price:
            price = parse_price(meta_price.get("content"))
    if price is None and isinstance(product.get("offers"), dict):
        price = parse_price(str(product["offers"].get("price") or ""))

    photos: list[str] = []
    for img in soup.select("figure.ui-pdp-gallery__figure img, .ui-pdp-gallery img.ui-pdp-image"):
        u = _img(img)
        if u and "mlstatic" in u:
            u = _hi_res(u)
            if u not in photos:
                photos.append(u)
    if not photos:
        imgs = product.get("image")
        photos = [imgs] if isinstance(imgs, str) else list(imgs or [])

    desc_tag = soup.select_one(".ui-pdp-description__content")
    description = desc_tag.get_text("\n", strip=True) if desc_tag else product.get("description")

    attributes: dict[str, str | bool] = {}
    sub = soup.select_one(".ui-pdp-subtitle, .ui-pdp-header__subtitle")
    if sub:
        attributes["Estado"] = sub.get_text(" ", strip=True).split("|")[0].strip()
    page_msg = " ".join(el.get_text(" ", strip=True) for el in soup.select(".andes-message__text, .ui-pdp-status-message, .ui-pdp-buybox"))
    if re.search(r"publicaci[oó]n\s+(?:pausada|finalizada)|sin\s+stock", page_msg, re.I):
        attributes["Vendido"] = True
    for row in soup.select(".andes-table__row, .ui-vpp-striped-specs__table tr"):
        th, td = row.select_one("th"), row.select_one("td")
        if th and td:
            attributes[th.get_text(" ", strip=True)] = td.get_text(" ", strip=True)

    seller_tag = soup.select_one(".ui-pdp-seller__link-trigger, .ui-seller-data-header__title, .ui-pdp-seller__header__title")
    loc_tag = soup.select_one(".ui-seller-info__status-info__subtitle, .ui-vip-location__subtitle, .ui-pdp-media__text")

    canonical = soup.find("link", rel="canonical")
    canonical_url = canonical["href"] if canonical and canonical.get("href") else url
    clean_url = canonical_url.split("#")[0] if _marketplace_url(canonical_url) else url.split("#")[0]
    if not title:
        return None
    return dict(
        source=SOURCE, external_id=iid, url=clean_url, title=title, price=price, currency="CLP",
        location=loc_tag.get_text(" ", strip=True) if loc_tag else None,
        description=clean_text(description), photos=photos, attributes=attributes,
        seller=seller_tag.get_text(" ", strip=True) if seller_tag else None,
        has_detail=bool(description or len(photos) > 1),
    )


def is_item_page(url: str) -> bool:
    p = urlparse(url)
    if p.netloc.startswith("listado."):
        return False
    if parse_qs(p.query).get("wid") or p.netloc.startswith("articulo."):
        return True
    return bool(re.search(r"/(?:p/|up/)?MLCU?-?\d{6,}", p.path))


def parse_page(url: str, html: str) -> list[dict]:
    if is_item_page(url):
        item = parse_item_html(html, url)
        return [item] if item else []
    return parse_search_html(html)


# ------------------------------------------------------------------ acceso automático
BLOCK_MSG = "Mercado Libre no permite búsquedas automáticas. Entra a Búsquedas, abre Mercado Libre y navega: el Hub guarda lo que veas."


def search(query: str, *, settings: dict, deep: bool = False) -> list[dict]:
    raise SourceBlocked(BLOCK_MSG)


def fetch_details(urls: list[str], *, settings: dict, on_item=None) -> list[dict]:
    raise SourceBlocked(BLOCK_MSG)
