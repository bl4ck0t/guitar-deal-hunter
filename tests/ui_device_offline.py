"""Pruebas de interfaz con Chromium sin ventanas y respuestas en memoria, sin servidor ni perfiles reales."""
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "hub" / "static"
if __name__ == "__main__" and len(sys.argv) == 2:
    STATIC = Path(sys.argv[1]).resolve(strict=True)
ORIGIN = "https://guitar-hub.invalid"
SHOTS = os.environ.get("GUITAR_HUB_SHOTS")  # carpeta opcional para mirar las capturas
LISTING = {
    "id": "fb-1", "source": "facebook", "title": "Ibanez RG5170B", "brand": "Ibanez",
    "ai_score": 86, "price": 900000, "kind": "guitarra", "first_seen": "2025-02-02",
    "photos": ["front", "back"], "ai": {"verdict": "buena", "fair_price_clp": 1100000, "analysis": "Prueba", "headline": "Superstrat japonesa.", "level": {"sirve": "Para tu rol «Tocatas».", "niv": 8, "cal": 9}, "mejora": {"base": 8.5, "queda": 9, "costo": 300000, "seguro": 3, "que": "Fishman Fluence", "trae": "V7 y V8 de fábrica", "etapas": [{"queda": 9.3, "costo": 700000}, {"queda": 9.6, "costo": 1100000}], "extra": "Clavijas Gotoh y cejuela TUSQ"}},
    "description": "De prueba", "attributes": {}, "url": "#",
    "scout": {"priority": 50, "bargain": True, "reason": "Precio bajo y pistas en el aviso. Confirma el modelo."},
}
TRADE = {**LISTING, "id": "p-1", "source": "permuta", "external_id": "1", "title": "Aristides 080S",
         "brand": "Aristides", "ai_score": 94, "price": 1050000, "scout": None}
MORE = [{**LISTING, "id": f"fb-{n}", "title": f"Ibanez RG{n}", "ai_score": score, "price": price, "scout": None,
         "ai": {"verdict": verdict, "fair_price_clp": 1000000}}
        for n, score, price, verdict in [(2, 80, 1000000, "precio_justo"), (3, 75, 1200000, "cara"), (4, 70, 700000, "ganga"), (5, 65, 950000, "buena")]]
