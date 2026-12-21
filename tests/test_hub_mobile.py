"""Cola del celular: una entrega por solicitud, reinicios del servidor y el circuito teléfono → nube → PC."""
import os
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from hub import ai_bridge, config, db, jobs, mobile, ranker, server, sync
from tests.test_hub_cloud_sync import _TempDbMixin

ENV = {"GUITAR_HUB_AUTH_REQUIRED": "1", "GUITAR_HUB_USERNAME": "prueba", "GUITAR_HUB_PASSWORD": "clave-de-prueba",
       "GUITAR_HUB_SESSION_SECRET": "secreto-de-prueba", "GUITAR_HUB_SYNC_TOKEN": "token-de-prueba"}
BASE = "/api/sync/worker"


class MobileTests(_TempDbMixin, unittest.TestCase):
    def setUp(self):
        self._setup_temp_db()
        self.addCleanup(self._teardown_temp_db)
        mobile._last_job = mobile._last_pc = None
        ai_bridge._last_ready = ai_bridge._pending = None
        self.now = 1_800_000_000.0
        clock = mock.patch.object(mobile.time, "time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def take(self, **kw):
        return mobile.poll(**{"search": True, "ai": False, "idle": True, **kw}).get("search")

    def restart(self):
        """El servidor vuelve a abrir la base: solo sobrevive lo que quedó escrito."""
        db._conn.close()
        db._conn = None
        mobile._last_job = mobile._last_pc = None

    def test_repeated_taps_make_one_request_and_the_pc_takes_it_once(self):
        first = mobile.enqueue("refresh")["job"]["id"]
        self.assertEqual(mobile.enqueue("refresh")["job"]["id"], first)
        with self.assertRaises(RuntimeError):
            mobile.enqueue("recheck")
        self.assertIsNone(self.take(idle=False))
        self.assertIsNone(self.take(search=False))
        self.assertEqual(self.take()["kind"], "refresh")
        self.assertIsNone(self.take())
        self.assertNotIn("lease", mobile.status()["job"])
        self.assertNotIn(mobile._KEY, db.get_settings())

    def test_queue_survives_restart_and_expires_after_twelve_hours(self):
        mobile.enqueue("recheck")
        self.restart()
        self.assertFalse(mobile.status()["online"])
        self.assertEqual(self.take()["kind"], "recheck")
        self.now += 61  # el PC se apagó antes de confirmar: vuelve a la cola
        self.assertEqual(self.take()["kind"], "recheck")
        self.now += 13 * 3600
        self.assertIsNone(self.take())
        self.assertEqual(mobile.status()["job"]["status"], "expired")

    def test_running_search_recovers_after_server_restart(self):
        mobile.enqueue("refresh")
        lease = self.take()["lease"]
        self.assertTrue(mobile.report(lease, "running", {}))
        for _ in range(20):  # diez minutos de búsqueda con avisos periódicos
            self.now += 30
            self.assertTrue(mobile.report(lease, "running", {}))
        self.restart()
        self.assertEqual(mobile.status()["job"]["status"], "expired")
        self.assertTrue(mobile.report(lease, "running", {}))
        self.assertIsNone(self.take())
        self.assertTrue(mobile.report(lease, "done", {"new": 3, "otro": 9}))
        job = mobile.status()["job"]
        self.assertEqual((job["status"], job["result"]["new"]), ("done", 3))
        self.assertNotIn("otro", job["result"])
        self.assertFalse(mobile.report(lease, "running", {}))

    def test_old_or_unknown_lease_cannot_touch_a_new_request(self):
        mobile.enqueue("refresh")
        old = self.take()["lease"]
        self.assertTrue(mobile.report(old, "running", {}))
        self.now += 200
        mobile.enqueue("identify")
        for lease in (old, "x", ""):
            self.assertFalse(mobile.report(lease, "done", {}))
        self.assertEqual(mobile.status()["job"]["status"], "queued")

    def test_cancel_only_before_it_starts(self):
        mobile.enqueue("refresh")
        self.assertEqual(mobile.cancel()["job"]["status"], "cancelled")
        self.assertIsNone(self.take())
        mobile.enqueue("refresh")
        mobile.report(self.take()["lease"], "running", {})
        self.assertEqual(mobile.cancel()["job"]["status"], "running")

    def test_pc_runs_the_phone_request_end_to_end(self):
        cfg = {**db.get_settings(), "mobile_refresh_enabled": True}
        ran = []

        def start(kind, label, fn):  # las tareas reales corren en otro hilo
            return {"status": "done", "result": fn(lambda _: None)}

        with (mock.patch.dict(os.environ, ENV), mock.patch.object(config, "IS_CLOUD", True),
              mock.patch.object(db, "get_settings", return_value=cfg),
              mock.patch.object(db, "list_searches", return_value=[{"enabled": True, "sources": ["facebook"]}]),
              mock.patch.object(sync, "cloud_configured", return_value=("https://nube.invalid", "t")),
              mock.patch.object(sync, "sync_with_cloud", side_effect=lambda *a, **k: ran.append(k)),
              mock.patch.object(jobs, "start", side_effect=start), mock.patch.object(jobs, "busy", return_value=False),
              mock.patch.object(jobs, "refresh", side_effect=lambda *a, **k: ran.append(k) or {"new": 2, "found": 40})):
            phone = TestClient(server.app)
            self.assertEqual(phone.post("/api/mobile/request", json={"kind": "refresh"}).status_code, 401)
            self.assertEqual(phone.post(BASE + "/poll", json={"search": True, "idle": True}).status_code, 401)
            session = server.auth.create_session_token("prueba")[0]
            head = {"Cookie": f"{server.auth.COOKIE_NAME}={session}"}
            sent = phone.post("/api/mobile/request", json={"kind": "refresh"}, headers=head)
            self.assertEqual(sent.json()["job"]["status"], "queued")
            self.assertEqual(phone.post("/api/mobile/request", json={"kind": "borrar"}, headers=head).status_code, 422)
            pc = TestClient(server.app, headers={"X-Hub-Sync-Token": ENV["GUITAR_HUB_SYNC_TOKEN"]})
            mobile._process(pc, BASE, cfg)
            mobile._process(pc, BASE, cfg)  # la segunda pasada no encuentra nada que repetir
            job = phone.get("/api/job", headers=head).json()["mobile"]
        self.assertEqual((job["online"], job["job"]["status"], job["job"]["result"]["new"]), (True, "done", 2))
        self.assertEqual(ran[0], {"auto_sync": False})
        self.assertEqual((len(ran), ran[1]["radar_only"]), (2, True))

    def test_local_app_has_no_phone_endpoints(self):
        with mock.patch.object(config, "IS_CLOUD", False):
            client = TestClient(server.app)
            self.assertEqual(client.post("/api/mobile/request", json={"kind": "refresh"}).status_code, 404)

    def test_ai_turn_reaches_the_pc_once_and_offline_falls_back(self):
        ask = dict(system="s", schema=None, images=False, thinking=False, timeout=5, tools="", task="ask")
        with mock.patch.object(config, "IS_CLOUD", True):
            self.assertIsNone(ai_bridge.try_remote("hola", **ask))
            ai_bridge.heartbeat(True)
            self.assertIsNone(ai_bridge.try_remote("hola", **{**ask, "tools": "web"}))
            out = []
            t = mobile.threading.Thread(target=lambda: out.append(ai_bridge.try_remote("hola", **ask)))
            t.start()
            for _ in range(200):
                if job := ai_bridge.take():
                    break
                mobile.time.sleep(0.01)
            self.assertIsNone(ai_bridge.take())
            self.assertFalse(ai_bridge.finish("otro", "x", "m"))
            self.assertTrue(ai_bridge.finish(job["id"], "respuesta", "modelo"))
            t.join(5)
        self.assertEqual(out[0]["result"], "respuesta")
        with mock.patch.object(ranker, "_call_codex") as call:
            self.assertEqual(ai_bridge.answer({**job, "task": "otra"}), {})
            call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
