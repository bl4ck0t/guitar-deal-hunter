"""Pruebas de interfaz con Chromium sin ventanas y respuestas en memoria, sin servidor ni perfiles reales."""
import sys
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "hub" / "static"
if __name__ == "__main__" and len(sys.argv) == 2:
    STATIC = Path(sys.argv[1]).resolve(strict=True)
ORIGIN = "https://guitar-hub.invalid"
LISTING = {
    "id": "fb-1", "source": "facebook", "title": "Ibanez RG5170B", "brand": "Ibanez",
    "ai_score": 86, "price": 900000, "kind": "guitarra", "first_seen": "2025-02-02",
    "photos": ["front", "back"], "ai": {"verdict": "buena", "fair_price_clp": 1100000, "analysis": "Prueba"},
    "description": "De prueba", "attributes": {}, "url": "#",
}
TRADE = {**LISTING, "id": "p-1", "source": "permuta", "external_id": "1", "title": "Aristides 080S",
         "brand": "Aristides", "ai_score": 94, "price": 1050000}


def exercise(browser, width, height):
    mobile = min(width, height) < 720
    ctx = browser.new_context(viewport={"width": width, "height": height}, has_touch=mobile,
                              is_mobile=mobile, service_workers="block", offline=True)
    page = ctx.new_page()
    page.set_default_timeout(4000)
    errors, revalidated, outside = [], set(), []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    # La URL de origen solo permite probar módulos e IndexedDB en un contexto seguro.
    api = {
        "/api/auth/me": {"authenticated": True, "cloud": mobile},
        "/api/app": {"desktop": not mobile, "cloud": mobile, "international_enabled": False,
                     "cloud_db": {"enabled": True, "ok": True}},
        "/api/app/apk/info": {}, "/api/provider-balances": {}, "/api/settings": {"budget_max_clp": 1200000},
        "/api/stats": {"total": 2, "ranked": 2, "deals": 1, "favorites": 0, "dropped": 0, "discarded": 0},
        "/api/listings": [LISTING, TRADE], "/api/listings/fb-1": LISTING, "/api/listings/p-1": TRADE,
        "/api/job": {"current": None, "history": []},
        "/api/trades": [{"id": 1, "title": "Mi permuta", "status": "lista"}],
        "/api/trades/1": {"id": 1, "messages": [{"role": "usuario", "fotos": ["a.jpg", "b.jpg"], "text": "(fotos)"}]},
        "/api/setup": {"guitars": [{"id": "rg", "marca": "Ibanez", "modelo": "RG5170B",
                                    "fotos_propias": ["a.jpg", "b.jpg"], "estado": 8}], "roles": []},
    }
    failing = set()

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if not req.url.startswith(ORIGIN + "/") or req.method != "GET":
            outside.append((req.method, path))
            return route.abort()
        if path in failing:
            return route.abort()
        if path == "/":
            return route.fulfill(path=STATIC / "index.html", content_type="text/html; charset=utf-8")
        if path.startswith("/static/") or path == "/manifest.webmanifest":
            asset = STATIC / Path(path).name
            return route.fulfill(path=asset)
        if path == "/img" or "/foto/" in path or "/fotos/" in path:
            svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080"><rect width="100%" height="100%" fill="#567"/></svg>'
            return route.fulfill(body=svg, content_type="image/svg+xml")
        if path in api:
            tag = 'W/"test-' + path + '"'
            if req.headers.get("if-none-match") == tag:
                revalidated.add(path)
                return route.fulfill(status=304, headers={"ETag": tag})
            return route.fulfill(json=api[path], headers={"ETag": tag})
        outside.append((req.method, path))
        return route.abort()

    ctx.route("**/*", serve)
    # Eventos sintéticos dentro del documento de prueba, sin ratón ni teclado del PC.
    def activate(selector):
        page.wait_for_function("s => !!document.querySelector(s)", arg=selector)
        page.evaluate("s => document.querySelector(s).click()", selector)

    def key(value):
        page.evaluate("""key => document.activeElement.dispatchEvent(
            new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}))""", value)

    def check_width():
        overflow = page.evaluate("document.documentElement.scrollWidth - innerWidth")
        assert overflow <= 1, (width, overflow)

    def wait_for(selector):
        page.locator(selector).first.wait_for(state="visible")

    try:
        page.goto(ORIGIN)
        wait_for("#grid .card")
        assert page.locator("#grid .card").count() == 2
        assert page.locator("#podium .pod").first.get_attribute("data-id") == "p-1"
        assert page.locator(".tab[data-view=international]").is_hidden()
        check_width()
        page.evaluate("document.querySelector('[data-tab=para_mi]').focus()")
        key("End")
        assert page.evaluate("document.activeElement.dataset.tab") == "todas"
        assert page.locator("#rank-tabs [aria-selected=true]").count() == 1
        key("Home")
        key("ArrowRight")
        assert page.evaluate("document.activeElement.dataset.tab") == "gangas"
        assert page.locator("#grid .card").count() == 1
        assert page.locator("[data-tab=gangas] b").inner_text() == "1"
        activate("#grid .card")
        wait_for("#modal .gal-zoom-btn")
        activate("#modal [data-mtab=notas]")
        page.evaluate("""() => {
            const input = document.querySelector('#notes');
            input.value = 'Borrador de prueba';
            input.dispatchEvent(new Event('input', { bubbles: true }));
        }""")
        activate("#modal .gal-zoom-btn")
        page.wait_for_function("document.querySelector('#lb-res').textContent === '1920 × 1080'")
        check_width()
        assert page.evaluate("document.querySelector('#lb-stage').scrollWidth <= innerWidth")
        page.evaluate("""() => {
          const target = document.querySelector('#lb-img');
          window.finger = (type, id, x, y = innerHeight / 2) =>
            target.dispatchEvent(new PointerEvent('pointer'+type, { pointerId:id, clientX:x, clientY:y,
              pointerType:'touch', bubbles:true, button:0 }));
          finger('down',1,120); finger('down',2,220); finger('move',2,340);
          finger('up',2,340); finger('up',1,120);
        }""")
        assert page.locator("#lb-count").inner_text() == "1 / 2"
        assert page.locator("#lb-zoom-btn").get_attribute("aria-pressed") == "true"
        page.evaluate("finger('down',1,305);finger('move',1,105);finger('up',1,105)")
        assert page.locator("#lb-count").inner_text() == "1 / 2"
        activate("#lb-zoom-btn")
        page.evaluate("finger('down',1,305);finger('up',1,105)")
        assert page.locator("#lb-count").inner_text() == "2 / 2"
        key("ArrowLeft")
        assert page.locator("#lb-count").inner_text() == "1 / 2"
        key("Escape")
        assert page.locator("#lightbox").is_hidden() and page.locator("#modal").is_visible()
        assert page.locator("#notes").input_value() == "Borrador de prueba"
        activate("#modal [data-mtab=resumen]")
        activate("#modal [data-mtab=notas]")
        assert page.locator("#notes").input_value() == "Borrador de prueba"
        activate("#modal [data-close]")
        activate("[data-tab=para_mi]")
        activate("#grid [data-id=p-1]")
        activate("#modal [data-mtab=notas]")
        assert page.locator("#notes").input_value() == ""
        activate("#modal [data-mtab=resumen]")
        activate("#modal [data-act=trade]")
        wait_for(".msg-photos a")
        activate(".msg-photos a")
        wait_for("#lb-img")
        key("Escape")
        activate(".tab[data-view=setup]")
        wait_for("#setup-grid [data-gid]")
        activate("#setup-grid [data-gid]")
        activate("#setup-modal .gal-zoom-btn")
        wait_for("#lb-img")
        key("Escape")
        assert page.locator("#setup-modal").is_visible()
        check_width()
        page.reload()
        wait_for("#grid .card")
        page.wait_for_function("performance.getEntriesByType('resource').some(x => x.name.includes('/api/listings?'))")
        assert "/api/listings" in revalidated, revalidated
        failing.update(("/api/listings", "/api/auth/me", "/api/stats", "/api/app", "/api/settings"))
        page.reload()
        wait_for("#deals-freshness")
        page.wait_for_function("document.querySelector('#deals-freshness').textContent.includes('guardados')")
        assert page.locator("#grid .card").count() == 2
        assert "guardados" in page.locator("#deals-freshness").inner_text()
        failing.clear()
        page.evaluate("window.dispatchEvent(new Event('online'))")
        page.locator("#deals-freshness").wait_for(state="hidden")
        assert not errors and not outside, (errors, outside)
        print(f"OK {width}x{height} · ranking, ofertas, permutas, setup, gestos, teclado, IndexedDB/304, sin red y reconexión")
    except Exception:
        print(width, "errores", errors, "rutas inesperadas", outside)
        print(page.evaluate("""() => [document.querySelector('.view:not(.hidden)')?.id,
              document.querySelector('#trade-list').textContent.slice(0,80),
              document.querySelector('#trade-chat').textContent.slice(0,80),
              performance.getEntriesByType('resource').map(x=>x.name.split('/api/')[1]).filter(Boolean)]"""))
        raise
    finally:
        ctx.close()


if __name__ == "__main__":
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=[
            "--disable-background-networking", "--disable-component-update", "--disable-sync",
            "--host-resolver-rules=MAP * ~NOTFOUND", "--no-first-run",
        ])
        try:
            for size in [(1440, 900), (390, 844), (844, 390), (320, 640)]:
                exercise(browser, *size)
        finally:
            browser.close()
