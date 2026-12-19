"""Read-only anonymous search for the September 17 guitar shortlist."""
import asyncio
import json
from pathlib import Path
from backend.app.radar.facebook import search

QUERIES = [('santiago', 'Ibanez prestige'), ('santiago', 'ESP M II'),
           ('santiago', 'ESP E II'), ('santiago', 'Ibanez RG550'),
           ('vinadelmar', 'Ibanez prestige'), ('vinadelmar', 'ESP guitarra'),
           ('santiago', 'Jackson soloist'), ('santiago', 'Charvel floyd')]


async def main():
    output = Path('artifacts/hunt-2026-09-17')
    output.mkdir(parents=True, exist_ok=True)
    seen = {}
    for city, query in QUERIES:
        try:
            rows = await search(query, city, 3)
            (output / (city + '-' + query.replace(' ', '_') + '.json')).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')
            selected = [r for r in rows if 450000 <= r['price_clp'] <= 2500000]
            for r in selected:
                seen[r['listing_url']] = r
            print(json.dumps({'city': city, 'query': query, 'found': len(rows), 'candidates': [
                {k:r[k] for k in ('title','price_clp','location','listing_url')} for r in selected]}, ensure_ascii=True), flush=True)
        except Exception as exc:
            print(json.dumps({'city':city,'query':query,'error':str(exc)}, ensure_ascii=True), flush=True)
    (output / 'candidates.json').write_text(json.dumps(list(seen.values()), ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    asyncio.run(main())
