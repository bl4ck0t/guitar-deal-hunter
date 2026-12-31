"""Radar con FastAPI en memoria y SQLite temporal. Sin perfiles, servicios ni datos reales."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from hub import auth, cloud_store, db, radar_cache, scout, server

LIST = "/api/listings?scope=local&sort=score"
STATS = "/api/stats?scope=local"


def delta(tag):
    return {"If-None-Match": tag, "X-Radar-Delta": "1"}


class RadarCacheTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(db, DATA_DIR=root, DB_PATH=root / "temp.db", _conn=None))
        self.enterContext(patch.object(cloud_store, "enabled", return_value=False))
        self.enterContext(patch.object(cloud_store, "schedule_save"))
        self.enterContext(patch.object(auth, "auth_required", return_value=False))
        self.enterContext(patch.multiple(
            radar_cache, _rows=radar_cache._Cache(max_bytes=1024 * 1024),
            _totals=radar_cache._Cache(max_bytes=64 * 1024),
        ))
        self.addCleanup(db.conn().close)
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)

    def add(self, item, score):
        row, _ = db.upsert_listing({
            "source": "facebook", "external_id": str(item), "url": f"https://example.invalid/{item}",
            "title": f"ESP SE-185MS guitarra eléctrica {item}", "price": 350000 + item,
            "description": "Envío a Ñuñoa. 🎸 Cuerpo de caoba. " * 12,
        })
        db.update_listing(row["id"], kind_user="guitarra", ai_score=score)

    def test_only_a_mercado_libre_ad_unseen_for_days_is_flagged(self):
        for source in ("facebook", "mercadolibre"):
            for item, seen in (("nuevo", db.now()), ("viejo", "2025-01-02T03:04:05+00:00")):
                row, _ = db.upsert_listing({"source": source, "external_id": item, "url": f"https://example.invalid/{source}/{item}",
                                            "title": f"Ibanez RG550 guitarra eléctrica {source} {item}", "price": 900000})
                db.update_listing(row["id"], kind_user="guitarra", ai_score=60)
                db.conn().execute("UPDATE listings SET last_seen=? WHERE id=?", (seen, row["id"]))
        db.conn().commit()
        rows = self.client.get(LIST).json()
        self.assertEqual({r["id"]: r["sin_ver"] for r in rows if "sin_ver" in r}, {"mercadolibre:viejo": "2025-01-02"})
        self.assertFalse(any("last_seen" in r for r in rows))

    def test_requests_reuse_results_until_a_change_including_scout_and_stats(self):
        self.add(1, 60)
        with (
            patch.object(db, "list_listings", wraps=db.list_listings) as rows,
            patch.object(db, "stats", wraps=db.stats) as stats,
            patch.object(scout, "annotate", wraps=scout.annotate) as annotate,
        ):
            first = self.client.get(LIST)
            self.assertIn("scout", first.json()[0])
            self.assertEqual(first.json(), self.client.get(LIST).json())
            self.assertEqual(self.client.get(STATS).json()["total"], 1)
            self.assertEqual(self.client.get(STATS).json()["total"], 1)
            self.assertEqual(self.client.get(LIST, headers=delta(first.headers["etag"])).status_code, 304)
            self.assertEqual((rows.call_count, stats.call_count, annotate.call_count), (2, 1, 1))  # guitarras y hardware
            self.add(2, 95)
            self.assertEqual(len(self.client.get(LIST).json()), 2)
            self.assertEqual(self.client.get(STATS).json()["total"], 2)
            self.assertEqual((rows.call_count, stats.call_count, annotate.call_count), (4, 2, 2))

    def test_added_changed_removed_and_reordered_match_full_response(self):
        for i in range(1, 5):
            self.add(i, 50 + i)
        first = self.client.get(LIST)
        old = first.headers["etag"]
        db.update_listing("facebook:1", ai_score=74, favorite=True)
        db.update_listing("facebook:3", hidden=True)
        self.add(5, 90)
        changed = self.client.get(LIST, headers=delta(old))
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.headers.get("x-radar-delta"), "1")
        self.assertIn("no-store", changed.headers["cache-control"])
        patch_data = changed.json()
        self.assertEqual(patch_data["base"], old)
        self.assertEqual([r["id"] for r in patch_data["upserts"]], ["facebook:5", "facebook:1"])
        self.assertNotIn("facebook:3", patch_data["order"])
        by_id = {r["id"]: r for r in first.json() + patch_data["upserts"]}
        complete = self.client.get(LIST, headers={"If-None-Match": old})
        self.assertLess(len(changed.content), len(complete.content))
        self.assertEqual([by_id[k] for k in patch_data["order"]], complete.json())
        self.assertEqual(changed.headers["etag"], complete.headers["etag"])
        self.assertEqual(self.client.get(LIST, headers=delta(changed.headers["etag"])).status_code, 304)

    def test_previous_query_and_session_are_not_interchangeable(self):
        self.add(1, 90)
        tag = self.client.get(LIST).headers["etag"]
        for url in [LIST + "&q=guitarra", "/api/listings?scope=international", STATS]:
            response = self.client.get(url, headers=delta(tag))
            self.assertNotIn("x-radar-delta", response.headers)
            self.assertNotEqual(tag, response.headers["etag"])
            self.assertEqual(response.status_code, 200)
        with patch.object(auth, "auth_required", return_value=True):
            self.assertEqual(self.client.get(LIST, headers=delta(tag)).status_code, 401)
            self.assertEqual(self.client.get(STATS).status_code, 401)

    def test_small_cache_evicts_old_queries_and_falls_back_to_full_lists(self):
        self.add(1, 70)
        cache = radar_cache._Cache(max_bytes=1024 * 1024, max_entries=1, max_history=1)
        with patch.object(radar_cache, "_rows", cache), patch.object(db, "list_listings", wraps=db.list_listings) as read:
            old = self.client.get(LIST).headers["etag"]
            self.client.get(LIST + "&favorites=true")
            db.update_listing("facebook:1", favorite=True)
            value = self.client.get(LIST, headers=delta(old))
            self.assertIsInstance(value.json(), list)
            self.assertTrue(value.json()[0]["favorite"])
            self.assertEqual(read.call_count, 6)  # guitarras y hardware, tres veces
            self.assertEqual((len(cache._entries), len(cache._history)), (1, 1))

        tiny = radar_cache._Cache(max_bytes=32)
        with patch.object(radar_cache, "_rows", tiny):
            self.assertEqual(len(self.client.get(LIST).json()), 1)
            self.assertFalse(tiny._entries)
            self.assertFalse(tiny._history)

    def test_writes_during_read_never_seed_a_stale_snapshot(self):
        self.add(1, 70)
        with patch.object(scout, "annotate", side_effect=lambda _: db.update_listing("facebook:1", hidden=True)):
            first = self.client.get(LIST)
        self.assertNotIn("etag", first.headers)
        self.assertIn("no-store", first.headers["cache-control"])
        self.assertEqual(self.client.get(LIST).json(), [])

    def test_restarted_cloud_server_keeps_sending_only_changes(self):
        def restart():
            db._conn.close()
            db._conn, db._boot_tag = None, "otro"
            radar_cache._rows = radar_cache._Cache(max_bytes=1024 * 1024)

        self.enterContext(patch.object(db, "_boot_tag", "uno"))
        self.addCleanup(lambda: db._conn.close())
        self.enterContext(patch.object(radar_cache.config, "IS_CLOUD", True))
        for i in range(6):
            self.add(i, 50 + i)
        tag = self.client.get(LIST).headers["etag"]
        with patch.object(db, "list_listings", wraps=db.list_listings) as read:
            self.client.get(LIST)
            self.assertEqual(read.call_count, 0)  # guardar las huellas no obliga a armar la lista otra vez
        restart()
        self.assertEqual(self.client.get(LIST, headers=delta(tag)).status_code, 304)
        restart()
        self.add(9, 99)
        partial = self.client.get(LIST, headers=delta(tag))
        self.assertEqual(partial.headers.get("x-radar-delta"), "1")
        self.assertEqual([r["id"] for r in partial.json()["upserts"]], ["facebook:9"])
        for i in range(40):
            db.save_radar_digests(f"t{i}", b"x" * 8, "")
        self.assertEqual(db.conn().execute("SELECT count(*) FROM radar_history").fetchone()[0], 16)

    def test_no_changes_and_all_changes_choose_the_smaller_representation(self):
        self.add(1, 75)
        first = self.client.get(LIST)
        db.bump_revision()
        changed = self.client.get(LIST, headers=delta(first.headers["etag"]))
        self.assertEqual((changed.status_code, changed.content), (304, b""))  # se guardó algo, pero la lista es la misma
        db.update_listing("facebook:1", favorite=True)
        complete = self.client.get(LIST, headers=delta(changed.headers["etag"]))
        self.assertIsInstance(complete.json(), list)
        self.assertTrue(complete.json()[0]["favorite"])
