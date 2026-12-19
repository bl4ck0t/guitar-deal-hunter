"""Browser QA against local dev server; fixture rows stay in browser routes only."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    output = Path('artifacts')
    output.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 1100})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto('http://127.0.0.1:5173', wait_until='networkidle')
        page.get_by_role('heading', name='Configura tu búsqueda').wait_for()
        page.screenshot(path=str(output / 'radar-desktop.png'), full_page=True)
        assert page.get_by_text("Modo público: sin login, cookies guardadas ni claves de API.", exact=True).count() == 1
        fixture = dict(id=999, title='Fender Player Stratocaster · prueba de interfaz',
            price_clp=350000, location='Santiago', listing_url='https://www.facebook.com/marketplace/item/999/',
            observed_at='2026-09-05T12:00:00Z', usd_clp=950, category='guitars',
            assessment=dict(score=24, reference_clp=570000, savings_clp=134500,
                discount_pct=27.8, confidence='media', reserve_pct=15, repair_clp=0,
                reason='Datos simulados solo para verificar la interfaz.'),
            comparables=[dict(source='reverb', title='Fender Player Stratocaster · referencia simulada',
                url='https://reverb.com/', price_usd=600, fetched_at='2026-09-05T12:00:00Z',
                condition='Good', location='Austin, US',
                summary='Estado declarado: Good. Ubicación: Austin, US.',
                description_excerpt='Publicación simulada. Incluye estuche original.')])
        page.route('**/api/radar/listings*', lambda route: route.fulfill(json=[fixture]))
        page.reload(wait_until='networkidle')
        page.get_by_role('button', name='Ver evidencia', exact=False).click()
        page.get_by_role('dialog').wait_for()
        page.get_by_role('heading', name='Publicaciones internacionales').wait_for()
        assert page.get_by_text('US$ 600', exact=True).count() == 1
        assert page.get_by_text('Estado declarado: Good. Ubicación: Austin, US.', exact=True).count() == 1
        page.screenshot(path=str(output / 'radar-evidence-fixture.png'), full_page=True)
        page.set_viewport_size({'width': 390, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.screenshot(path=str(output / 'radar-evidence-mobile-fixture.png'), full_page=True)
        page.keyboard.press('Escape')
        assert page.get_by_role('dialog').count() == 0
        page.get_by_label('Solo con ranking').check()
        assert page.get_by_role('article').count() == 1
        page.set_viewport_size({'width': 390, 'height': 844})
        page.screenshot(path=str(output / 'radar-mobile-fixture.png'), full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'Mobile horizontal overflow'
        assert not errors, errors
        browser.close()
    print('UI OK: anonymous mode, international summaries, desktop/mobile, dialog, filter, no JS errors.')


if __name__ == '__main__':
    main()
