"""Facebook Marketplace.

Dos caminos:
* Automático: navegador sin sesión (Playwright) abre la búsqueda pública y luego cada
  aviso nuevo para leer descripción y fotos. Si Facebook exige login o verificación se
  detiene y lo informa; no se usan cookies ni se eluden controles.
* Captura: la extensión del Hub envía el HTML de la página que tú estás viendo
  (con tu sesión), y se interpreta con los mismos parsers.
"""
from __future__ import annotations

import asyncio
import time
import re
from datetime import datetime, timezone
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from .common import BLOCK_MARKERS, SourceBlocked, clean_text, json_at, parse_price, run_in_browser_thread

SOURCE = "facebook"
TABS = 2
ITEM_RE = re.compile(r"/marketplace/item/(\d+)")
PRICE_LINE = re.compile(r"^(?:CLP\s*\$?|\$)\s*\d[\d.,]*$")
NOISE = {"gratis", "free", "just listed", "recién publicado", "pendiente"}
SOLD_WORDS = {"vendido", "sold", "agotado"}
UNAVAILABLE_RE = re.compile(
    r"esta\s+publicaci[oó]n\s+(?:ya\s+)?no\s+est[aá]\s+disponible|"
    r"este\s+contenido\s+no\s+est[aá]\s+disponible|"
    r"this\s+listing\s+(?:isn['’]t|is\s+no\s+longer)\s+available|"
    r"this\s+content\s+isn['’]t\s+available|"
    r"listing\s+was\s+removed|"
    r"art[ií]culo\s+ya\s+no\s+est[aá]\s+disponible",
    re.I,
)


def item_url(item_id: str) -> str:
    return f"https://www.facebook.com/marketplace/item/{item_id}/"


def search_url(query: str, city: str, min_price: int | None, max_price: int | None, *, used: bool = True) -> str:
    """Sin query, la categoría de instrumentos. used=False incluye avisos sin estado o marcados como nuevos."""
    params = {"sortBy": "creation_time_descend"}
    if query:
        params.update(query=query, exact="false")
    if used and query:
        params["itemCondition"] = "used_like_new,used_good,used_fair"
    if min_price:
        params["minPrice"] = str(min_price)
    if max_price:
        params["maxPrice"] = str(max_price)
    return f"https://www.facebook.com/marketplace/{city}/{'search' if query else 'instruments'}/?" + urlencode(params)


# ------------------------------------------------------------------ parsers
def parse_card(text: str, href: str, image: str | None) -> dict | None:
    m = ITEM_RE.search(href or "")
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    price_line = next((ln for ln in lines if PRICE_LINE.match(ln)), None)
    if not m or not price_line:
        return None
    sold = any(ln.lower() in SOLD_WORDS for ln in lines)
    others = [ln for ln in lines if not PRICE_LINE.match(ln) and ln.lower() not in NOISE and ln.lower() not in SOLD_WORDS]
    if not others:
        return None
    return dict(
        source=SOURCE, external_id=m.group(1), url=item_url(m.group(1)),
        title=others[0], price=parse_price(price_line), currency="CLP",
        location=others[-1] if len(others) > 1 else None,
        photos=[image] if image else [],
        attributes={"Vendido": "sí"} if sold else {},
    )


