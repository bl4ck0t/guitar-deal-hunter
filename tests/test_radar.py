import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

# Import the application only after selecting an isolated database.
TEMP = tempfile.TemporaryDirectory()
os.environ['DATABASE_URL'] = 'sqlite+aiosqlite:///' + (Path(TEMP.name) / 'tests.db').as_posix()

import httpx
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.radar.categories import CATEGORIES
from backend.app.radar.facebook import parse_card
from backend.app.radar.pricing import evaluate, comparable, collect, ReverbProvider, EbayProvider
from backend.app.db.database import engine
from backend.app.radar import settings
from backend.app.radar.pricing import add_details, plain_excerpt
from backend.app.radar.public_market import parse_public


def rows(*values):
    return [dict(source='ebay', title='Fender Player Stratocaster', url=f'https://www.ebay.com/itm/{i}',
                 price_usd=v, basis='asking') for i, v in enumerate(values)]


class RankingTests(unittest.TestCase):
    def test_insufficient_and_missing_price_never_rank(self):
        self.assertIsNone(evaluate(200000, rows(500, 550), 950, 15, 0)['score'])
        self.assertIsNone(evaluate(0, rows(500, 550, 600), 950, 15, 0)['score'])

    def test_conservative_cost_calculation(self):
        result = evaluate(300000, rows(500, 500, 500, 500, 500), 1000, 20, 20000)
        self.assertEqual(result['reference_clp'], 500000)
        self.assertEqual(result['savings_clp'], 80000)
        self.assertEqual(result['discount_pct'], 20)
        self.assertEqual(result['score'], 16)

    def test_outlier_does_not_inflate_reference(self):
        result = evaluate(300000, rows(500, 500, 510, 5000), 1000, 15, 0)
        self.assertEqual(result['reference_clp'], 500000)
        self.assertEqual(result['used_count'], 3)

    def test_expensive_is_negative(self):
        self.assertLess(evaluate(900000, rows(500, 510, 520), 1000, 15, 0)['score'], 0)

    def test_currency_and_invalid_amounts(self):
        for amount, currency in [(400, 'EUR'), (float('nan'), 'USD'), (-5, 'USD')]:
            self.assertIsNone(comparable('ebay', 'guitar', 'https://ebay.com/1', amount, currency))

    def test_model_and_accessory_rejection(self):
        category = CATEGORIES['guitars']
        self.assertTrue(category.matches('Fender Player Stratocaster', '2020 Fender Player Stratocaster'))
        self.assertFalse(category.matches('Fender Player Stratocaster', 'Fender Squier Stratocaster'))
        self.assertFalse(category.matches('Fender Player Stratocaster', 'Fender Player Stratocaster neck'))
        self.assertFalse(category.matches('Fender', 'Fender guitar'))

    def test_card_canonical_url_and_chilean_price(self):
        row = parse_card('$450.000\nFender Player Stratocaster\nSantiago', '/marketplace/item/123/?ref=search')
        self.assertEqual(row['price_clp'], 450000)
        self.assertEqual(row['title'], 'Fender Player Stratocaster')
        self.assertEqual(row['listing_url'], 'https://www.facebook.com/marketplace/item/123/')

    def test_observed_player_variants_are_not_interchangeable(self):
        category = CATEGORIES['guitars']
        for title in ['Fender Stratocaster Player Plus 75th Anniversary',
                      'Fender Stratocaster Deluxe Player 2006', 'Fender Stratocaster Player II']:
            self.assertFalse(category.matches('Fender Player Stratocaster', title))
        self.assertTrue(category.matches('Fender Player II Stratocaster', 'Fender Stratocaster Player II'))

    def test_card_rejects_ambiguous_price(self):
        for text in ['$4,50\nFender Player', 'Gratis\nFender Player', '$0\nFender Player']:
            self.assertIsNone(parse_card(text, '/marketplace/item/123/'))


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_failure_preserves_other_source(self):
        with patch('backend.app.radar.pricing.PROVIDERS', {
            'reverb': AsyncMock(search=AsyncMock(side_effect=ValueError('Falta token'))),
            'ebay': AsyncMock(search=AsyncMock(return_value=rows(500, 510, 520))),
        }):
            evidence, statuses = await collect('Fender Player Stratocaster', CATEGORIES['guitars'])
        self.assertEqual(len(evidence), 3)
        self.assertEqual(statuses[0]['status'], 'unavailable')
        self.assertEqual(statuses[1]['status'], 'ok')

    async def test_reverb_used_currency_filter(self):
        def handler(request):
            self.assertEqual(request.headers['Authorization'], 'Bearer test')
            return httpx.Response(200, json={'listings': [dict(title='Fender Player',
                condition={'display_name': cond}, price={'amount': '500', 'currency': currency},
                _links={'web': {'href': 'https://reverb.com/item/1'}})
                for cond, currency in [('Good', 'USD'), ('Brand New', 'USD'), ('Good', 'EUR')]]})
        with patch.dict(os.environ, {'REVERB_TOKEN': 'test'}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                result = await ReverbProvider().search('Fender Player', client)
        self.assertEqual(len(result), 1)

    async def test_ebay_oauth_and_used_fixed_price(self):
        def handler(request):
            if '/token' in str(request.url):
                return httpx.Response(200, json={'access_token': 'test-token'})
            self.assertEqual(request.headers['Authorization'], 'Bearer test-token')
            self.assertIn('FIXED_PRICE', request.url.params['filter'])
            return httpx.Response(200, json={'itemSummaries': [dict(title='Fender Player',
                itemWebUrl='https://www.ebay.com/itm/1', price={'value': '500', 'currency': 'USD'})]})
        with patch.dict(os.environ, {'EBAY_CLIENT_ID': 'test', 'EBAY_CLIENT_SECRET': 'test'}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                result = await EbayProvider().search('Fender Player', client)
        self.assertEqual(result[0]['price_usd'], 500)


class APITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def test_validation(self):
        for body in [dict(query='Fender', usd_clp=950), dict(query='Fender Player', usd_clp=-1),
                     dict(query='Fender Player', usd_clp=950, category='unknown'),
                     dict(query='Fender Player', usd_clp=950, min_price=100, max_price=50)]:
            self.assertEqual(self.client.post('/api/radar/search', json=body).status_code, 422)

    def test_job_dedup_and_reprice(self):
        body = dict(query='Fender Player Stratocaster', usd_clp=1000)
        row = parse_card('$300.000\nFender Player Stratocaster\nSantiago', '/marketplace/item/987/')
        with patch('backend.app.radar.facebook.search', new=AsyncMock(return_value=[row])), \
             patch('backend.app.radar.pricing.collect', new=AsyncMock(return_value=(rows(500, 510, 520), []))):
            first = self.client.post('/api/radar/search', json=body)
            self.assertEqual(first.status_code, 202)
            row['price_clp'] = 250000
            second = self.client.post('/api/radar/search', json=body)
        result = self.client.get('/api/radar/listings').json()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['price_clp'], 250000)
        runs = self.client.get('/api/radar/runs').json()
        self.assertEqual(next(r for r in runs if r['id'] == second.json()['id'])['status'], 'completed')

    def test_failure_is_visible(self):
        with patch('backend.app.radar.facebook.search', new=AsyncMock(side_effect=ValueError('Sesión expirada'))), \
             patch('backend.app.radar.pricing.collect', new=AsyncMock(return_value=([], []))):
            response = self.client.post('/api/radar/search', json=dict(query='Gibson Les Paul', usd_clp=950))
        run = next(r for r in self.client.get('/api/radar/runs').json() if r['id'] == response.json()['id'])
        self.assertEqual(run['status'], 'failed')
        self.assertEqual(run['error'], 'Sesión expirada')

    def test_international_evidence_survives_facebook_block(self):
        with patch('backend.app.radar.facebook.search', new=AsyncMock(side_effect=ValueError('Facebook bloqueado'))), \
             patch('backend.app.radar.pricing.collect', new=AsyncMock(return_value=(rows(500, 510, 520), []))):
            response = self.client.post('/api/radar/search', json=dict(query='Fender Player Stratocaster', usd_clp=950))
        run = next(r for r in self.client.get('/api/radar/runs').json() if r['id'] == response.json()['id'])
        self.assertEqual(run['status'], 'completed')
        self.assertEqual(len(run['result']['comparables']), 3)
        self.assertEqual(run['result']['facebook_error'], 'Facebook bloqueado')


class PublicTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_providers_ignore_api_credentials(self):
        with patch('backend.app.radar.public_market._fetch', new=AsyncMock(return_value=rows(500, 510, 520))), \
             patch.dict(os.environ, {'REVERB_TOKEN': '', 'EBAY_CLIENT_ID': '', 'EBAY_CLIENT_SECRET': ''}):
            evidence, statuses = await collect('Fender Player Stratocaster', CATEGORIES['guitars'])
        self.assertEqual(len(evidence), 3)
        self.assertTrue(all(s['status'] == 'ok' for s in statuses))

    def test_structured_public_used_usd_and_canonical_dedup(self):
        import json
        offer = {'@type': 'Product', 'name': 'Fender Player Stratocaster',
                 'offers': {'price': '600', 'priceCurrency': 'USD', 'itemCondition': 'https://schema.org/UsedCondition',
                            'url': 'https://reverb.com/item/123-guitar?tracking=1'}}
        markup = '<script type="application/ld+json">' + json.dumps([offer, offer]) + '</script>'
        result = parse_public('reverb', markup)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['url'], 'https://reverb.com/item/123-guitar')
        self.assertEqual(result[0]['price_usd'], 600)
        self.assertEqual(result[0]['access_mode'], 'public')
        for key, value in [('priceCurrency', 'EUR'), ('itemCondition', 'NewCondition'), ('availability', 'SoldOut')]:
            changed = {**offer, 'offers': {**offer['offers'], key: value}}
            self.assertEqual(parse_public('reverb', '<script type="application/ld+json">' + json.dumps(changed) + '</script>'), [])

    def test_visible_price_requires_explicit_usd_and_used(self):
        markup = '<article><a href="https://www.ebay.com/itm/123"><h3>Fender Player Stratocaster</h3></a><span>Pre-Owned</span><span>US $600.00</span></article>'
        self.assertEqual(parse_public('ebay', markup)[0]['price_usd'], 600)
        self.assertEqual(parse_public('ebay', markup.replace('US $', '$')), [])
        self.assertEqual(parse_public('ebay', markup.replace('Pre-Owned', 'New')), [])

    def test_facebook_public_clp_prefix(self):
        result = parse_card('CLP650,000\nCLP700,000\nFender Player Stratocaster\nSantiago', '/marketplace/item/123/')
        self.assertEqual(result['price_clp'], 650000)
        self.assertEqual(result['title'], 'Fender Player Stratocaster')


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / '.env'
        self.path.write_text('DATABASE_URL=keep-this\n# keep comment\n', encoding='utf-8')
        self.env_patch = patch.dict(os.environ, {'EBAY_CLIENT_ID': '', 'EBAY_CLIENT_SECRET': '', 'REVERB_TOKEN': ''})
        self.env_patch.start()
        self.path_patch = patch.object(settings, 'ENV_PATH', self.path)
        self.path_patch.start()
        self.client = TestClient(app, base_url='http://localhost:8000', client=('127.0.0.1', 50000))
        self.headers = {'X-Radar-Settings': '1', 'Origin': 'http://localhost:5173'}

    def tearDown(self):
        self.client.close()
        self.path_patch.stop()
        self.env_patch.stop()
        self.directory.cleanup()

    def test_save_preserves_settings_and_never_returns_secrets(self):
        body = {'ebay_client_id': 'test-client', 'ebay_client_secret': 'test-secret'}
        result = self.client.put('/api/radar/credentials', json=body, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertNotIn('test-secret', result.text)
        self.assertIn('DATABASE_URL=keep-this', self.path.read_text())
        self.assertIn('# keep comment', self.path.read_text())
        self.assertEqual(os.environ['EBAY_CLIENT_SECRET'], 'test-secret')
        config = self.client.get('/api/radar/config')
        self.assertTrue(config.json()['providers']['ebay'])
        self.assertNotIn('test-secret', config.text)
        result = self.client.put('/api/radar/credentials', json={'reverb_token': 'new-token', 'ebay_client_secret': ''}, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(os.environ['EBAY_CLIENT_SECRET'], 'test-secret')

    def test_rejects_cross_origin_and_missing_header(self):
        body = {'reverb_token': 'do-not-save'}
        for headers in [{}, {**self.headers, 'Origin': 'https://untrusted.example'}]:
            result = self.client.put('/api/radar/credentials', json=body, headers=headers)
            self.assertEqual(result.status_code, 403)
        self.assertNotIn('do-not-save', self.path.read_text())

    def test_validation_does_not_echo_secrets(self):
        for body in [{'ebay_client_id': 'test-client'}, {'reverb_token': 'secret\nINJECT=value'}, {'unknown': 'private-data'}]:
            result = self.client.put('/api/radar/credentials', json=body, headers=self.headers)
            self.assertEqual(result.status_code, 422)
            self.assertNotIn('secret', result.text)
            self.assertNotIn('private-data', result.text)

    def test_atomic_write_failure_leaves_original_and_environment(self):
        previous = self.path.read_text()
        with patch.object(settings.os, 'replace', side_effect=OSError('test failure')):
            result = self.client.put('/api/radar/credentials', json={'reverb_token': 'new-secret'}, headers=self.headers)
        self.assertEqual(result.status_code, 500)
        self.assertEqual(self.path.read_text(), previous)
        self.assertEqual(os.environ['REVERB_TOKEN'], '')
        self.assertEqual(list(self.path.parent.glob('.env-*')), [])

    def test_connection_response_has_no_credentials(self):
        with patch.object(settings.PROVIDERS['ebay'], 'search', new=AsyncMock(return_value=rows(500))):
            result = self.client.post('/api/radar/credentials/test/ebay', headers=self.headers)
        self.assertTrue(result.json()['ok'])


class SummaryTests(unittest.TestCase):
    def test_summary_uses_only_declared_fields(self):
        row = add_details({}, condition='Good', location='Austin, US', year=2020,
                          description='<p>Original case.</p><script>unsafe()</script>', image='javascript:bad')
        self.assertIn('2020', row['summary'])
        self.assertIn('Austin', row['summary'])
        self.assertEqual(row['description_excerpt'], 'Original case.')
        self.assertIsNone(row['image_url'])
        self.assertIn('sin informar', add_details({})['summary'])

    def test_excerpt_is_bounded(self):
        self.assertLessEqual(len(plain_excerpt('a' * 1000)), 351)


if __name__ == '__main__':
    unittest.main()
