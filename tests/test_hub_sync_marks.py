"""Un PC y una nube de verdad (dos bases aparte) que se sincronizan: gana siempre el cambio más nuevo."""
from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

from hub import cambios, cloud_store, config, db, jobs, misetup, photos, ranker, server, sync, trade


def picture(color=(180, 40, 40)) -> bytes:
    im = Image.effect_noise((320, 240), 60).convert("RGB")
    im.paste(color, (40, 40, 200, 200))
    out = io.BytesIO()
    im.save(out, "JPEG")
    return out.getvalue()


def data_url(data: bytes) -> str:
    import base64
    return "data:image/jpeg;base64," + base64.b64encode(data).decode()


class Device:
    """Un equipo con su propia base y su propia carpeta."""

    def __init__(self, root: Path, cloud: bool):
        self.root, self.cloud, self.conn, self.revision = root, cloud, None, 0
        root.mkdir()

    @contextmanager
    def on(self, locked: bool = False):
        """Trabaja con este equipo. `locked`: como llega una petición de afuera, que necesita el token."""
        with mock.patch.multiple(db, _conn=self.conn, DATA_DIR=self.root, DB_PATH=self.root / "hub.db", _revision=self.revision), \
                mock.patch.multiple(config, IS_CLOUD=self.cloud, DATA_DIR=self.root), \
                mock.patch.object(misetup, "_photo_dir", lambda: self.root / "setup"), \
                mock.patch.object(trade, "PHOTO_DIR", self.root / "permutas"), \
                mock.patch.object(photos, "PHOTO_CACHE", self.root / "photos"), \
                mock.patch.object(server.auth, "auth_required", lambda: locked):
            db.conn()
            try:
                yield TestClient(server.app)
            finally:
                self.conn, self.revision = db._conn, db._revision


class Wire:
    """Reemplaza a httpx.Client: lo que el PC pide lo responde la otra base."""

    def __init__(self, cloud: Device):
        self.cloud, self.sent = cloud, []

    def __call__(self, **_kw):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def _answer(self, method: str, url: str, **kw):
        with self.cloud.on(locked=True) as client:
            res = client.request(method, url.split("cloud.test", 1)[1], **kw)
        return mock.Mock(status_code=res.status_code, content=res.content, text=res.text, json=lambda: json.loads(res.content))

    def get(self, url, **kw):
        return self._answer("GET", url, **kw)

    def post(self, url, content=b"", **kw):
        self.sent.append(json.loads(gzip.decompress(content)))
        return self._answer("POST", url, content=content, **kw)


def ad(n: int, **extra) -> dict:
    return {"source": "facebook", "external_id": str(n), "url": f"https://www.facebook.com/marketplace/item/{n}/", "title": f"Ibanez RG57{n} Prestige", "price": 900000,
            "photos": [], "location": "Santiago", **extra}


AI = {"score": 70, "verdict": "buena", "brand": "Ibanez", "model": "RG570 Prestige", "std_name": "Ibanez RG570 Prestige", "headline": "Buena", "pros": [], "cons": [], "flags": [],
      "questions": [], "parts": {"cal": 7.0, "niv": 8.0, "base": 900000, "est": 8.0, "riesgo": 0.0, "nota": 0.0, "tope": None, "sin_permuta": False}}


class SyncMarksTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pc, self.phone = Device(Path(tmp.name) / "pc", False), Device(Path(tmp.name) / "nube", True)
        self.addCleanup(lambda: [d.conn.close() for d in (self.pc, self.phone) if d.conn])
        self.enterContext(mock.patch.dict("os.environ", {"GUITAR_HUB_SYNC_TOKEN": "x", "GUITAR_HUB_CLOUD_URL": "", "DATABASE_URL": ""}))
        self.enterContext(mock.patch.object(cloud_store, "save_now", return_value=True))
        self.enterContext(mock.patch.object(cloud_store, "schedule_save"))
        self.enterContext(mock.patch.object(sync.photos, "_ssl_context", return_value=None))
        self.enterContext(mock.patch.object(jobs.fichas, "dollar", return_value=950.0))
        self.clock = 0
        self.enterContext(mock.patch.object(db, "datetime", mock.Mock(wraps=db.datetime, now=self._now)))
        with self.pc.on():
            db.update_settings({"cloud_url": "https://cloud.test", "cloud_sync_token": "x", "budget_max_clp": 1_000_000, "my_guitars": [], "my_roles": []})
            for n in (1, 2, 3):
                db.upsert_listing(ad(n))
                db.update_listing(f"facebook:{n}", ai=AI, ai_score=70.0, ai_stale=False)
        self.wire = Wire(self.phone)
        self.enterContext(mock.patch.multiple(sync, _sent="", _last=0.0, _retry_at=0.0))
        self.sync()

    def _now(self, tz=None):
        """Cada consulta a la hora avanza un segundo: el orden de los cambios queda claro."""
        import datetime as real
        self.clock += 1
        return real.datetime(2026, 12, 22, tzinfo=real.timezone.utc) + real.timedelta(seconds=self.clock)

    def sync(self, **kw) -> dict:
        with self.pc.on(), mock.patch.object(sync.httpx, "Client", self.wire):
            return sync.sync_with_cloud(**kw)

    def send(self, now: bool = False) -> bool:
        with self.pc.on(), mock.patch.object(sync.httpx, "Client", self.wire):
            return sync.send_new(now)

    def score_on_phone(self, n: int) -> float:
        with self.phone.on():
            return db.get_listing(f"facebook:{n}")["ai_score"]

    def test_new_things_reach_the_phone_without_being_asked(self) -> None:
        self.assertFalse(self.send(now=True), "recién sincronizado: no hay nada que mandar")
        with self.pc.on():
            db.update_listing("facebook:1", ai_score=88.0)
        self.assertFalse(self.send(), "lo que editas a mano se junta unos minutos")
        self.assertTrue(self.send(now=True), "al terminar una tarea o cerrar la app sale al tiro")
        self.assertEqual(self.score_on_phone(1), 88.0)
        self.assertFalse(self.send(now=True))
        with self.pc.on():
            db.update_listing("facebook:1", ai_score=89.0)
            sync._last -= sync.EVERY
        self.assertTrue(self.send(), "pasados los minutos sale solo")
        with self.pc.on():
            db.update_settings({"cloud_auto_sync": False})
        self.assertFalse(self.send(now=True), "apagado en Ajustes no manda nada")

    def test_what_changes_while_sending_goes_in_the_next_one(self) -> None:
        first = self.wire.post

        def late(url, content=b"", **kw):
            db.update_listing("facebook:2", ai_score=91.0)  # una tarea sigue trabajando en el PC
            return first(url, content=content, **kw)
        with self.pc.on():
            db.update_listing("facebook:1", ai_score=90.0)
        with mock.patch.object(self.wire, "post", late):
            self.assertTrue(self.send(now=True))
        self.assertEqual((self.score_on_phone(1), self.score_on_phone(2)), (90.0, 70.0))
        self.assertTrue(self.send(now=True))
        self.assertEqual(self.score_on_phone(2), 91.0)
        self.assertFalse(self.send(now=True))

    def test_a_cloud_that_does_not_answer_is_not_asked_all_the_time(self) -> None:
        with self.pc.on():
            db.update_listing("facebook:1", ai_score=66.0)
        with mock.patch.object(self.wire, "get", side_effect=sync.httpx.ConnectError("sin internet")) as get, \
                mock.patch.object(config, "note") as note:
            self.assertFalse(self.send(now=True))
            self.assertFalse(self.send(now=True))
        self.assertEqual((get.call_count, note.call_count), (1, 1))
        self.sync()  # el botón no espera
        self.assertEqual(self.score_on_phone(1), 66.0)

    def test_every_task_announces_its_end(self) -> None:
        sync.task_done.clear()
        jobs.start("prueba", "Prueba", lambda log: {})
        self.assertTrue(sync.task_done.wait(5))
        sync.task_done.clear()

    def both(self, read):
        out = []
        for d in (self.pc, self.phone):
            with d.on():
                out.append(read())
        return out

    def test_why_you_discarded_travels_and_clears_when_you_recover_it(self) -> None:
        read = lambda: (db.get_listing("facebook:2")["hidden"], db.get_listing("facebook:2")["hidden_why"])
        with self.phone.on() as app:
            self.assertEqual(app.patch("/api/listings/facebook:2", json={"hidden": True, "hidden_why": "otra"}).status_code, 422)
            app.patch("/api/listings/facebook:2", json={"hidden": True, "hidden_why": "no_resulto"})
        self.sync()
        self.assertEqual(self.both(read), [(True, "no_resulto")] * 2)
        with self.pc.on() as app:
            app.patch("/api/listings/facebook:2", json={"hidden": False})
        self.sync()
        self.assertEqual(self.both(read), [(False, None)] * 2)

    def test_listing_without_reason_keeps_its_fingerprint(self) -> None:
        self.assertEqual(sync.listing_hash({"id": "a", "hidden_why": None}), sync.listing_hash({"id": "a"}))  # no se vuelve a subir todo

    def test_what_you_undo_on_one_side_does_not_come_back(self) -> None:
        with self.pc.on() as app:
            app.patch("/api/listings/facebook:1", json={"favorite": True, "stage": "interesa", "is_guitar": True})
            app.patch("/api/listings/facebook:2", json={"hidden": True})
        self.sync()
        with self.phone.on() as app:
            self.assertEqual((db.get_listing("facebook:1")["favorite"], db.get_listing("facebook:2")["hidden"]), (True, True))
            app.patch("/api/listings/facebook:1", json={"favorite": False, "stage": ""})
            app.patch("/api/listings/facebook:2", json={"hidden": False})
        self.sync()
        for one, two in [self.both(lambda: db.get_listing("facebook:1")), ]:
            self.assertEqual([(x["favorite"], x["stage"], x["kind_user"]) for x in (one, two)], [(False, None, "guitarra")] * 2)
        self.assertEqual(self.both(lambda: db.get_listing("facebook:2")["hidden"]), [False, False])
        with self.pc.on() as app:  # y al revés, aunque la huella del aviso vuelva a ser la misma de antes
            app.patch("/api/listings/facebook:1", json={"favorite": True})
            app.patch("/api/listings/facebook:1", json={"favorite": False})
        with self.phone.on() as app:
            db.update_listing("facebook:1", favorite=True)
        self.sync()
        self.assertEqual(self.both(lambda: db.get_listing("facebook:1")["favorite"]), [False, False])

    def test_the_newest_change_wins_on_both_sides(self) -> None:
        with self.phone.on() as app:
            app.patch("/api/listings/facebook:1", json={"stage": "visita"})
        with self.pc.on() as app:
            app.patch("/api/listings/facebook:1", json={"stage": "contactado"})
            app.patch("/api/listings/facebook:2", json={"stage": "contactado"})
        with self.phone.on() as app:
            app.patch("/api/listings/facebook:2", json={"stage": "comprada"})
        self.sync()
        self.assertEqual(self.both(lambda: [db.get_listing(f"facebook:{n}")["stage"] for n in (1, 2)]), [["contactado", "comprada"]] * 2)

    def test_a_change_made_while_the_pc_was_sending_is_kept(self) -> None:
        """El celular edita entre la lectura y la subida: la nube conserva lo suyo y el PC lo recibe a la siguiente."""
        first = self.wire.post

        def late(url, content=b"", **kw):
            with self.phone.on() as app:
                app.patch("/api/listings/facebook:3", json={"favorite": True})
                app.put("/api/settings", json={"budget_max_clp": 777_000})
            return first(url, content=content, **kw)
        with self.pc.on():
            db.update_listing("facebook:3", ai_score=71.0)
        with mock.patch.object(self.wire, "post", late):
            self.sync()
        with self.phone.on():
            self.assertTrue(db.get_listing("facebook:3")["favorite"])
            self.assertEqual(db.get_settings()["budget_max_clp"], 777_000)
        self.sync()
        with self.pc.on():
            self.assertTrue(db.get_listing("facebook:3")["favorite"])
            self.assertEqual(db.get_settings()["budget_max_clp"], 777_000)

    def test_settings_only_travel_when_you_changed_them(self) -> None:
        with self.pc.on():
            db.update_settings({"buyer_profile": "Busco una 7 cuerdas\r\ncon Floyd"})
        self.sync()
        with self.phone.on() as app:  # el formulario manda todos los campos, y cambia los saltos de línea del perfil
            app.put("/api/settings", json={"buyer_profile": "Busco una 7 cuerdas\ncon Floyd", "budget_max_clp": 800_000, "fb_city": "santiago", "llm_provider": "google", "cloud_url": "x"})
            self.assertEqual([k for k in db.marks() if k.startswith("s:")], ["s:budget_max_clp"])
        with self.pc.on() as app:
            app.put("/api/settings", json={"deep_per_day": 5})
        self.sync()
        self.assertEqual(self.both(lambda: [db.get_settings()[k] for k in ("budget_max_clp", "deep_per_day", "buyer_profile")]),
                         [[800_000, 5, "Busco una 7 cuerdas\r\ncon Floyd"]] * 2)
        with self.phone.on():  # la nube no puede tocar lo que es del PC, ni mandar valores raros
            db.mark("s:headless", "s:fb_city", "s:claude_enabled", "s:batch_size", "s:auto_refresh_hours")
            db.update_settings({"headless": False, "fb_city": "../../x", "claude_enabled": True, "batch_size": 1, "auto_refresh_hours": "3"})
        self.sync()
        with self.pc.on():
            s = db.get_settings()
            self.assertEqual([s[k] for k in ("headless", "fb_city", "claude_enabled", "auto_refresh_hours")], [True, "santiago", False, 3])
            self.assertNotEqual(s["batch_size"], 1)

    def test_setup_roles_and_photos_edited_on_the_phone_reach_the_pc(self) -> None:
        with self.pc.on() as app:
            app.put("/api/setup", json={"guitars": [{"marca": "Gibson", "modelo": "Les Paul Studio", "permuta": "si", "estado": 8}, {"marca": "Ibanez", "modelo": "RGIB6", "estado": 9}]})
            gs = misetup.guitars()
            gibson, rgib = (g["id"] for g in gs)
            gs[0].update(valor_clp=1_300_000, valor_ejemplar=1_300_000, tasada_at="2026-12-20T00:00:00+00:00", key="gibson les paul studio")
            db.update_settings({"my_guitars": gs})
            app.put("/api/setup/roles", json={"roles": [{"nombre": "Thrasher", "descripcion": "con Floyd", "guitarras": [gibson, rgib]}]})
            role = misetup.roles()[0]["id"]
        self.sync()
        photo = picture()
        with self.phone.on() as app:
            app.patch(f"/api/setup/{gibson}", json={"valor_permuta": 1_600_000, "notas": "cambio de trastes"})
            self.assertEqual(app.post(f"/api/setup/{gibson}/foto", json={"image": data_url(photo)}).status_code, 200)
            app.delete(f"/api/setup/{rgib}")
            app.put("/api/setup", json={"guitars": [*misetup.guitars(), {"tipo": "equipo", "marca": "Neural DSP", "modelo": "Nano Cortex", "valor_manual": 580_000, "permuta": "si"}]})
            app.put("/api/setup/roles", json={"roles": [{"nombre": "Siete cuerdas", "descripcion": "grave"}, {**misetup.roles()[0], "nombre": "Thrash"}]})
        self.sync()
        with self.pc.on():
            gs = {g["modelo"]: g for g in misetup.guitars()}
            self.assertEqual(sorted(gs), ["Les Paul Studio", "Nano Cortex"])
            self.assertEqual((gs["Les Paul Studio"]["id"], gs["Les Paul Studio"]["valor_permuta"], gs["Les Paul Studio"]["valor_ejemplar"]), (gibson, 1_600_000, 1_300_000))
            self.assertEqual([(r["nombre"], r["guitarras"]) for r in misetup.roles()], [("Siete cuerdas", []), ("Thrash", [gibson])])
            self.assertEqual(misetup.roles()[1]["id"], role)
            saved = misetup._photo_dir() / misetup._own_photo_names(gs["Les Paul Studio"])[0]
            self.assertEqual(Image.open(saved).size, (320, 240))
        same = self.both(lambda: json.dumps([misetup.guitars(), misetup.roles()], sort_keys=True))
        self.assertEqual(same[0], same[1])

        (saved).unlink()  # y si al PC le falta una foto, la vuelve a bajar
        self.sync()
        self.assertTrue(saved.is_file())

    def test_the_pc_keeps_a_newer_edit_of_the_same_guitar(self) -> None:
        with self.pc.on() as app:
            app.put("/api/setup", json={"guitars": [{"marca": "Gibson", "modelo": "Les Paul"}, {"marca": "Ibanez", "modelo": "RG"}]})
            a, b = (g["id"] for g in misetup.guitars())
        self.sync()
        with self.phone.on() as app:
            app.patch(f"/api/setup/{a}", json={"notas": "celular"})
            app.patch(f"/api/setup/{b}", json={"notas": "celular"})
        with self.pc.on() as app:
            app.patch(f"/api/setup/{a}", json={"notas": "pc"})
        self.sync()
        self.assertEqual(self.both(lambda: [g["notas"] for g in misetup.guitars()]), [["pc", "celular"]] * 2)

    def test_searches_edited_on_the_phone(self) -> None:
        with self.pc.on():
            ids = {s["query"]: s["id"] for s in db.list_searches()}
            db.mark_search_run(ids["ibanez"], {"found": 3})
        self.sync()
        with self.phone.on() as app:
            mine = {s["query"]: s["id"] for s in db.list_searches()}
            app.put(f"/api/searches/{mine['ibanez']}", json={"query": "ibanez", "sources": ["facebook"], "enabled": False})
            app.put(f"/api/searches/{mine['ESP M-II']}", json={"query": "ESP Horizon", "sources": ["facebook", "mercadolibre"]})
            app.delete(f"/api/searches/{mine['fender stratocaster']}")
            app.post("/api/searches", json={"query": "Mayones", "sources": ["facebook"]})
        with self.pc.on() as app:
            app.post("/api/searches", json={"query": "Caparison", "sources": ["mercadolibre"]})
        self.sync()
        pc, cloud = self.both(lambda: {s["query"]: (s["sources"], s["enabled"]) for s in db.list_searches()})
        self.assertEqual(pc, cloud)
        self.assertEqual(pc["ibanez"], (["facebook"], False))
        self.assertTrue({"ESP Horizon", "Mayones", "Caparison"} <= pc.keys())
        self.assertFalse({"ESP M-II", "fender stratocaster"} & pc.keys())
        with self.pc.on():
            self.assertEqual(db.get_search(ids["ibanez"])["last_result"], {"found": 3})

    def test_trades_never_share_a_number_and_deleted_ones_disappear(self) -> None:
        with self.pc.on():
            for text in ("a", "b"):
                tid = db.save_trade(None, {"title": text, "status": "listo", "messages": []})
                db.mark(f"t:{tid}")
        photo = picture()
        with self.phone.on(), mock.patch.object(trade.threading, "Thread"):
            sent = trade.send(None, "la mía por una Jackson", [data_url(photo)])
        self.assertEqual(sent["id"], db.PHONE_TRADES + 1)
        self.sync()
        with self.pc.on():
            self.assertEqual([t["id"] for t in db.list_trades() if t["status"] == "listo"], [2, 1])
            self.assertIsNone(db.get_trade(sent["id"]), "todavía se está evaluando: espera")
        with self.phone.on():
            trade._running.clear()
            self.assertEqual(sorted(t["id"] for t in db.list_trades()), [1, 2, sent["id"]])
            db.save_trade(sent["id"], {**db.get_trade(sent["id"]), "status": "error"})
            db.mark(f"t:{sent['id']}")
        self.sync()
        with self.pc.on() as app:
            self.assertEqual(db.get_trade(sent["id"])["messages"][0]["text"], "la mía por una Jackson")
            self.assertTrue((config.DATA_DIR / "permutas" / str(sent["id"]) / "1.jpg").is_file())
            app.delete("/api/trades/2")
            self.assertEqual(db.save_trade(None, {"title": "c", "status": "listo", "messages": []}), 3, "no repite el número de una borrada ni salta al del celular")
        with self.phone.on() as app:
            app.delete(f"/api/trades/{sent['id']}")
        self.sync()
        self.assertEqual([sorted(ids) for ids in self.both(lambda: [t["id"] for t in db.list_trades()])], [[1, 3], [1, 3]])

    def test_a_note_from_the_phone_keeps_its_effect_and_deleting_it_undoes_it(self) -> None:
        reply = {"g": -10.0, "est": 6.0, "x": False, "sp": True, "respuesta": "Anotado.", "para_modelo": False, "g_similares": 0, "aplicar_a": [], "llm": "Claude"}
        with self.phone.on() as app, mock.patch.object(ranker, "rescore_note", return_value=reply):
            self.assertEqual(app.post("/api/listings/facebook:1/notes", json={"text": "tiene un golpe"}).status_code, 200)
            cloud = db.get_listing("facebook:1")
        with mock.patch.object(ranker, "rescore_note") as asked:
            self.sync()
        asked.assert_not_called()
        parts = self.both(lambda: {k: db.get_listing("facebook:1")["ai"]["parts"][k] for k in ("nota", "est", "sin_permuta")})
        self.assertEqual(parts, [{"nota": -10.0, "est": 6.0, "sin_permuta": True}] * 2)
        self.assertEqual(self.both(lambda: db.get_listing("facebook:1")["ai_score"]), [cloud["ai_score"]] * 2)
        with self.phone.on() as app:
            app.delete(f"/api/listings/facebook:1/notes/{cloud['note_thread'][0]['id']}")
        self.sync()
        self.assertEqual(self.both(lambda: (db.get_listing("facebook:1")["note_thread"], db.get_listing("facebook:1")["ai"]["parts"]["nota"])), [([], 0.0)] * 2)

    def test_a_note_without_answer_is_answered_by_the_pc(self) -> None:
        with self.phone.on():
            db.add_note_entry("facebook:2", "user", "¿es la de Japón?")
        reply = {"g": 2.0, "est": 8.0, "x": False, "sp": False, "respuesta": "Sí, japonesa.", "para_modelo": False, "g_similares": 0, "aplicar_a": [], "llm": "Claude"}
        with mock.patch.object(ranker, "rescore_note", return_value=reply) as asked:
            self.sync()
            self.sync()
        asked.assert_called_once()
        self.assertEqual(self.both(lambda: [e["text"] for e in db.get_listing("facebook:2")["note_thread"]]), [["¿es la de Japón?", "Sí, japonesa."]] * 2)

    def test_what_stopped_being_a_guitar_leaves_the_phone_too(self) -> None:
        with self.phone.on():
            self.assertEqual(len(db.list_listings()), 3)
        with self.pc.on() as app:
            app.patch("/api/listings/facebook:3", json={"is_guitar": False})
            db.update_listing("facebook:2", ai={**AI, "verdict": "no_es_guitarra"})
        self.sync()
        with self.phone.on():
            self.assertEqual([l["id"] for l in db.list_listings()], ["facebook:1"])
        self.sync()
        self.assertEqual(self.wire.sent[-1]["listings"], [], "viaja una sola vez")

    def test_a_correction_from_the_phone_is_reviewed_again(self) -> None:
        with self.pc.on():
            db.update_listing("facebook:1", ai={**AI, "verified": True}, seen={"cuerdas": 6, "puente": "fijo"})
        self.sync()
        with self.phone.on() as app, mock.patch.object(server, "_start", return_value={}):
            app.post("/api/listings/facebook:1/facts", json={"cuerdas": 7})
        self.sync()
        with self.pc.on():
            row = db.get_listing("facebook:1")
        self.assertEqual((row["seen"]["cuerdas"], row["seen"]["puente"], row["seen"]["por_ti"], row["ai"].get("verified")), (7, "fijo", 1, None))

    def test_a_radar_only_sync_does_not_claim_what_it_did_not_send(self) -> None:
        with self.pc.on() as app:
            app.put("/api/settings", json={"budget_max_clp": 600_000})
            app.patch("/api/listings/facebook:1", json={"favorite": True})
        self.sync(radar_only=True)
        with self.phone.on():
            self.assertTrue(db.get_listing("facebook:1")["favorite"])
            self.assertNotEqual(db.get_settings()["budget_max_clp"], 600_000)
            self.assertNotIn("s:budget_max_clp", db.marks())
        self.sync()
        with self.phone.on():
            self.assertEqual(db.get_settings()["budget_max_clp"], 600_000)

    def test_an_older_cloud_or_pc_without_marks_still_works(self) -> None:
        with self.phone.on() as app:
            app.patch("/api/listings/facebook:1", json={"favorite": True})
            pulled = {k: v for k, v in json.loads(json.dumps(sync.export_pull_payload())).items() if k not in ("marks", "searches", "trades")}
        with self.pc.on() as app:
            app.patch("/api/listings/facebook:2", json={"favorite": True})
            sync._apply_pulled_edits_locally(pulled)
            self.assertEqual([db.get_listing(f"facebook:{n}")["favorite"] for n in (1, 2)], [True, True])
            rows = [l for l in db.list_listings()]
        with self.phone.on() as app:
            app.patch("/api/listings/facebook:3", json={"stage": "visita"})
            sync.apply_push_payload(json.loads(json.dumps({"listings": rows, "settings": {"budget_max_clp": 5}})))
            self.assertEqual(db.get_listing("facebook:3")["stage"], "visita")
            self.assertEqual(db.get_settings()["budget_max_clp"], 5)

    def test_one_bad_value_does_not_stop_the_rest(self) -> None:
        with self.phone.on() as app:
            app.put("/api/setup", json={"guitars": [{"marca": "Gibson", "modelo": "SG"}]})
            gs = misetup.guitars()
            db.update_settings({"my_guitars": [{**gs[0], "marca": ""}]})
            app.patch("/api/listings/facebook:1", json={"favorite": True})
            app.post("/api/searches", json={"query": "Mayones"})
        with mock.patch.object(sync.traceback, "print_exc") as told:
            self.sync()
        told.assert_called_once()
        with self.pc.on():
            self.assertTrue(db.get_listing("facebook:1")["favorite"])
            self.assertIn("Mayones", [s["query"] for s in db.list_searches()])
            self.assertNotIn(f"g:{gs[0]['id']}", db.marks())
        with self.phone.on():
            self.assertEqual(len(misetup.guitars()), 1, "no se pierde: queda en el celular")


class MarksRuleTests(unittest.TestCase):
    def test_merge_keeps_order_adds_and_removes(self) -> None:
        marks = cambios.Marks({"g:b": ["2", 0], "g:c": ["2", 1], "g:d": ["2", 0], "g:a": ["1", 1]}, {"g:a": ["2", 0], "g:d": ["1", 1]})
        pc = [{"id": "a", "v": "pc"}, {"id": "b", "v": "pc"}, {"id": "c", "v": "pc"}]
        phone = [{"id": "d", "v": "cel"}, {"id": "b", "v": "cel"}, {"id": "e", "v": "cel"}]
        self.assertEqual([(x["id"], x["v"]) for x in marks.merge("g", pc, phone, lambda x: x["id"])], [("a", "pc"), ("b", "cel"), ("d", "cel")])


if __name__ == "__main__":
    unittest.main()