def parse_search_html(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    out: dict[str, dict] = {}
    for a in soup.select('a[href*="/marketplace/item/"]'):
        img = a.find("img")
        card = parse_card(a.get_text("\n"), a.get("href", ""), img.get("src") if img else None)
        if card:
            out[card["external_id"]] = card
    return list(out.values())


def parse_item_html(html: str, url: str) -> dict | None:
    m = ITEM_RE.search(url)
    if not m:
        return None
    soup = BeautifulSoup(html, "html.parser")

    def meta(prop: str) -> str | None:
        tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        return tag.get("content") if tag else None

    # El bloque principal del aviso está junto a "redacted_description"; anclamos ahí la
    # lectura de JSON para no tomar datos de avisos "similares" que aparecen en la página.
    anchor = html.find('"redacted_description"')
    start = max(anchor - 3000, 0) if anchor >= 0 else 0

    title = json_at(html, "marketplace_listing_title", start) or meta("og:title")
    desc_obj = json_at(html, "redacted_description", start)
    description = desc_obj.get("text") if isinstance(desc_obj, dict) else None
    description = description or meta("og:description")

    price = None
    lp = json_at(html, "listing_price", start)
    if isinstance(lp, dict):
        price = parse_price(str(lp.get("amount") or lp.get("formatted_amount_zeros_stripped") or ""))
    if price is None and anchor >= 0:
        fp = json_at(html, "formatted_price", start)
        if isinstance(fp, dict):
            price = parse_price(fp.get("text"))

    photos: list[str] = []
    lph = json_at(html, "listing_photos")
    if isinstance(lph, list):
        for ph in lph:
            uri = (ph.get("image") or {}).get("uri") if isinstance(ph, dict) else None
            if uri:
                photos.append(uri)
    if not photos and meta("og:image"):
        photos.append(meta("og:image"))

    loc = json_at(html, "location_text", start)
    location = loc.get("text") if isinstance(loc, dict) else None

    seller = None
    s = json_at(html, "marketplace_listing_seller", start)
    if isinstance(s, dict):
        seller = s.get("name")

    posted_at = None
    ct = json_at(html, "creation_time", start)
    if isinstance(ct, (int, float)) and ct > 1e9:
        posted_at = datetime.fromtimestamp(ct, tz=timezone.utc).isoformat(timespec="seconds")

    attributes: dict[str, str] = {}
    ad = json_at(html, "attribute_data", start)
    if isinstance(ad, list):
        for a in ad:
            if isinstance(a, dict) and a.get("attribute_name") and (a.get("label") or a.get("value")):
                attributes[a["attribute_name"]] = a.get("label") or a.get("value")
    cond = json_at(html, "condition", start)
    if isinstance(cond, str) and "Estado" not in attributes:
        attributes["Estado"] = cond.replace("_", " ").lower()
    if json_at(html, "is_sold", start) is True or json_at(html, "is_hidden", start) is True:
        attributes["Vendido"] = "sí"
    elif anchor >= 0 and json_at(html, "is_live", start) is False:
        attributes["Vendido"] = "sí"

    if not title:
        # Si Facebook cargó el aviso y dice explícitamente que ya no está disponible, devolver marcador para darlo de baja.
        page_text = soup.get_text(" ", strip=True)
        if UNAVAILABLE_RE.search(page_text) or UNAVAILABLE_RE.search(html):
            return dict(
                source=SOURCE, external_id=m.group(1), url=item_url(m.group(1)),
                attributes={"Vendido": "sí"}, _gone=True,
            )
        return None
    if isinstance(title, str):
        title = re.sub(r"\s*[|·-]\s*Facebook Marketplace.*$", "", title).strip()
        if title.lower() in ("facebook", "facebook marketplace", "marketplace") and (UNAVAILABLE_RE.search(html) or anchor < 0):
            return dict(
                source=SOURCE, external_id=m.group(1), url=item_url(m.group(1)),
                attributes={"Vendido": "sí"}, _gone=True,
            )
    return dict(
        source=SOURCE, external_id=m.group(1), url=item_url(m.group(1)), title=title,
        price=price, currency="CLP", location=location, description=clean_text(description),
        photos=photos, attributes=attributes, seller=seller, posted_at=posted_at,
        has_detail=bool(description or len(photos) > 1),
    )


def parse_page(url: str, html: str) -> list[dict]:
    if ITEM_RE.search(url):
        item = parse_item_html(html, url)
        return [item] if item else []
    return parse_search_html(html)


# ------------------------------------------------------------------ navegador
async def _with_page(headless: bool, work):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        try:
            ctx = await browser.new_context(locale="es-CL", viewport={"width": 1280, "height": 1000})
            page = await ctx.new_page()
            return await work(page)
        finally:
            await browser.close()


async def _dismiss_login_modal(page) -> None:
    # Facebook muestra un diálogo "Inicia sesión" que tapa la página: lo cerramos (botón Cerrar).
    for label in ("Cerrar", "Close"):
        btn = page.locator(f'div[role="dialog"] [aria-label="{label}"]').first
        if await btn.count():
            try:
                await btn.click(timeout=1500)
            except Exception:
                pass
            return


PAGE_CAP = 45  # sin sesión, Facebook corta cada búsqueda cerca de los 48 avisos
# Tramos para llegar más atrás cuando se alcanza ese tope. Juntos cubren todos los precios: no dejan nada fuera.
PRICE_BANDS = [(None, 150_000), (150_000, 350_000), (350_000, 600_000), (600_000, 1_000_000), (1_000_000, 1_800_000), (1_800_000, None)]


def search(query: str, *, settings: dict, deep: bool = False, is_known=None) -> list[dict]:
    """Avisos más nuevos, de cualquier precio. Con deep, si se llega al tope se recorre también tramo por tramo.
    Con is_known (True guardado, False guitarra nueva, None da lo mismo) es una pasada rápida: los avisos vienen
    del más nuevo al más antiguo, así que se detiene en la primera pantalla que solo trae conocidos."""
    city = settings.get("fb_city") or "santiago"

    async def work(page):
        found = await _read_results(page, search_url(query, city, None, None, used=not is_known), is_known=is_known)
        if not found or is_known:
            return list(found.values())
        if len(found) < PAGE_CAP:  # hay espacio: sumar los que no indican estado, que el filtro de usados esconde
            urls = [search_url(query, city, None, None, used=False)]
        else:
            urls = [search_url(query, city, *band) for band in PRICE_BANDS] if deep else []
        await _read_all(page, urls, found)
        return list(found.values())

    return run_in_browser_thread(lambda: _with_page(settings.get("headless", True), work))


def recent(*, settings: dict, is_known=None) -> list[dict]:
    """Lo último de la categoría de instrumentos, con cualquier título: atrapa lo que las búsquedas por nombre no devuelven.
    Los tramos parten donde hay guitarras de interés; el primero, sin precio, trae lo recién publicado."""
    city = settings.get("fb_city") or "santiago"

    async def work(page):
        found: dict[str, dict] = {}
        bands = [(None, None)] + [b for b in PRICE_BANDS if (b[0] or 0) >= 350_000]
        await _read_all(page, [search_url("", city, *b) for b in bands], found, is_known)
        return list(found.values())

    return run_in_browser_thread(lambda: _with_page(settings.get("headless", True), work))


async def _read_all(page, urls: list[str], found: dict[str, dict], is_known=None) -> None:
    queue = list(urls)

    async def tab(p):
        while queue:
            url = queue.pop(0)
            try:
                found.update(await _read_results(p, url, is_known=is_known))
            except SourceBlocked:
                raise
            except Exception:  # un tramo que no carga no bota lo demás
                continue

    pages = [page] + [await page.context.new_page() for _ in range(min(TABS, len(urls)) - 1)]
    await asyncio.gather(*(tab(p) for p in pages))


async def _read_results(page, url: str, scrolls: int = 4, is_known=None) -> dict[str, dict]:
    await page.goto(url, wait_until="domcontentloaded", timeout=40000)
    seen: dict[str, dict] = {}
    for i in range(scrolls):
        await page.wait_for_timeout(1600)
        if any(mk in page.url for mk in BLOCK_MARKERS):
            raise SourceBlocked("Facebook pidió iniciar sesión para esta búsqueda. Usa la extensión del Hub desde tu navegador.")
        await _dismiss_login_modal(page)
        html = await page.content()
        cards = parse_search_html(html)
        status = {is_known(c) for c in cards if c["external_id"] not in seen} if is_known else set()
        seen.update((c["external_id"], c) for c in cards)
        if True in status and False not in status:
            break
        # Si en el primer scroll no hay tarjetas pero Facebook sí cargó Marketplace sin login-wall, probablemente hay 0 resultados reales.
        if i == 0 and not seen:
            low = html.lower()
            if "marketplace" not in low and ("iniciar sesión" in low or "log in" in low):
                raise SourceBlocked("Facebook pidió iniciar sesión para ver Marketplace.")
        if i >= 1 and not seen:
            break
        await page.mouse.wheel(0, 2200)
    return seen


def _is_deleted_login_redirect(current_url: str, item_id: str) -> bool:
    """Facebook redirige avisos borrados a /login/?next=%2Fmarketplace%2F (quitando /item/<id>),
    mientras otros avisos públicos siguen cargando normal en la misma sesión."""
    low = (current_url or "").lower()
    if "/login" not in low:
        return False
    return ("next=%2fmarketplace" in low or "next=/marketplace" in low) and item_id not in low


def fetch_details(urls: list[str], *, settings: dict, on_item=None) -> list[dict]:
    queue, out = list(urls), []
    suspect_deleted: list[str] = []
    consec_blocks = [0]
    aborted = [False]

    async def tab(page):
        while queue and not aborted[0]:
            u = queue.pop(0)
            m = ITEM_RE.search(u)
            iid = m.group(1) if m else ""
            try:
                await page.goto(u, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(1200)
                cur = page.url
                if any(mk in cur for mk in BLOCK_MARKERS):
                    if iid and _is_deleted_login_redirect(cur, iid):
                        suspect_deleted.append(iid)
                    consec_blocks[0] += 1
                    if consec_blocks[0] >= 5:
                        aborted[0] = True
                        raise SourceBlocked("Facebook pidió iniciar sesión para ver el detalle de los avisos.")
                    continue
                consec_blocks[0] = 0
                await _dismiss_login_modal(page)
                html = await page.content()
                # Si Facebook redirigió fuera de /marketplace/item/<id> al inicio de Marketplace (sin pedir login), el aviso ya no existe.
                if iid and f"/marketplace/item/{iid}" not in cur and "/marketplace" in cur:
                    item = dict(source=SOURCE, external_id=iid, url=item_url(iid), attributes={"Vendido": "sí"}, _gone=True)
                else:
                    item = parse_item_html(html, u)
                if item:
                    out.append(item)
                    if on_item:
                        on_item(item)
            except SourceBlocked:
                raise
            except Exception:  # un aviso roto no detiene el resto
                continue

    async def work(page):
        # 2 pestañas a la vez: rápido y sin disparar límites de Facebook.
        pages = [page] + [await page.context.new_page() for _ in range(min(TABS, len(urls)) - 1)]
        results = await asyncio.gather(*(tab(p) for p in pages), return_exceptions=True)
        # Solo confirmamos como borrados los redirects a /login/?next=%2Fmarketplace%2F si en esta misma sesión
        # al menos otro aviso sí cargó normal (prueba de que NO hubo bloqueo global de sesión).
        if out and suspect_deleted:
            for iid in dict.fromkeys(suspect_deleted):
                gone = dict(source=SOURCE, external_id=iid, url=item_url(iid), attributes={"Vendido": "sí"}, _gone=True)
                out.append(gone)
                if on_item:
                    on_item(gone)
        elif not out:
            for r in results:
                if isinstance(r, SourceBlocked):
                    raise r
            if suspect_deleted:
                raise SourceBlocked("Facebook pidió iniciar sesión para ver el detalle de los avisos.")
        return out

    return run_in_browser_thread(lambda: _with_page(settings.get("headless", True), work))
