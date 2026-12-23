"""Buscador de Facebook: cobertura, pasadas cortadas y ventana de Mercado Libre."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fastapi.testclient import TestClient

from hub import db, jobs, server
from hub.scrapers import facebook as fb
from tests.test_hub_cloud_sync import _TempDbMixin


def card(i, title="Guitarra LTD Deluxe 1007 FR", price=850_000):
    return {"source": "facebook", "external_id": str(i), "url": fb.item_url(str(i)), "title": title, "price": price}


class SearchTests(_TempDbMixin, unittest.TestCase):
    def setUp(self):
        self._setup_temp_db()
        self.addCleanup(self._teardown_temp_db)
        db.conn().execute("DELETE FROM searches")
        self.ids = [db.save_search({"query": q, "sources": ["facebook"]})["id"] for q in ("a", "b", "c")]

    def ran(self, sid, hours):
        at = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
        db.conn().execute("UPDATE searches SET last_run=? WHERE id=?", (at, sid))

    def test_interrupted_pass_resumes_only_what_was_missing(self):
        db.update_settings({"autopilot": True, "auto_refresh_hours": 3})
        a, b, c = self.ids
        self.ran(a, 0.5), self.ran(b, 24), self.ran(c, 24)
        self.assertTrue(jobs.autopilot_due())
        self.assertEqual(jobs.overdue_searches(), [b, c])
        self.ran(b, 0.1), self.ran(c, 0.1)
        self.assertFalse(jobs.autopilot_due())
        # Las de una misma pasada terminan con minutos de diferencia: se buscan juntas.
        self.ran(a, 3.01), self.ran(b, 2.95), self.ran(c, 2.9)
        self.assertEqual(jobs.overdue_searches(), self.ids)

    def refresh(self, scraper, **kw):
        fresh = {k: 0 for k in ("fb_checked", "fb_sold", "fb_price_changed", "reverb_sold", "reverb_price_changed")}
        with mock.patch.object(jobs, "SCRAPERS", {"facebook": scraper}), mock.patch.object(jobs.time, "sleep"), \
                mock.patch.object(jobs, "sync_freshness", return_value=fresh), mock.patch.object(jobs, "read_details", return_value=0):
            return jobs.refresh(lambda m: None, rank=False, auto_sync=False, **kw)

    def test_recent_feed_adds_guitars_and_skips_other_instruments(self):
        scraper = mock.Mock(PAGE_CAP=45)
        scraper.search.return_value = []
        scraper.recent.return_value = [card(1), card(2, "Piano digital Kawai"), card(3, "Batería Tama"),
                                       card(4, "Solar Guitars SB1.6FRFM Flame Natural Matte")]
        self.ran(self.ids[0], 1), self.ran(self.ids[1], 9), self.ran(self.ids[2], 5)
        self.assertEqual(self.refresh(scraper)["new"], 2)
        self.assertEqual([c.args[0] for c in scraper.search.call_args_list], ["b", "c", "a"])
        self.assertIsNone(db.get_listing("facebook:2"))
        self.refresh(scraper, search_ids=self.ids[:1])  # ejecutar una sola búsqueda no revisa lo demás
        scraper.recent.assert_called_once()

    def test_urls_and_narrow_searches_look_beyond_the_used_filter(self):
        self.assertIn("/marketplace/santiago/instruments/?", fb.search_url("", "santiago", 600_000, None))
        self.assertNotIn("itemCondition", fb.search_url("solar", "santiago", None, None, used=False))
        for size, extra in ((3, 1), (48, 0)):
            seen = []

            async def read(page, url, scrolls=4, is_known=None):
                seen.append(url)
                return {str(i): card(i) for i in range(size)}

            async def with_page(headless, work):
                return await work(mock.AsyncMock())

            import asyncio
            with mock.patch.object(fb, "_read_results", read), mock.patch.object(fb, "_with_page", with_page), \
                    mock.patch.object(fb, "run_in_browser_thread", lambda f: asyncio.run(f())):
                fb.search("x", settings={})
            self.assertEqual(sum("itemCondition" not in u for u in seen), extra)

    def test_quick_pass_stops_at_known_listings_and_runs_full_once_a_day(self):
        import asyncio
        for i in range(1, 60):
            db.upsert_listing(card(i))
        known = jobs._known_cards("facebook")
        self.assertEqual([known(card(1)), known(card(99)), known(card(98, "Piano digital"))], [True, False, None])
        screens = [[99, 1, 2], [3, 4], [5], [6]]
        for start, is_known, expected in ((0, None, 4), (0, known, 2), (1, known, 1)):
            n = [start]
            page = mock.AsyncMock(url="https://www.facebook.com/marketplace/x")
            page.content.side_effect = lambda: n.__setitem__(0, n[0] + 1) or str(n[0] - 1)
            with mock.patch.object(fb, "parse_search_html", lambda h: [card(i) for i in screens[min(int(h), 3)]]), \
                    mock.patch.object(fb, "_dismiss_login_modal", mock.AsyncMock()):
                asyncio.run(fb._read_results(page, "x", is_known=is_known))
            self.assertEqual(n[0] - start, expected)

        scraper = mock.Mock(PAGE_CAP=45)
        scraper.search.return_value, scraper.recent.return_value = [], []
        with mock.patch.object(db, "vanished_from_query", return_value=[]) as vanished:
            for full in (True, False):
                self.refresh(scraper, search_ids=self.ids[:1])
                self.assertEqual(scraper.search.call_args.kwargs["is_known"] is None, full)
            self.assertEqual(vanished.call_count, 1)  # una pasada corta no prueba que un aviso desapareció

    def test_only_changes_that_matter_ask_the_ai_again(self):
        def stale(ai, score, **changes):
            db.conn().execute("DELETE FROM listings")
            db.upsert_listing({**card(1), "description": "Buen estado, poco uso"})
            db.update_listing("facebook:1", ai=ai, ai_score=score, ai_stale=False)
            return db.upsert_listing({**card(1), **changes})[0]["ai_stale"]

        good, low = {"model": "H-1007", "verdict": "buena"}, {"model": "GRG", "verdict": "cara"}
        long = "Con pastillas Fishman Fluence, trastes de acero y estuche rígido original"
        self.assertTrue(stale(good, 70, description=long))
        self.assertFalse(stale(good, 70, description="¡Buen estado,  POCO uso!"))
        self.assertFalse(stale(good, 70, photos=["https://x/1.jpg", "https://x/2.jpg"], has_detail=False))
        self.assertTrue(stale({**good, "verified": 1}, 70, photos=["https://x/1.jpg", "https://x/2.jpg"]))
        self.assertFalse(stale({"brand": "Ibanez", **low}, 20, description="Vendo por viaje, con funda y cable. Entrego en metro Baquedano", has_detail=True))
        self.assertTrue(stale(low, 20, description=long, has_detail=True))  # algo así no se esperaba de una guitarra económica
        self.assertTrue(stale({"model": None, "verdict": "sin_datos"}, 20, description=long, has_detail=True))

    def test_mercado_libre_opens_the_window_that_saves_by_itself(self):
        with mock.patch.object(server, "open_ml") as window, mock.patch("webbrowser.open") as chrome:
            client = TestClient(server.app, base_url="http://127.0.0.1:8765")
            for url, code in (("https://listado.mercadolibre.cl/x", 200), ("https://evil.example/", 400)):
                r = client.post("/api/ml/open", json={"url": url}, headers={"Origin": "http://127.0.0.1:8765"})
                self.assertEqual(r.status_code, code, r.text)
        window.assert_called_once_with("https://listado.mercadolibre.cl/x")
        chrome.assert_not_called()


if __name__ == "__main__":
    unittest.main()
