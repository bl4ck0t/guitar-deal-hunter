"""Read-only probe: fresh anonymous browser, no stored cookies or API credentials."""
import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright


async def main():
    targets = {
        'facebook': 'https://www.facebook.com/marketplace/santiago/search/?query=Fender%20Player%20Stratocaster',
        'reverb': 'https://reverb.com/marketplace?query=Fender%20Player%20Stratocaster&condition=used&currency=USD',
        'ebay': 'https://www.ebay.com/sch/i.html?_nkw=Fender+Player+Stratocaster&LH_ItemCondition=3000&LH_BIN=1&_ipg=60',
    }
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        for name, url in targets.items():
            context = await browser.new_context(locale='en-US')
            page = await context.new_page()
            try:
                response = await page.goto(url, wait_until='domcontentloaded', timeout=30000)
                await page.wait_for_timeout(1800)
                text = await page.locator('body').inner_text()
                Path(f'artifacts/public-{name}.html').write_text(await page.content(), encoding='utf-8')
                print(json.dumps({'source': name, 'status': response.status if response else None,
                    'url': page.url, 'title': await page.title(), 'excerpt': text[:2000],
                    'links': await page.locator('a[href*="/item/"], a[href*="/itm/"], a[href*="/marketplace/item/"]').count()}, ensure_ascii=True))
            except Exception as exc:
                print(json.dumps({'source': name, 'error': type(exc).__name__}))
            await context.close()
        await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
