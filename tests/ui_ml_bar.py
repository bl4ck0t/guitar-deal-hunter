"""Barra de Mercado Libre: detecta «Siguiente» con enlace, con href vacío, apagado, oculto o sin paginador. Sin red."""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hub.ml_window import BAR_JS  # noqa: E402

URL = "https://listado.mercadolibre.cl/x/_Desde_49"
JS = BAR_JS.replace("__TEXT__", '"48 avisos."').replace("__LIST__", "true").replace("__STALE_URL__", '""').replace("__STALE_LABEL__", '""')


def pager(cls="", link='href=""'):
    return ('<ul class="andes-pagination"><li>1</li><li class="andes-pagination__button--current">2</li><li>3</li>'
            f'<li class="andes-pagination__button--next {cls}"><a {link} onclick="window.fue=1;return false">Siguiente</a></li></ul>')


CASES = [(pager(), "Página 2 de 3"), (pager(link=""), "Página 2 de 3"), (pager(link='href="/x/_Desde_97"'), "Página 2 de 3"),
         (pager(link='href="/x/_Desde_1"'), "Última página"), (pager("andes-pagination__button--disabled"), "Última página"),
         (pager(link='style="display:none"'), "Última página"), ("<p>nada</p>", "No hay más páginas")]

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    current = [""]
    page.route("**/*", lambda r: r.fulfill(body=current[0], content_type="text/html; charset=utf-8"))
    for current[0], expected in CASES:
        html = current[0]
        page.goto(URL)
        more = page.evaluate(JS)
        assert expected in page.locator("#guitar-hub-bar").inner_text(), (html, expected)
        assert more == expected.startswith("Página") == bool(page.locator("#guitar-hub-next").count()), html
        if more:
            page.click("#guitar-hub-next")
            assert page.evaluate("window.fue") == 1
    page.unroute_all(behavior="wait")
    browser.close()
print("OK barra de Mercado Libre ·", len(CASES), "casos")
