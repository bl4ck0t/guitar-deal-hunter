"""Pruebas de autenticación nube, sincronización PC ↔ Nube, Gemini API, PWA y flag Internacional."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from hub import auth, cloud_store, config, db, photos, ranker, server, sync


class _TempDbMixin:
    def _setup_temp_db(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._old_conn = db._conn
        self._old_db_path = db.DB_PATH
        self._old_data_dir = db.DATA_DIR
        self._old_photo_cache = photos.PHOTO_CACHE
        db._conn = None
        db.DATA_DIR = self._root
        db.DB_PATH = self._root / "test.db"
        photos.PHOTO_CACHE = self._root / "photos"
        db.conn()

    def _teardown_temp_db(self) -> None:
        if db._conn is not None:
            db._conn.close()
        db._conn = self._old_conn
        db.DB_PATH = self._old_db_path
        db.DATA_DIR = self._old_data_dir
        photos.PHOTO_CACHE = self._old_photo_cache
        self._tmp.cleanup()


class _FakeCursor:
    """Un Postgres de mentira: una fila por copia de la base y una por foto."""

    def __init__(self, store: dict):
        self.store = store
        self._res = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql: str, params=None):
        s = " ".join(sql.split()).lower()
        pictures = self.store.setdefault("photos", {})
        if s.startswith("select key, updated_at from hub_cloud_photos"):
            self._res = [(k, v[2]) for k, v in pictures.items()]
        elif s.startswith("select key, ctype, updated_at from hub_cloud_photos"):
            if self.store.get("photos_down"):
                raise RuntimeError("no contesta")
            self._res = [(k, v[0], v[2]) for k, v in pictures.items()]
        elif s.startswith("select key, data from hub_cloud_photos"):
            self.store["asked"] = self.store.get("asked", 0) + 1
            if self.store.get("photos_down"):
                raise RuntimeError("no contesta")
            self._res = [(k, pictures[k][1]) for k in params[0] if k in pictures]
        elif s.startswith("insert into hub_cloud_photos"):
            for i in range(0, len(params), 4):
                pictures[params[i]] = tuple(params[i + 1:i + 4])
                self.store["sent"] = self.store.get("sent", 0) + 1
        elif s.startswith("delete from hub_cloud_photos"):
            for k in params[0]:
                del pictures[k]
        elif s.startswith("select db_gzip, sha256, listings_count"):
            slot = "primary" if "'primary'" in s else "backup"
            row = self.store.get(slot)
            self._res = (row["blob"], row["sha"], row["listings_count"]) if row else None
        elif s.startswith("select size_bytes, listings_count"):
            row = self.store.get("primary")
            self._res = (row["size_bytes"], row["listings_count"]) if row else None
        elif s.startswith("insert into hub_cloud_state") and "'primary'" in s and params:
            self.store["primary"] = {
                "blob": params[0],
                "sha": params[1],
                "size_bytes": params[2],
                "listings_count": params[3],
            }

    def fetchone(self):
        return self._res

    fetchall = fetchone


class _FakeConn:
    def __init__(self, store: dict):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return _FakeCursor(self.store)

    def commit(self):
        pass


class AuthTests(unittest.TestCase):
    def setUp(self) -> None:
        auth._login_attempts.clear()

    def test_scrypt_hash_and_verify_credentials(self) -> None:
        pw_hash = auth.hash_password("SuperSecreta!2026")
        self.assertTrue(pw_hash.startswith("scrypt$"))
        env = {
            "GUITAR_HUB_USERNAME": "matias",
            "GUITAR_HUB_PASSWORD_HASH": pw_hash,
            "GUITAR_HUB_PASSWORD": "",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertTrue(auth.verify_credentials("matias", "SuperSecreta!2026"))
            self.assertTrue(auth.verify_credentials("MATIAS", "SuperSecreta!2026"))
            self.assertFalse(auth.verify_credentials("matias", "otra"))
            self.assertFalse(auth.verify_credentials("otro", "SuperSecreta!2026"))

    def test_fail_closed_without_password(self) -> None:
        env = {
            "GUITAR_HUB_USERNAME": "matias",
            "GUITAR_HUB_PASSWORD": "",
            "GUITAR_HUB_PASSWORD_HASH": "",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertFalse(auth.verify_credentials("matias", ""))
            self.assertFalse(auth.verify_credentials("matias", "cualquiera"))

    def test_session_cookie_sign_verify_and_tamper(self) -> None:
        with mock.patch.dict(os.environ, {"GUITAR_HUB_SESSION_SECRET": "test-secret-key-123"}, clear=False):
            tok, ttl = auth.create_session_token("matias", remember=True)
            self.assertEqual(ttl, 30 * 86400)
            self.assertEqual(auth.verify_session_token(tok), "matias")
            self.assertIsNone(auth.verify_session_token(tok + "x"))
            self.assertIsNone(auth.verify_session_token("invalid"))

    def test_rate_limit_blocks_after_max_attempts(self) -> None:
        ip = "203.0.113.5"
        for _ in range(auth._RATE_MAX):
            self.assertTrue(auth.check_rate_limit(ip))
        self.assertFalse(auth.check_rate_limit(ip))
        auth.clear_rate_limit(ip)
        self.assertTrue(auth.check_rate_limit(ip))

    def test_sync_token_validation(self) -> None:
        with mock.patch.dict(os.environ, {"GUITAR_HUB_SYNC_TOKEN": "tok-abc-999"}, clear=False):
            self.assertTrue(auth.verify_sync_token("tok-abc-999"))
            self.assertFalse(auth.verify_sync_token("tok-abc-998"))
            self.assertFalse(auth.verify_sync_token(None))


class CloudServerAndSyncTests(_TempDbMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._setup_temp_db()
        auth._login_attempts.clear()

    def tearDown(self) -> None:
        self._teardown_temp_db()

    def test_cloud_auth_middleware_and_pwa_endpoints(self) -> None:
        env = {
            "GUITAR_HUB_AUTH_REQUIRED": "1",
            "GUITAR_HUB_USERNAME": "matias",
            "GUITAR_HUB_PASSWORD": "mi-password-seguro",
            "GUITAR_HUB_SESSION_SECRET": "session-secret-xyz",
            "GUITAR_HUB_SYNC_TOKEN": "sync-secret-xyz",
        }
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(config, "IS_CLOUD", True), mock.patch.object(config, "INTERNATIONAL_ENABLED", False):
            client = TestClient(server.app)

            # Endpoints públicos de salud y PWA
            hz = client.get("/healthz")
            self.assertEqual(hz.status_code, 200)
            self.assertTrue(hz.json()["ok"])

            mf = client.get("/manifest.webmanifest")
            self.assertEqual(mf.status_code, 200)
            self.assertIn("Guitar Hub", mf.text)

            sw = client.get("/sw.js")
            self.assertEqual(sw.status_code, 200)
            self.assertNotIn("__APP_VERSION__", sw.text)
            self.assertIn(config.APP_VERSION, sw.text)

            me0 = client.get("/api/auth/me").json()
            self.assertTrue(me0["auth_required"])
            self.assertFalse(me0["authenticated"])

            # API y fotos protegidas: 401 sin cookie
            self.assertEqual(client.get("/api/listings").status_code, 401)
            self.assertEqual(client.get("/api/stats").status_code, 401)
            self.assertEqual(client.get("/img?u=https://example.com/a.jpg").status_code, 401)

            # Sync protegido por X-Hub-Sync-Token
            self.assertEqual(client.get("/api/sync/pull").status_code, 401)
            self.assertEqual(client.get("/api/sync/pull", headers={"X-Hub-Sync-Token": "bad"}).status_code, 401)
            pull_ok = client.get("/api/sync/pull", headers={"X-Hub-Sync-Token": "sync-secret-xyz"})
            self.assertEqual(pull_ok.status_code, 200)

            # Login incorrecto → 401; login correcto → 200 + cookie HttpOnly
            bad = client.post("/api/auth/login", json={"username": "matias", "password": "wrong"})
            self.assertEqual(bad.status_code, 401)

            ok = client.post("/api/auth/login", json={"username": "matias", "password": "mi-password-seguro", "remember": True})
            self.assertEqual(ok.status_code, 200)
            self.assertIn(auth.COOKIE_NAME, ok.cookies)

            me1 = client.get("/api/auth/me").json()
            self.assertTrue(me1["authenticated"])
            self.assertEqual(me1["username"], "matias")

            app_info = client.get("/api/app").json()
            self.assertTrue(app_info["cloud"])
            self.assertFalse(app_info["international_enabled"])
            self.assertTrue(app_info["auth_required"])

            # En modo cloud no permite correr Playwright ni exponer sync token en settings
            self.assertEqual(client.post("/api/refresh", json={}).status_code, 400)
            self.assertEqual(client.get("/api/settings").json()["cloud_sync_token"], "")

            # Logout revoca la cookie
            client.post("/api/auth/logout")
            self.assertEqual(client.get("/api/listings").status_code, 401)

    def test_two_way_sync_merges_notes_favorites_and_photo_blobs(self) -> None:
        # 1. Estado inicial en la nube (simula edición previa hecha desde el celular)
        db.upsert_listing({
            "source": "facebook",
            "external_id": "101",
            "url": "https://www.facebook.com/marketplace/item/101/",
            "title": "Ibanez RG570 Prestige",
            "price": 900000,
            "photos": ["https://scontent.fbcdn.net/v/rg570.jpg"],
        })
        db.update_listing("facebook:101", favorite=True, stage="interesa")
        db.add_note_entry("facebook:101", "user", "Le escribí desde el celular")

        # 2. Push gzipped desde PC con actualización del aviso + nueva miniatura WebP
        fake_webp = b"RIFF\x18\x00\x00\x00WEBPVP8 " + (b"x" * 400)
        pkey = photos.photo_key("https://scontent.fbcdn.net/v/rg570.jpg")
        pc_payload = {
            "listings": [{
                "id": "facebook:101",
                "source": "facebook",
                "external_id": "101",
                "url": "https://www.facebook.com/marketplace/item/101/",
                "title": "Ibanez RG570 Prestige Japan",
                "price": 850000,
                "currency": "CLP",
                "location": "Santiago",
                "description": "Impecable",
                "photos": ["https://scontent.fbcdn.net/v/rg570.jpg"],
                "attributes": {},
                "queries": ["ibanez prestige"],
                "first_seen": "2026-12-18T10:00:00+00:00",
                "last_seen": "2026-12-19T12:00:00+00:00",
                "price_history": [{"at": "2026-12-19T12:00:00+00:00", "price": 850000}],
                "has_detail": True,
                "favorite": False,  # PC no sabía del favorito marcado en el celular
                "hidden": False,
                "notes": "Nota del PC",
                "note_thread": [{"id": "n_pc1", "role": "user", "text": "Nota del PC", "at": "2026-12-18T11:00:00+00:00"}],
                "ai": {"score": 82, "verdict": "muy_buena", "std_name": "Ibanez RG570 Prestige"},
                "ai_score": 82.0,
                "ai_stale": False,
                "kind": "guitarra",
            }],
            "photos": [{"key": pkey, "ctype": "image/webp", "b64": base64.b64encode(fake_webp).decode("ascii")}],
            "models": [],
            "fichas": {},
            "searches": [],
            "trades": [],
            "settings": {"budget_max_clp": 1500000, "cloud_sync_token": "NO-DEBE-SINCRONIZARSE"},
        }
        gz = gzip.compress(json.dumps(pc_payload).encode("utf-8"))
        with mock.patch.dict(os.environ, {"GUITAR_HUB_AUTH_REQUIRED": "1", "GUITAR_HUB_SYNC_TOKEN": "tok-sync"}, clear=False):
            client = TestClient(server.app)
            res = client.post(
                "/api/sync/push",
                content=gz,
                headers={"X-Hub-Sync-Token": "tok-sync", "Content-Encoding": "gzip"},
            )
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual(body["listings"], 1)
            self.assertEqual(body["photos"], 1)

        # Verifica que el favorito, etapa y la nota del celular NO se perdieron
        row = db.get_listing("facebook:101")
        self.assertTrue(row["favorite"])
        self.assertEqual(row["stage"], "interesa")
        texts = [e["text"] for e in row["note_thread"]]
        self.assertIn("Le escribí desde el celular", texts)
        self.assertIn("Nota del PC", texts)

        # Verifica que el token local nunca se guardó en la nube
        self.assertEqual(db.get_settings().get("cloud_sync_token"), "")

        # Verifica que la miniatura WebP quedó en photo_blobs y photos.fetch_cached la sirve al disco sin internet
        cached = photos.fetch_cached("https://scontent.fbcdn.net/v/rg570.jpg")
        self.assertIsNotNone(cached)
        path, ctype = cached
        self.assertEqual(ctype, "image/webp")
        self.assertEqual(path.read_bytes(), fake_webp)

        # Verifica pull hacia PC
        pull = sync.export_pull_payload()
        self.assertEqual(len(pull["edits"]), 1)
        self.assertIn(pkey, pull["existing_photo_keys"])

        # La nube informa qué recibió: el PC no vuelve a subir ese aviso aunque una búsqueda lo haya visto de nuevo.
        item = pc_payload["listings"][0]
        self.assertEqual(pull["received"], {"facebook:101": sync.listing_hash({**item, "last_seen": "2027", "queries": []})})
        self.assertNotEqual(sync.listing_hash(item), sync.listing_hash({**item, "price": 1}))
        with mock.patch.object(cloud_store, "save_now", return_value=True):
            sync.apply_push_payload({"listings": [], "last_seen": {"facebook:101": "2026-12-20T00:00:00+00:00", "x": "2026"}})
        self.assertEqual(db.get_listing("facebook:101")["last_seen"], max(row["last_seen"], "2026-12-20T00:00:00+00:00"))

    def test_cloud_store_snapshot_produces_valid_sqlite_gzip(self) -> None:
        blob, sha, raw_size = cloud_store._snapshot_bytes(db.conn())
        raw = gzip.decompress(blob)
        self.assertEqual(len(raw), raw_size)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), sha)
        self.assertTrue(raw.startswith(b"SQLite format 3\x00"))

    def _cloud(self, postgres: str = "") -> dict:
        """Un respaldo vacío, y la app como si corriera en la nube."""
        store: dict = {}
        self.enterContext(mock.patch.multiple(cloud_store, _last_sha=None, _last_error=None, _connected_ok=False, _restored=False, _restore_failed=False, _last_saved_at=None,
                                              _last_saved_listings=0, _last_backup_at=0.0, _saved_photos=None, _photos_unread=False, _photos_wait=0.0))
        self.enterContext(mock.patch.dict(os.environ, {"DATABASE_URL": postgres or "postgresql://u:p@host:5432/postgres"}))
        self.enterContext(mock.patch.object(cloud_store, "schedule_save"))
        if not postgres:
            self.enterContext(mock.patch.object(cloud_store, "_connect", side_effect=lambda: _FakeConn(store)))
        return store

    def _restart(self) -> None:
        """La nube se durmió: el disco se borra y todo vuelve desde el respaldo."""
        db._conn.close()
        db._conn = None
        db.DB_PATH = self._root / f"{db.DB_PATH.stem}-otra.db"
        db.conn()

    def test_photos_are_backed_up_once_and_come_back_when_somebody_looks(self) -> None:
        store = self._cloud()
        db.upsert_listing({"source": "facebook", "external_id": "1", "url": "https://www.facebook.com/marketplace/item/1/", "title": "Ibanez RG", "price": 1, "photos": []})
        names = [f"p{i:02}" for i in range(30)] + ["setup:1.webp"]
        db.save_photo_blobs([(k, "image/webp", k.encode() * 200) for k in names])
        self.assertTrue(cloud_store.save_now(force=True))
        self.assertTrue(cloud_store.save_now(force=True))
        self.assertEqual((sorted(store["photos"]), store["sent"]), (names, 31), "cada foto viaja una sola vez")
        self.assertFalse(cloud_store.save_now(), "sin cambios no se guarda de nuevo")
        copy = self._root / "copia.db"
        copy.write_bytes(gzip.decompress(store["primary"]["blob"]))
        with contextlib.closing(sqlite3.connect(copy)) as c:
            self.assertEqual([c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("listings", "photo_blobs")], [1, 0], "la copia de la base va sin fotos")

        self._restart()
        self.assertEqual((db.existing_photo_blob_keys(), store.get("asked")), (set(names), None), "vuelve la lista, así el PC no las manda de nuevo")
        self.assertTrue(cloud_store.save_now(force=True))
        self.assertEqual((store["sent"], len(store["photos"])), (31, 31), "las que aún no se miran siguen en el respaldo")
        self.assertEqual(db.get_photo_blob("setup:1.webp"), (b"setup:1.webp" * 200, "image/webp"))
        for k in names:
            self.assertEqual(db.get_photo_blob(k), (k.encode() * 200, "image/webp"))
        self.assertEqual(store["asked"], 2, "llegan de a 16")
        self.assertIsNone(db.get_photo_blob("no existe"))

        db.conn().execute("DELETE FROM photo_blobs WHERE key='p00'")
        db.conn().commit()
        self.assertTrue(cloud_store.save_now(force=True))
        self.assertNotIn("p00", store["photos"])

    @unittest.skipUnless(os.environ.get("HUB_TEST_POSTGRES"), "necesita un Postgres (corre en GitHub)")
    def test_backup_in_a_real_postgres(self) -> None:
        self._cloud(os.environ["HUB_TEST_POSTGRES"])
        with cloud_store._connect() as c:
            c.execute("DROP TABLE IF EXISTS hub_cloud_state, hub_cloud_photos")
        db.upsert_listing({"source": "facebook", "external_id": "1", "url": "https://www.facebook.com/marketplace/item/1/", "title": "Ibanez RG", "price": 1, "photos": []})
        photos_ = {f"p{i:02}": os.urandom(900) for i in range(45)}
        db.save_photo_blobs([(k, "image/webp", data) for k, data in photos_.items()])

        def save() -> int:
            self.assertTrue(cloud_store.save_now(force=True), cloud_store.status()["last_error"])
            with cloud_store._connect() as c:
                return c.execute("SELECT count(*) FROM hub_cloud_photos").fetchone()[0]

        self.assertEqual((save(), save()), (45, 45))
        self._restart()
        self.assertEqual((db.existing_photo_blob_keys(), len(db.list_listings())), (set(photos_), 1))
        self.assertEqual(save(), 45)
        self.assertEqual({k: db.get_photo_blob(k)[0] for k in photos_}, photos_)
        with mock.patch.object(db, "now", return_value="2099-01-01T00:00:00+00:00"):  # la misma foto cambiada más tarde
            db.save_photo_blobs([("p01", "image/webp", b"otra" * 200)])
        db.conn().execute("DELETE FROM photo_blobs WHERE key='p00'")
        db.conn().commit()
        self.assertEqual(save(), 44)
        self._restart()
        self.assertEqual(db.get_photo_blob("p01")[0], b"otra" * 200)

    def test_photos_survive_a_backup_that_does_not_answer(self) -> None:
        store = self._cloud()
        db.save_photo_blobs([("una", "image/webp", b"a" * 900), ("dos", "image/webp", b"b" * 900)])
        self.assertTrue(cloud_store.save_now(force=True, allow_empty=True))
        self._restart()
        store["photos_down"] = True
        self.assertIsNone(db.get_photo_blob("una"))
        self.assertIsNone(db.get_photo_blob("dos"))
        self.assertEqual((store["asked"], db.existing_photo_blob_keys()), (1, {"una", "dos"}), "no insiste con cada foto, y no las da por perdidas")
        self._restart()  # y si al arrancar no se pudo leer la lista, o ni siquiera conectar, guardar no las borra del respaldo
        self.assertEqual(db.existing_photo_blob_keys(), set())
        self.assertTrue(cloud_store.save_now(force=True, allow_empty=True))
        self.assertEqual(set(store["photos"]), {"una", "dos"})
        with mock.patch.object(cloud_store, "_connect", side_effect=RuntimeError("caído")), mock.patch.object(cloud_store.time, "sleep"):
            self._restart()
        self.assertTrue(cloud_store.save_now(force=True, allow_empty=True))
        self.assertEqual(set(store["photos"]), {"una", "dos"})
        store["photos_down"] = False
        self._restart()
        del store["photos"]["una"]
        cloud_store._photos_wait = 0.0
        self.assertIsNone(db.get_photo_blob("una"))
        self.assertEqual(db.existing_photo_blob_keys(), {"dos"}, "la que ya no está se le pide de nuevo al PC")

    def test_a_backup_from_before_brings_its_photos_inside(self) -> None:
        store = self._cloud()
        db.save_photo_blobs([("portada", "image/webp", b"a" * 900)])
        old = self._root / "antes.db"
        with contextlib.closing(sqlite3.connect(old)) as c:
            db.conn().backup(c)
        raw = old.read_bytes()
        store["primary"] = {"blob": gzip.compress(raw), "sha": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw), "listings_count": 0}
        self._restart()
        self.assertEqual(db.get_photo_blob("portada"), (b"a" * 900, "image/webp"))
        self.assertTrue(cloud_store.save_now(force=True, allow_empty=True))
        self.assertEqual(list(store["photos"]), ["portada"])

    def test_the_phone_is_served_while_the_cloud_receives(self) -> None:
        async def run() -> float:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://testserver") as c:
                push = asyncio.create_task(c.post("/api/sync/push", json={}))
                await asyncio.sleep(.05)
                start = time.monotonic()
                await c.get("/healthz")
                waited = time.monotonic() - start
                self.assertEqual((await push).json(), {"ok": True})
                return waited
        with mock.patch.object(sync, "apply_push_payload", side_effect=lambda _p: time.sleep(.6) or {"ok": True}):
            self.assertLess(asyncio.run(run()), .4)

    def test_cloud_store_retries_restore_blocks_empty_overwrite_and_sanitizes_errors(self) -> None:
        # Prepara un snapshot válido con 1 aviso para simular respaldo remoto en Supabase.
        db.upsert_listing({
            "source": "facebook",
            "external_id": "999",
            "url": "https://www.facebook.com/marketplace/item/999/",
            "title": "Ibanez Prestige RG652",
            "price": 1100000,
            "photos": [],
        })
        blob, sha, raw_size = cloud_store._snapshot_bytes(db.conn())

        remote_store = {
            "primary": {"blob": blob, "sha": sha, "size_bytes": raw_size, "listings_count": 1},
        }
        calls = {"n": 0}

        def _flaky_connect():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("fallo temporal en postgresql://user:SECRETO@host/db")
            return _FakeConn(remote_store)

        old_state = (
            cloud_store._last_sha,
            cloud_store._last_error,
            cloud_store._connected_ok,
            cloud_store._restored,
            cloud_store._restore_failed,
            cloud_store._last_saved_listings,
        )
        try:
            with mock.patch.dict(os.environ, {"DATABASE_URL": "postgresql://u:p@host:5432/postgres"}, clear=False):
                # 1. Reintento exitoso en el 2do intento
                restore_target = self._root / "restored.db"
                with mock.patch.object(cloud_store, "_connect", side_effect=_flaky_connect):
                    ok = cloud_store.restore_if_configured(restore_target, retries=2, retry_delay=0.0)
                self.assertTrue(ok)
                self.assertEqual(calls["n"], 2)
                self.assertTrue(cloud_store.status()["ok"])
                self.assertTrue(cloud_store.status()["restored"])

                # 2. Protección anti-borrado: una BD local vacía (0 avisos) NO puede pisar el primary remoto
                empty_conn = sqlite3.connect(":memory:")
                empty_conn.executescript(db.SCHEMA)
                with mock.patch.object(cloud_store, "_connect", side_effect=lambda: _FakeConn(remote_store)):
                    saved_empty = cloud_store.save_now(empty_conn, force=True)
                empty_conn.close()
                self.assertFalse(saved_empty)
                self.assertEqual(remote_store["primary"]["listings_count"], 1)

                # 3. Si fallan todos los reintentos, marca restore_failed, sanitiza credenciales y bloquea guardado automático
                def _always_fail():
                    raise RuntimeError("connect failed for postgresql://postgres.abc:SuperSecretPass@host/postgres")

                with mock.patch.object(cloud_store, "_connect", side_effect=_always_fail):
                    ok2 = cloud_store.restore_if_configured(restore_target, retries=2, retry_delay=0.0)
                self.assertFalse(ok2)
                st = cloud_store.status()
                self.assertFalse(st["ok"])
                self.assertTrue(st["restore_failed"])
                self.assertNotIn("SuperSecretPass", st["last_error"] or "")
                self.assertIn("postgresql://***", st["last_error"] or "")

                # Guardado automático (force=False) se omite mientras restore_failed=True
                with mock.patch.object(cloud_store, "_connect") as m_conn:
                    self.assertFalse(cloud_store.save_now(db.conn(), force=False))
                    self.assertFalse(m_conn.called)

                # Un sync explícito force=True con datos SÍ persiste y limpia restore_failed
                with mock.patch.object(cloud_store, "_connect", side_effect=lambda: _FakeConn(remote_store)):
                    self.assertTrue(cloud_store.save_now(db.conn(), force=True))
                self.assertTrue(cloud_store.status()["ok"])
                self.assertFalse(cloud_store.status()["restore_failed"])
        finally:
            (
                cloud_store._last_sha,
                cloud_store._last_error,
                cloud_store._connected_ok,
                cloud_store._restored,
                cloud_store._restore_failed,
                cloud_store._last_saved_listings,
            ) = old_state

    def test_sync_client_raises_loudly_when_cloud_db_fails_to_persist(self) -> None:
        db.update_settings({
            "cloud_url": "https://example.onrender.com",
            "cloud_sync_token": "tok-123",
        })
        fake_pull = mock.Mock(status_code=200)
        fake_pull.json.return_value = {
            "edits": [],
            "model_prefs": [],
            "settings": {},
            "existing_photo_keys": [],
            "cloud_db": {"enabled": True, "ok": False, "last_error": "tenant/user not found"},
        }
        fake_push = mock.Mock(status_code=200)
        fake_push.json.return_value = {
            "ok": True,
            "listings": 5,
            "photos": 0,
            "cloud_db_enabled": True,
            "persisted_cloud_db": False,
            "cloud_db_error": "(ENOTFOUND) tenant/user not found",
        }
        fake_client = mock.MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.get.return_value = fake_pull
        fake_client.post.return_value = fake_push
        with mock.patch.object(config, "IS_CLOUD", False), \
             mock.patch("httpx.Client", return_value=fake_client):
            with self.assertRaises(RuntimeError) as ctx:
                sync.sync_with_cloud()
        self.assertIn("Supabase Postgres", str(ctx.exception))
        self.assertIn("tenant/user not found", str(ctx.exception))

    def test_versioned_web_app_and_service_worker_use_the_same_assets(self) -> None:
        client = TestClient(server.app)
        root = server._UI_ROOT
        page = client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.text, client.get(root + "index.html").text)
        worker = client.get("/sw.js")
        self.assertIn(server._UI_VERSION, worker.text)
        self.assertNotIn("__APP_VERSION__", worker.text)
        self.assertIn("no-cache", worker.headers["cache-control"])
        for asset in ("app.js", "styles.css", "lightbox.css", "manifest.webmanifest"):
            self.assertIn(root + asset, page.text)
        for icon in client.get(root + "manifest.webmanifest").json()["icons"]:
            self.assertTrue(icon["src"].startswith(root))
        for asset in ("app.js", "device-cache.js", "ranking.js", "lightbox.js", "styles.css",
                      "lightbox.css", "manifest.webmanifest", "apple-touch-icon.png", "icon-192.png", "icon-512.png"):
            self.assertIn(f'"{asset}"', worker.text)
            response = client.get(root + asset)
            self.assertEqual(response.status_code, 200, asset)
            self.assertNotIn("text/html", response.headers["content-type"])

    def test_etag_304_not_modified_and_photo_cache_headers(self) -> None:
        client = TestClient(server.app)
        r1 = client.get("/api/listings?scope=local")
        self.assertEqual(r1.status_code, 200)
        etag1 = r1.headers.get("etag")
        self.assertTrue(etag1 and etag1.startswith('W/"'))

        # Sin cambios en la BD → 304 Not Modified sin cuerpo
        r2 = client.get("/api/listings?scope=local", headers={"If-None-Match": etag1})
        self.assertEqual(r2.status_code, 304)

        self.assertEqual(r2.content, b"")
        for url in ("/api/listings?scope=local&q=ibanez", "/api/stats?scope=local"):
            other = client.get(url, headers={"If-None-Match": etag1})
            self.assertEqual(other.status_code, 200)
            self.assertNotEqual(other.headers["etag"], etag1)

        # Tras una escritura en SQLite → ETag cambia y devuelve 200 con el nuevo aviso
        db.upsert_listing({
            "source": "facebook",
            "external_id": "etag-1",
            "url": "https://www.facebook.com/marketplace/item/etag-1/",
            "title": "Ibanez J.Custom RG8570",
            "price": 2400000,
            "photos": [],
        })
        r3 = client.get("/api/listings?scope=local", headers={"If-None-Match": etag1})
        self.assertEqual(r3.status_code, 200)
        self.assertNotEqual(r3.headers.get("etag"), etag1)
        self.assertEqual(len(r3.json()), 1)

        # Service Worker incluye caché de fotos y limpieza al cerrar sesión
        sw = client.get("/sw.js")
        self.assertEqual(sw.status_code, 200)
        self.assertIn("PHOTO_CACHE", sw.text)
        self.assertIn("CLEAR_PRIVATE_CACHES", sw.text)


class GeminiCloudApiTests(unittest.TestCase):
    def test_gemini_schema_handles_nullable_types_and_arrays(self) -> None:
        g = ranker._gemini_schema(ranker.NOTE_RESCORE_SCHEMA)
        self.assertEqual(g["type"], "OBJECT")
        self.assertEqual(g["properties"]["x"]["type"], "STRING")
        self.assertTrue(g["properties"]["x"]["nullable"])
        self.assertEqual(g["properties"]["aplicar_a"]["type"], "ARRAY")
        self.assertEqual(g["properties"]["aplicar_a"]["items"]["type"], "INTEGER")

    def test_call_gemini_api_parses_structured_output(self) -> None:
        fake_resp = mock.Mock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "candidates": [{
                "content": {
                    "parts": [{"text": json.dumps({"respuesta": "Bajé 10 pts por el diseño.", "g": -10})}]
                }
            }]
        }
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key-123"}, clear=False), \
             mock.patch("httpx.post", return_value=fake_resp) as m_post:
            res = ranker._call_gemini_api(
                "hola",
                model="gemini-4-hydrogen-low",
                system="sistema",
                schema={"type": "object", "properties": {"respuesta": {"type": "string"}, "g": {"type": "number"}}},
                task="quick",
            )
        self.assertTrue(m_post.called)
        self.assertEqual(res["structured_output"]["g"], -10)
        self.assertIn("Bajé 10 pts", res["structured_output"]["respuesta"])

    def test_gemini_api_discovers_live_model_when_defaults_404(self) -> None:
        old_dead = dict(ranker._gemini_dead_models)
        old_work = dict(ranker._gemini_working_model)
        old_disc = ranker._gemini_discovered
        ranker._gemini_dead_models.clear()
        ranker._gemini_working_model.clear()
        ranker._gemini_discovered = (0.0, [])
        try:
            def _fake_post(url, **kwargs):
                if "gemini-9-flash" in url:
                    ok = mock.Mock(status_code=200)
                    ok.json.return_value = {"candidates": [{"content": {"parts": [{"text": "OK desde modelo nuevo"}]}}]}
                    return ok
                dead = mock.Mock(status_code=404, text='{"error":{"code":404,"message":"no longer available"}}')
                return dead

            fake_models = mock.Mock(status_code=200)
            fake_models.json.return_value = {
                "models": [
                    {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-9-flash", "supportedGenerationMethods": ["generateContent"]},
                ]
            }
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key-123"}, clear=False), \
                 mock.patch("httpx.post", side_effect=_fake_post), \
                 mock.patch("httpx.get", return_value=fake_models) as m_get:
                res = ranker._call_gemini_api("hola", model="gemini-helium-medium", system="sys", task="ask")
            self.assertTrue(m_get.called)
            self.assertEqual(res["_model"], "gemini-9-flash")
            self.assertEqual(res["result"], "OK desde modelo nuevo")
            self.assertIn("gemini-3.5-flash", ranker._gemini_dead_models)
        finally:
            ranker._gemini_dead_models.clear()
            ranker._gemini_dead_models.update(old_dead)
            ranker._gemini_working_model.clear()
            ranker._gemini_working_model.update(old_work)
            ranker._gemini_discovered = old_disc

    def test_international_disabled_by_default(self) -> None:
        self.assertFalse(config.INTERNATIONAL_ENABLED)


class AndroidApkDeliveryTests(unittest.TestCase, _TempDbMixin):
    def setUp(self) -> None:
        self._setup_temp_db()
        self._old_cfg_data = config.DATA_DIR
        config.DATA_DIR = self._root

    def tearDown(self) -> None:
        config.DATA_DIR = self._old_cfg_data
        self._teardown_temp_db()

    def test_apk_upload_info_and_authenticated_download(self) -> None:
        env = {
            "GUITAR_HUB_MODE": "cloud",
            "GUITAR_HUB_USERNAME": "matias",
            "GUITAR_HUB_PASSWORD": "secret-password-99",
            "GUITAR_HUB_SESSION_SECRET": "session-secret-xyz",
            "GUITAR_HUB_SYNC_TOKEN": "sync-secret-token-123456",
        }
        fake_apk = b"PK\x03\x04" + b"0" * 2048
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(config, "IS_CLOUD", True), \
             mock.patch.object(cloud_store, "enabled", return_value=False):
            client = TestClient(server.app)
            # Sin APK aún
            r0 = client.get("/api/app/apk/info")
            self.assertEqual(r0.status_code, 200)
            self.assertFalse(r0.json()["available"])

            # Subida sin sync token → 401
            self.assertEqual(client.post("/api/app/apk", content=fake_apk).status_code, 401)
            # Subida con archivo inválido (no ZIP/APK) → 400
            r_bad = client.post("/api/app/apk", content=b"not-an-apk" * 200, headers={"X-Hub-Sync-Token": env["GUITAR_HUB_SYNC_TOKEN"]})
            self.assertEqual(r_bad.status_code, 400)
            # Subida válida con sync token
            r_up = client.post(
                "/api/app/apk",
                content=fake_apk,
                headers={"X-Hub-Sync-Token": env["GUITAR_HUB_SYNC_TOKEN"], "X-App-Version": "1.0.7"},
            )
            self.assertEqual(r_up.status_code, 200)
            self.assertEqual(r_up.json()["version"], "1.0.7")

            # Info pública muestra disponible
            r_info = client.get("/api/app/apk/info")
            self.assertTrue(r_info.json()["available"])
            self.assertEqual(r_info.json()["version"], "1.0.7")

            # Descarga sin login → 401
            self.assertEqual(client.get("/download/guitar-hub.apk").status_code, 401)

            # Con login → 200 + APK binario
            self.assertEqual(
                client.post("/api/auth/login", json={"username": "matias", "password": "secret-password-99"}).status_code,
                200,
            )
            r_dl = client.get("/download/guitar-hub.apk")
            self.assertEqual(r_dl.status_code, 200)
            self.assertEqual(r_dl.headers["content-type"], "application/vnd.android.package-archive")
            self.assertEqual(r_dl.content, fake_apk)

    def test_permuta_photo_restores_from_cloud_photo_blobs(self) -> None:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (32, 32), (80, 120, 200)).save(buf, "WEBP")
        webp_bytes = buf.getvalue()
        db.save_photo_blobs([("permuta:1/5.jpg", "image/webp", webp_bytes)])

        client = TestClient(server.app)
        r_img = client.get("/img", params={"u": "https://permuta.local/1/5.jpg"})
        self.assertEqual(r_img.status_code, 200)
        self.assertEqual(r_img.headers["content-type"], "image/webp")
        self.assertEqual(r_img.content, webp_bytes)

        r_trade = client.get("/api/trades/1/fotos/5.jpg")
        self.assertEqual(r_trade.status_code, 200)
        self.assertEqual(r_trade.headers["content-type"], "image/webp")

    def test_ios_mobileconfig_requires_auth_and_returns_valid_webclip_plist(self) -> None:
        import plistlib

        env = {
            "GUITAR_HUB_MODE": "cloud",
            "GUITAR_HUB_USERNAME": "matias",
            "GUITAR_HUB_PASSWORD": "secret-password-99",
            "GUITAR_HUB_SESSION_SECRET": "session-secret-xyz",
            "GUITAR_HUB_SYNC_TOKEN": "sync-secret-token-123456",
        }
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(config, "IS_CLOUD", True):
            client = TestClient(server.app)
            self.assertEqual(client.get("/download/guitar-hub.mobileconfig").status_code, 401)
            self.assertEqual(
                client.post("/api/auth/login", json={"username": "matias", "password": "secret-password-99"}).status_code,
                200,
            )
            r = client.get(
                "/download/guitar-hub.mobileconfig",
                headers={"x-forwarded-proto": "https", "x-forwarded-host": "guitar-hub-rn7d.onrender.com"},
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["content-type"], "application/x-apple-aspen-config")
            pl = plistlib.loads(r.content)
            self.assertEqual(pl["PayloadType"], "Configuration")
            clip = pl["PayloadContent"][0]
            self.assertEqual(clip["PayloadType"], "com.apple.webClip.managed")
            self.assertTrue(clip["FullScreen"])
            self.assertTrue(clip["IsRemovable"])
            self.assertEqual(clip["Label"], "Guitar Hub")
            self.assertEqual(clip["URL"], "https://guitar-hub-rn7d.onrender.com/")
            self.assertTrue(isinstance(clip.get("Icon"), bytes) and len(clip["Icon"]) > 1000)


if __name__ == "__main__":
    unittest.main()