ROWS = [LISTING, TRADE, *MORE]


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
        "/api/listings": ROWS, **{f"/api/listings/{l['id']}": l for l in ROWS},
        "/api/job": {"current": None, "history": []},
        "/api/trades": [{"id": 1, "title": "Mi permuta", "status": "lista"}],
        "/api/trades/1": {"id": 1, "messages": [{"role": "usuario", "fotos": ["a.jpg", "b.jpg"], "text": "(fotos)"}]},
        "/api/setup": {"guitars": [{"id": "rg", "marca": "Ibanez", "modelo": "RG5170B",
                                    "fotos_propias": ["a.jpg", "b.jpg"], "estado": 8}], "roles": []},
    }
    failing, stuck, waiting = set(), set(), []
    saved_settings, requests = [], []
    if mobile:
        api["/api/job"]["mobile"] = {"online": False, "job": None}
    api["/api/listings"] = [{**r, "sin_ver": "2025-01-01"} if r["id"] == "fb-1" else r for r in ROWS]
    api["/api/listings"] += [{"id": f"hw-{i}", "source": "facebook", "title": t, "price": 150000, "kind": "hardware", "photos": [], "url": "https://x.test", "first_seen": f"2025-01-0{i}T00:00:00+00:00", "ai": None, "ai_score": None}
                             for i, t in ((1, "Floyd Rose original"), (2, "Cápsulas EMG 81/85"))]
    api["/api/app"].update(ai_bridge_online=mobile, cloud_configured=True)
    api["/api/settings"].update(llm_provider="google_hybrid", prefer_claude_via_google=True,
                                buyer_profile="", trade_max_clp=3340000, autopilot=True)
    api["/api/models"] = {}
    api["/api/catalog"] = {"modo": "opus", "estado": "pausa", "nombre": "Catálogo pesado · Opus 5.6", "total": 12, "meta": 9, "puntuadas": 7, "a_fondo": 2, "importantes_total": 3, "importantes_listas": 1, "vuelve": 1798707600, "motivo": "Se acabó la cuota."}
    api["/api/market-study"] = {}
    api["/api/analysis-status"] = {"per_day": 12, "used": 3, "left": 9, "why": "", "paused": False, "pending": 40,
                                   "looks": {"per_day": 48, "used": 24, "left": 24, "why": "", "paused": False, "pending": 79},
                                   "coverage": {"total": 1533, "ranked": 1479, "read": 1200, "looked": 84, "deep": 80, "unread_ml": 5},
                                   "next": [{"id": "fb-1", "title": "Primera <en> la cola", "why": "recién publicada"}],
                                   "use": [{"task": "verify", "calls": 5, "calls_today": 2, "tokens_in": 40000, "tokens_out": 1500, "tokens_today": 9000}]}
    api["/api/ai/status"] = {"connected": True, "message": "Google simulado"}
    api["/api/provider-balances"] = {
        "gemini": {"provider": "Google Gemini", "status": "ok",
                   "windows": [{"label": "5 horas", "remaining_percent": 74}]},
        "claude_google": {"provider": "Claude vía Google", "status": "ok",
                          "windows": [{"label": "Semana", "remaining_percent": 23}]},
        "chatgpt": {"provider": "ChatGPT · Codex", "status": "unavailable", "message": "Sin datos recientes."},
    }

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if req.url == ORIGIN + "/api/settings" and req.method == "PUT":
            saved_settings.append(req.post_data_json)
            api[path].update(req.post_data_json)
            return route.fulfill(json=api[path])
        if mobile and req.url == ORIGIN + "/api/mobile/request" and req.method == "POST":
            kind = req.post_data_json["kind"]
            requests.append(kind)
            api["/api/job"]["mobile"] = {"online": True, "job": {
                "id": "1", "kind": "refresh", "status": "cancelled" if kind == "cancel" else "queued"}}
            return route.fulfill(json=api["/api/job"]["mobile"])
        if not req.url.startswith(ORIGIN + "/") or req.method != "GET":
            outside.append((req.method, path))
            return route.abort()
        if path in stuck:
            waiting.append(route)  # servidor dormido: no contesta
            return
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

    def check_providers():
        def select_mode(mode):
            page.evaluate("""mode => {
              const select = document.querySelector('[name=llm_provider]');
              select.value = mode;
              select.dispatchEvent(new Event('change', {bubbles: true}));
            }""", mode)

        def save():
            with page.expect_response(lambda r: r.url == ORIGIN + "/api/settings" and r.request.method == "PUT"):
                activate("#settings-form [type=submit]")
            wait_for("#settings-form [type=submit]:enabled")
            return saved_settings[-1]

        def check_progress():
            wait_for("#deep-progress #deep-bar[aria-valuenow='22']")
            assert page.locator("#deep-title").inner_text() == "Análisis a fondo: 2 de 9 (22%)" and "Importantes: 1 de 3" in page.locator("#deep-detail").inner_text()
            if SHOTS:
                page.locator("#deep-panel").screenshot(path=f"{SHOTS}/ajustes-{width}.png")

        activate(".tab[data-view=settings]")
        wait_for("#settings-form [type=submit]:enabled")
        check_width()
        bridge = page.locator("[name=cloud_ai_bridge]")
        mobile_search = page.locator("[name=mobile_refresh_enabled]")
        if mobile:
            assert bridge.is_hidden() and mobile_search.is_hidden()
            assert page.locator("[name=llm_provider]").is_hidden()
            assert page.locator("#balance-panel").is_hidden() and page.locator("#deep-status").inner_text() == ""
            check_progress()
            page.wait_for_function("document.querySelector('#ai-conn-desc').textContent.includes('IA del PC disponible')")
            data = save()
            assert not {"chatgpt_enabled", "claude_enabled", "llm_provider", "mobile_refresh_enabled", "cloud_ai_bridge",
                        "cloud_url", "cloud_sync_token"}.intersection(data)
            return
        check_progress()
        wait_for("#provider-balances [role=progressbar]")
        wait_for("#deep-status [aria-valuenow='25']")
        wait_for("#deep-status [aria-valuenow='50']")
        deep = page.locator("#deep-status").inner_text()
        for said in ("3 de 12", "40 en espera", "24 de 48", "79 en espera", "1.533", "Primera <en> la cola"):
            assert said in deep, (said, deep)
        assert bridge.is_disabled() and not bridge.is_checked() and not mobile_search.is_checked()
        assert "Sin datos recientes." in page.locator("#provider-balances").inner_text()
        assert page.locator("#provider-balances [role=progressbar]").count() == 2
        select_mode("smart")
        assert bridge.is_enabled() and not bridge.is_checked()
        activate("[name=cloud_ai_bridge]")
        activate("[name=mobile_refresh_enabled]")
        api["/api/provider-balances"]["chatgpt"] = {
            "provider": "ChatGPT · Codex", "status": "ok", "updated_at": "2026-01-01T12:00:00Z",
            "windows": [{"label": "5 horas", "remaining_percent": 61}, {"label": "Semana", "remaining_percent": None}],
        }
        data = save()
        assert data["llm_provider"] == "smart" and data["chatgpt_enabled"] is True and data["claude_enabled"] is False
        assert page.locator("#agent-plan").is_visible()
        assert data["trade_max_clp"] == 3340000
        assert data["cloud_ai_bridge"] is True and data["mobile_refresh_enabled"] is True
        wait_for("#provider-balances [aria-valuenow='61']")
        assert page.locator("#provider-balances [role=progressbar]").count() == 3
        assert "39% usado" in page.locator("#provider-balances .balance-window").first.get_attribute("title")
        assert page.locator("#top-ai-label").text_content() == "ChatGPT 61%"
        select_mode("google")
        assert bridge.is_disabled() and not bridge.is_checked()
        data = save()
        assert data["chatgpt_enabled"] is False and data["claude_enabled"] is False and data["cloud_ai_bridge"] is False
        assert data["mobile_refresh_enabled"] is True

    def check_frame():
        """Ventana de Windows sin barra de título: los botones de la app no se montan sobre nada y mandan la orden correcta."""
        assert not page.locator("#win-controls").is_visible(), "los botones de ventana solo van en la app de Windows"
        page.add_init_script("""window.ghFrame = true; window.acts = [];
            window.pywebview = {api: {window_action: a => window.acts.push(a)}};""")
        page.reload()
        for w, h in [(1346, 860), (1310, 860), (1060, 700), (886, 600), (700, 480)]:
            page.set_viewport_size({"width": w, "height": h})
            wait_for("#grid .card")
            assert "Superstrat japonesa. Para tu rol «Tocatas»." in page.locator("#podium").inner_text()
            check_width()
            page.evaluate("document.querySelector('#btn-cloud-sync').classList.remove('hidden')")
            covered = page.evaluate("""() => {
                const box = document.querySelector('#win-controls').getBoundingClientRect();
                return [...document.querySelectorAll('.topbar *')].filter(el => {
                    const r = el.getBoundingClientRect();
                    return r.width && r.height && el.checkVisibility() && r.right > box.left && r.top < box.bottom && r.bottom > box.top;
                }).map(el => el.id || el.className); }""")
            assert not covered, (w, covered)
            assert page.evaluate("document.querySelector('.topbar').scrollWidth <= innerWidth"), (w, "el encabezado no cabe")
            assert page.evaluate("getComputedStyle(document.querySelector('.topbar')).getPropertyValue('app-region')") in ("drag", "")
            activate("#grid .card")
            wait_for("#modal:not(.hidden) .modal-close")
            top = page.evaluate("""() => ['.modal-card', '#win-controls'].map(s => document.querySelector(s).getBoundingClientRect())
                .map(r => [r.top, r.bottom])""")
            assert top[0][0] >= top[1][1] and top[0][1] <= h, (w, top)
            if SHOTS:
                page.screenshot(path=f"{SHOTS}/marco-{w}-ficha.png")
            activate("#modal .modal-close")
            if SHOTS:
                page.screenshot(path=f"{SHOTS}/marco-{w}.png")
        # En Chromium de prueba la página ocupa toda la pantalla: el botón del medio tiene que ofrecer restaurar.
        assert page.get_attribute("#win-controls button:nth-child(2)", "aria-label") == "Restaurar"
        for n in (1, 2, 3):
            activate(f"#win-controls button:nth-child({n})")
        assert page.evaluate("window.acts") == ["minimize", "restore", "close"]

    def check_mobile_search():
        panel = page.locator("#mobile-radar")
        if not mobile:
            assert panel.is_hidden()
            return
        wait_for("#mobile-radar")
        assert "Abre la versión actualizada" in page.locator("#pc-status").inner_text()
        activate("[data-mobile=refresh]")
        page.wait_for_function("document.querySelector('#pc-status').textContent.includes('en cola')")
        assert page.locator("[data-mobile=recheck]").is_disabled()
        activate("[data-mobile=cancel]")
        page.wait_for_function("!document.querySelector('[data-mobile=recheck]').disabled")
        assert requests == ["refresh", "cancel"]
        check_width()

    def choose(key):
        page.select_option("#rank-more", key)
        assert page.locator("#rank-tabs .on").count() == 0 and page.input_value("#rank-more") == key

    def check_catalog():
        """El nivel va en cada tarjeta, y el botón de catálogo solo está en el PC."""
        assert page.locator("[data-id=fb-1] .level-chip").first.inner_text() == "Nivel 8"
        assert page.locator("#catalog").is_visible() == (not mobile)
        assert page.locator("#view-deals #deep-progress").count() == 0 and "fondo" not in page.locator("#stats").inner_text()  # el progreso va en Ajustes
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/progreso-{width}.png")
        if not mobile:
            activate("#catalog > summary")
            page.wait_for_function("document.querySelector('#catalog-status').textContent.includes('2 de 9 a fondo.')")
            assert page.locator("#catalog [data-catalog=parar]").is_visible()
            assert page.locator("#catalog [data-catalog=corrido]").is_visible() and page.locator("#catalog [data-catalog=pausado]").is_hidden()
            if SHOTS:
                page.screenshot(path=f"{SHOTS}/catalogo.png")
            activate("#catalog > summary")

    def check_scout():
        choose("descubrir")
        assert page.locator("#grid .card").count() == 1 and page.locator("#scout-run").is_visible()
        assert "Confirma el modelo" in page.locator("#grid .scout-badge").text_content()
        check_width()
        activate("[data-tab=para_mi]")

    def shown():
        return page.evaluate("[...document.querySelectorAll('#podium-wrap:not(.hidden) .pod, #grid .card')].map(x => x.dataset.id)")

    def check_prices():
        """El filtro por juicio de precio: uno o varios a la vez, con su cuenta, sobre la pestaña en que estés."""
        def n(key):
            return page.locator(f"[data-price={key}] b").inner_text()
        assert [n(k) for k in ("ganga", "muy_buena", "buena", "precio_justo", "cara")] == ["1", "0", "3", "1", "1"]
        assert page.locator("[data-price=muy_buena]").is_disabled()
        activate("[data-price=ganga]")
        assert shown() == ["fb-4"] and page.locator("[data-price=ganga]").get_attribute("aria-pressed") == "true"
        assert "(1)" in page.locator("#rank-more option[value=todas]").text_content(), "las pestañas cuentan con el filtro puesto"
        activate("[data-price=cara]")
        assert shown() == ["fb-3", "fb-4"], "se suman, en el mismo orden de siempre"
        assert n("buena") == "3", "el número de cada precio no depende de los otros precios marcados"
        check_width()
        choose("permuta")
        assert not shown() and "Ninguna con ese precio" in page.locator("#empty").inner_text()
        activate("#empty [data-price]")
        assert shown() == ["p-1"]
        activate("[data-tab=para_mi]")
        activate("[data-price=cara]")
        activate("#price-chips .price-clear")
        assert len(shown()) == len(ROWS) and page.locator("#price-chips .on").count() == 0

    try:
        page.goto(ORIGIN)
        wait_for("#grid .card")
        if mobile:
            assert page.locator("#btn-ml-top").is_hidden()
        else:
            wait_for("#btn-ml-top")  # aparece al abrir, sin tener que cambiar de pestaña
        # Un solo orden: las tres primeras arriba y la lista sigue desde la cuarta, sin repetir.
        assert shown() == ["p-1", "fb-1", "fb-2", "fb-3", "fb-4", "fb-5"], shown()
        assert page.locator("#podium .pod").count() == 3
        assert page.locator("#podium .price-abbr:has-text('Sin confirmar hace')").count() == 1
        assert page.locator(".tab[data-view=international]").is_hidden()
        check_width()
        check_mobile_search()
        check_catalog()
        check_scout()
        check_prices()
        page.evaluate("document.querySelector('[data-tab=para_mi]').focus()")
        key("End")
        assert page.evaluate("document.activeElement.dataset.tab") == "hardware"
        assert page.locator("#rank-tabs button").count() == 4
        assert page.locator("#rank-tabs [aria-selected=true]").count() == 1
        activate("[data-tab=hardware]")
        assert page.locator("#grid .card").count() == 2 and page.locator("#podium-wrap").is_hidden()
        chips = page.locator("#grid .card .level-chip").all_text_contents()
        assert chips == ["Pastillas", "Floyd"], chips
        assert page.locator("#grid .ring").count() == 0 and page.locator("#price-chips").is_hidden()
        if SHOTS:
            page.wait_for_timeout(400)
            page.screenshot(path=f"{SHOTS}/hardware-{width}.png", full_page=True)
        choose("todas")
        assert "Cápsulas EMG" not in page.locator("#view-deals").inner_text()  # no se mezclan con las guitarras
        choose("calidad")
        if SHOTS:
            page.wait_for_timeout(400)
            page.screenshot(path=f"{SHOTS}/tabs-{width}.png")
        assert shown() == ["fb-1"] and "Nivel 8 · lo normal es 6" in page.locator("#podium .pod").inner_text()
        check_width()
        activate("[data-tab=mejorables]")
        assert page.input_value("#rank-more") == ""
        assert shown() == ["fb-1"] and "Ponle: Fishman Fluence" in page.locator("#podium .pod").inner_text()
        assert "$" not in page.locator("#podium .up-steps").inner_text()  # el costo va adentro
        if SHOTS:
            page.locator("#podium").screenshot(path=f"{SHOTS}/upgrades-{width}.png")
            page.evaluate("document.querySelector('#podium .pod').click()")
            wait_for("#modal:not(.hidden) .deal-box")
            page.evaluate("[...document.querySelectorAll('#modal .deal-box')].at(-1).scrollIntoView()")
            page.screenshot(path=f"{SHOTS}/upgrades-{width}-ficha.png")
            key("Escape")
        assert page.locator("#podium .up-steps div").count() == 3 and "Máximo" in page.locator("#podium .up-steps").inner_text()
        check_width()
        page.evaluate("document.querySelector('[data-tab=mejorables]').focus()")
        key("ArrowLeft")
        assert page.evaluate("document.activeElement.dataset.tab") == "gangas"
        assert "lo normal es" not in page.locator("#podium").inner_text()
        assert shown() == ["fb-4", "fb-1"]
        assert page.locator("[data-tab=gangas] b").inner_text() == "2"
        activate("#podium .pod")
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
        activate("#podium [data-id=p-1]")
        activate("#modal [data-mtab=notas]")
        assert page.locator("#notes").input_value() == ""
        activate("#modal [data-mtab=resumen]")
        activate("#modal .discard > summary")
        box = page.locator("#modal .discard .action-menu").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, box
        activate("#modal .discard > summary")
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
        activate("#setup-modal [data-smact=sell]")
        assert not page.locator("#sell-got").is_visible()
        activate("#sell-parte")
        assert page.locator("#sell-got").is_visible()
        page.locator("#setup-sell-form [name=monto]").fill("650000")
        assert page.locator("#setup-sell-form [name=monto]").input_value() == "$650.000"
        check_width()
        page.reload()
        wait_for("#grid .card")
        page.wait_for_function("performance.getEntriesByType('resource').some(x => x.name.includes('/api/listings?'))")
        assert "/api/listings" in revalidated, revalidated
        failing.update(("/api/listings", "/api/auth/me", "/api/stats", "/api/app", "/api/settings"))
        page.reload()
        wait_for("#deals-freshness")
        page.wait_for_function("document.querySelector('#deals-freshness').textContent.includes('guardados')")
        assert len(shown()) == len(ROWS)
        assert "guardados" in page.locator("#deals-freshness").inner_text()
        failing.clear()
        page.evaluate("window.dispatchEvent(new Event('online'))")
        page.locator("#deals-freshness").wait_for(state="hidden")
        # Una pestaña que espera sus datos lo dice, y si no llegan también: vacía parecería pegada.
        api["/api/searches"] = []
        stuck.add("/api/searches")
        activate('.tabs [data-view="searches"]')
        wait_for("#view-searches .view-note:has-text('Cargando')")
        stuck.clear()
        waiting.pop().abort()
        wait_for("#view-searches .view-note:has-text('No se pudo cargar')")
        activate('.tabs [data-view="searches"]')
        page.locator("#view-searches .view-note").wait_for(state="hidden")
        activate('.tabs [data-view="local"]')
        # Servidor dormido: los avisos guardados aparecen igual, y si la sesión venció se borran.
        stuck.update(api)
        page.reload()
        wait_for("#grid .card")
        page.wait_for_function("document.querySelector('#deals-freshness').textContent.includes('Buscando cambios')")
        assert page.locator("#auth-gate").is_hidden() and page.locator("#btn-sync-freshness").is_hidden() == mobile
        stuck.clear()
        api["/api/auth/me"] = {"auth_required": True, "authenticated": False, "cloud": mobile}
        for route in waiting:
            route.fulfill(json=api[urlsplit(route.request.url).path])
        wait_for("#auth-gate")
        assert not shown()
        page.wait_for_function("""async () => { const r = indexedDB.open('guitar-hub-cache-v1');
          await new Promise(ok => r.onsuccess = ok);
          const q = r.result.transaction('kv').objectStore('kv').count();
          await new Promise(ok => q.onsuccess = ok); r.result.close(); return q.result === 0; }""")
        api["/api/auth/me"] = {"authenticated": True, "cloud": mobile}
        page.reload()
        wait_for("#grid .card")
        check_providers()
        if not mobile:
            check_frame()
        assert not errors and not outside, (errors, outside)
        print(f"OK {width}x{height} · ranking, ofertas, permutas, setup, gestos, teclado, IndexedDB/304, sin red y reconexión, IA y cuotas")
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
