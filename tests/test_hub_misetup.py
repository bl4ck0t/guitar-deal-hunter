"""Pruebas para Mi setup: edición de ficha completa, galería multiphoto y buscador visual (Reverb + Hub)."""
from __future__ import annotations

import base64
import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

from hub import db, misetup, photos, ranker, server


def _png_bytes(size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (20, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _png_data_url(color: tuple[int, int, int] = (20, 120, 200)) -> str:
    return "data:image/png;base64," + base64.b64encode(_png_bytes((64, 64), color)).decode("ascii")


class MiSetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._old_conn = db._conn
        self._old_db_path = db.DB_PATH
        self._old_data_dir = db.DATA_DIR
        self._old_photo_cache = photos.PHOTO_CACHE
        self._old_setup_dir = misetup._photo_dir
        db._conn = None
        db.DATA_DIR = self._root
        db.DB_PATH = self._root / "test.db"
        photos.PHOTO_CACHE = self._root / "photos"
        misetup._photo_dir = lambda: self._root / "setup"
        db.conn()
        self.client = TestClient(server.app)

    def tearDown(self) -> None:
        misetup._photo_dir = self._old_setup_dir
        if db._conn is not None:
            db._conn.close()
        db._conn = self._old_conn
        db.DB_PATH = self._old_db_path
        db.DATA_DIR = self._old_data_dir
        photos.PHOTO_CACHE = self._old_photo_cache
        self._tmp.cleanup()

    def _two(self) -> tuple[str, str]:
        res = self.client.put("/api/setup", json={"guitars": [
            {"marca": "Ibanez", "modelo": "RGIB6 barítona", "estado": 8, "permuta": "si", "valor_manual": 700000},
            {"marca": "Gibson", "modelo": "Les Paul Studio", "estado": 8, "permuta": "si", "valor_manual": 1340000}]}).json()
        self.client.put("/api/settings", json={"budget_max_clp": 800000})
        return tuple(g["id"] for g in res["guitars"])

    def test_sell_adds_cash_and_received_instrument_and_can_be_undone(self) -> None:
        gid, other = self._two()
        rid = self.client.put("/api/setup/roles", json={"roles": [{"nombre": "Riffs", "guitarras": [gid]}]}).json()["roles"][0]["id"]
        self.assertEqual(self.client.post(f"/api/setup/{gid}/vender", json={}).status_code, 400)
        self.assertEqual(self.client.post(f"/api/setup/{gid}/vender", json={"monto": -5}).status_code, 422)
        body = {"monto": 450000, "recibido": {"marca": "ESP", "modelo": "LTD MH-417", "valor_manual": 300000, "permuta": "si"}}
        out = self.client.post(f"/api/setup/{gid}/vender", json=body).json()
        self.assertEqual(out["presupuesto"], 1250000)
        self.assertEqual([g["modelo"] for g in out["guitars"]], ["Les Paul Studio", "LTD MH-417"])
        self.assertEqual([x["value"] for x in out["entregas"]], [1340000, 300000])
        self.assertEqual(out["roles"][0]["guitarras"], [])
        self.assertNotIn("guitarra", out["ventas"][0])
        told = ranker.profile(db.get_settings())
        self.assertIn("YA VENDÍ (no las tengo aunque arriba diga que sí): Ibanez RGIB6 barítona.", told)
        self.assertEqual(self.client.post(f"/api/setup/{gid}/vender", json=body).status_code, 404)  # doble clic: no suma dos veces
        self.assertEqual(db.get_settings()["budget_max_clp"], 1250000)

        sid = out["ventas"][0]["id"]
        back = self.client.post(f"/api/setup/ventas/{sid}/deshacer").json()
        self.assertEqual({g["id"] for g in back["guitars"]}, {gid, other})
        self.assertEqual((back["presupuesto"], back["ventas"]), (800000, []))
        self.assertEqual((back["roles"][0]["id"], back["roles"][0]["guitarras"]), (rid, [gid]))
        self.assertNotIn("YA VENDÍ", ranker.profile(db.get_settings()))
        self.assertEqual(self.client.post(f"/api/setup/ventas/{sid}/deshacer").status_code, 404)

    def test_sell_without_adding_to_budget(self) -> None:
        gid, _ = self._two()
        out = self.client.post(f"/api/setup/{gid}/vender", json={"monto": 650000, "sumar": False}).json()
        self.assertEqual((out["presupuesto"], out["ventas"][0]["sumado"]), (800000, False))

    def test_running_job_does_not_revive_a_sold_guitar(self) -> None:
        gid, other = self._two()
        stale = misetup.guitars()
        self.client.post(f"/api/setup/{gid}/vender", json={"monto": 650000, "recibido": {"marca": "ESP", "modelo": "MH-417"}})
        misetup._store(stale, yours=False)
        self.assertEqual([g["modelo"] for g in misetup.guitars()], ["Les Paul Studio", "MH-417"])

    def test_sale_made_on_the_phone_reaches_the_pc(self) -> None:
        from hub import cambios, sync
        gid, other = self._two()
        before, mine = db.get_settings(), db.marks()
        time.sleep(.05)  # el reloj de Windows avanza a saltos: en el mismo milisegundo no habría un cambio más nuevo
        self.client.post(f"/api/setup/{gid}/vender", json={"monto": 650000, "recibido": {"marca": "ESP", "modelo": "MH-417"}})
        phone, theirs = db.get_settings(), db.marks()
        db.update_settings({k: before[k] for k in ("my_guitars", "my_roles", "my_sales", "budget_max_clp")})  # así estaba el PC
        sync._adopt_settings({"settings": phone}, cambios.Marks(theirs, mine), set())
        now = db.get_settings()
        self.assertEqual(now["budget_max_clp"], 1450000)
        self.assertEqual([v["nombre"] for v in now["my_sales"]], ["Ibanez RGIB6 barítona"])
        self.assertEqual({g["modelo"] for g in now["my_guitars"]}, {"Les Paul Studio", "MH-417"})

    def test_patch_edit_manual_value_and_delete(self) -> None:
        res = self.client.put("/api/setup", json={
            "guitars": [{"marca": "Ibanez", "modelo": "GRG220", "estado": 8, "permuta": "no", "venta": False, "notas": "Primera"}]
        })
        self.assertEqual(res.status_code, 200)
        gid = res.json()["guitars"][0]["id"]

        # Editar marca, modelo, año, pastillas, valor manual, permuta y notas completas
        p = self.client.patch(f"/api/setup/{gid}", json={
            "marca": "Ibanez",
            "modelo": "GRG220DX",
            "anio": "2011",
            "acabado": "Black Night",
            "origen": "China",
            "cuerdas": 6,
            "puente": "Edge III",
            "pastillas": "DiMarzio Tone Zone",
            "estado": 9,
            "permuta": "si",
            "valor_manual": 320000,
            "valor_permuta": 360000,
            "venta": True,
            "precio_venta": 340000,
            "notas": "Mi primera guitarra, calibrada y con upgrade de cápsula puente.",
        })
        self.assertEqual(p.status_code, 200)
        data = p.json()
        g = data["guitars"][0]
        self.assertEqual(g["modelo"], "GRG220DX")
        self.assertEqual(g["anio"], "2011")
        self.assertEqual(g["acabado"], "Black Night")
        self.assertEqual(g["cuerdas"], 6)
        self.assertEqual(g["valor_efectivo"], 320000)
        self.assertEqual(g["valor_permuta_efectivo"], 360000)
        self.assertEqual(data["total"], 320000)
        self.assertEqual([(x["short"], x["value"]) for x in data["entregas"]], [("GRG220DX", 360000)])
        self.assertIn("tu_precio", g["venta_sugerida"])

        # Un equipo sirve para permutar, pero ni cubre roles ni se investiga o tasa como guitarra
        data = self.client.put("/api/setup", json={"guitars": [
            {"id": gid, "marca": "Ibanez", "modelo": "GRG220DX", "permuta": "si"},
            {"marca": "Neural DSP", "modelo": "Nano Cortex", "tipo": "equipo", "permuta": "si", "valor_manual": 580000},
            {"marca": "Boss", "modelo": "DS-1", "tipo": "cualquiera"}]}).json()
        nano = data["guitars"][1]
        self.assertEqual([x["tipo"] for x in data["guitars"]], ["guitarra", "equipo", "guitarra"])
        self.assertEqual([x["short"] for x in data["entregas"]], ["Nano Cortex", "GRG220DX"])
        self.assertEqual((nano["venta_sugerida"]["publicar"], data["sin_tasar"]), (630000, 2))
        self.assertIn("Nano Cortex (no es guitarra, es equipo,", ranker.profile(db.get_settings()))

        # Eliminar guitarra limpia todo
        d = self.client.delete(f"/api/setup/{gid}")
        self.assertEqual(d.status_code, 200)
        self.assertEqual([x["modelo"] for x in d.json()["guitars"]], ["Nano Cortex", "DS-1"])

    def test_multi_photo_upload_cover_switch_and_reverb_candidates(self) -> None:
        res = self.client.put("/api/setup", json={
            "guitars": [{"marca": "Ibanez", "modelo": "RGIB6 barítona", "estado": 8, "permuta": "muy_buena", "venta": False, "notas": ""}]
        })
        gid = res.json()["guitars"][0]["id"]

        # Subir 2 fotos propias
        r1 = self.client.post(f"/api/setup/{gid}/foto", json={"image": _png_data_url((10, 20, 30)), "make_cover": True})
        self.assertEqual(r1.status_code, 200)
        r2 = self.client.post(f"/api/setup/{gid}/foto", json={"image": _png_data_url((200, 40, 40)), "make_cover": False})
        self.assertEqual(r2.status_code, 200)
        own = r2.json()["guitars"][0]["fotos_propias"]
        self.assertEqual(len(own), 2)

        # Servir foto específica
        img_res = self.client.get(f"/api/setup/{gid}/foto/{own[1]}")
        self.assertEqual(img_res.status_code, 200)
        self.assertEqual(img_res.headers["content-type"], "image/png")

        # Buscar candidatos en Reverb (mock) + elegir foto web como portada
        fake_reverb = mock.Mock()
        fake_reverb.status_code = 200
        fake_reverb.json.return_value = {
            "listings": [{
                "title": "Ibanez Iron Label RGIB6 Baritone Black",
                "categories": [{"full_name": "Electric Guitars / Solid Body"}],
                "photos": [{"_links": {"large_crop": {"href": "https://images.reverb.com/image/upload/rgib6.jpg"}}}],
            }]
        }
        with (
            mock.patch("httpx.get", return_value=fake_reverb),
            mock.patch.object(misetup, "_ddg_photo_candidates", return_value=[]),
        ):
            cands = self.client.get(f"/api/setup/{gid}/photo-candidates")
        self.assertEqual(cands.status_code, 200)
        rows = cands.json()["candidates"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "Reverb")
        self.assertEqual(rows[0]["url"], "https://images.reverb.com/image/upload/rgib6.jpg")

        # Fijar foto de Reverb como portada
        cov = self.client.put(f"/api/setup/{gid}/foto-cover", json={
            "url": rows[0]["url"],
            "source": "Reverb",
            "title": rows[0]["title"],
        })
        self.assertEqual(cov.status_code, 200)
        g = cov.json()["guitars"][0]
        self.assertEqual(g["cover_mode"], "auto")
        self.assertEqual(g["foto_auto"]["url"], "https://images.reverb.com/image/upload/rgib6.jpg")

        # Borrar una foto propia
        rm = self.client.delete(f"/api/setup/{gid}/foto/{own[0]}")
        self.assertEqual(rm.status_code, 200)
        self.assertEqual(len(rm.json()["guitars"][0]["fotos_propias"]), 1)

    def test_strict_title_matching_rejects_unrelated_models_and_parts(self) -> None:
        self.assertTrue(misetup._title_matches_guitar("Ibanez GRG220DEX Black Night", "Ibanez", "grg220dex"))
        self.assertTrue(misetup._title_matches_guitar("Ibanez GIO GRG220DX Electric Guitar", "Ibanez", "grg220dex"))
        self.assertFalse(misetup._title_matches_guitar("Ibanez Artcore Hollowbody Jazz Collection", "Ibanez", "grg220dex"))
        self.assertFalse(misetup._title_matches_guitar("Ibanez GRX70QA Transparent Black", "Ibanez", "grg220dex"))
        self.assertFalse(misetup._title_matches_guitar("Ibanez GRG220 neck only maple", "Ibanez", "grg220dex"))
        self.assertTrue(misetup._title_matches_guitar("Gibson Les Paul Studio 1994 Ebony", "Gibson", "Les Paul Studio"))
        self.assertFalse(misetup._title_matches_guitar("Gibson Les Paul Custom Black Beauty", "Gibson", "Les Paul Studio"))
        self.assertFalse(misetup._title_matches_guitar("Epiphone Les Paul Studio Ebony", "Gibson", "Les Paul Studio"))

    def test_extract_page_images_handles_wiki_infobox_horizontal_guitar_and_jsonld(self) -> None:
        html = """<!doctype html><html><head>
        <title>GRG220DEX | Ibanez Wiki</title>
        <meta property="og:image" content="https://static.wikia.nocookie.net/ibanez/images/a/a1/Site-logo.png">
        <script type="application/ld+json">{"@type":"Article","name":"Ibanez GRG220DEX","image":"https://static.wikia.nocookie.net/ibanez/images/b/b2/GRG220DEX_catalog.jpg/revision/latest/scale-to-width-down/180?cb=1"}</script>
        </head><body>
        <h1>GRG220DEX</h1>
        <aside class="portable-infobox">
          <figure class="pi-image">
            <a href="https://static.wikia.nocookie.net/ibanez/images/1/12/GRG220DEX_BKN.png/revision/latest?cb=2021">
              <img src="https://static.wikia.nocookie.net/ibanez/images/1/12/GRG220DEX_BKN.png/revision/latest/scale-to-width-down/270?cb=2021" width="270" height="75" alt="GRG220DEX Black Night">
            </a>
          </figure>
        </aside>
        </body></html>"""

        class _FakeResp:
            status_code = 200
            headers = {"content-type": "text/html; charset=utf-8"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def iter_bytes(self, _n):
                yield html.encode("utf-8")

        class _FakeClient:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def stream(self, _method, _url):
                return _FakeResp()

        with (
            mock.patch.object(photos, "_is_public_https_url", return_value=True),
            mock.patch("httpx.Client", _FakeClient),
        ):
            imgs = photos.extract_page_images("https://ibanez.fandom.com/wiki/GRG220DEX", limit=5)

        urls = [im["url"] for im in imgs]
        self.assertEqual(len(urls), 2)
        self.assertEqual(urls[0], "https://static.wikia.nocookie.net/ibanez/images/1/12/GRG220DEX_BKN.png/revision/latest?cb=2021")
        self.assertEqual(imgs[0]["source"], "Ibanez Wiki")
        self.assertIn("/scale-to-width-down/1000", urls[1])
        self.assertTrue(all("Site-logo" not in u for u in urls))

    def test_extract_json_objects_and_linereader_multiline_fallback(self) -> None:
        pretty = """```json
        {
          "precios": [
            {"u": 260, "v": 1, "f": "2025-11", "url": "https://reverb.com/item/123"}
          ]
        }
        ```"""
        objs = ranker._extract_json_objects(pretty)
        self.assertEqual(len(objs), 1)
        self.assertEqual(objs[0]["precios"][0]["u"], 260)

        rows: list[dict] = []
        reader = ranker._LineReader(rows.append)
        reader.feed('[\n  {"i": 0, "v": "buena"},\n  {"i": 1, "v": "cara"}\n]')
        reader.close()
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["i"] for r in rows], [0, 1])

    def test_photo_agent_cooperates_with_ficha_and_backfills_empty_fields(self) -> None:
        res = self.client.put("/api/setup", json={
            "guitars": [{
                "marca": "Ibanez",
                "modelo": "GRG220DEX",
                "acabado": "Black Night",
                "pastillas": "Bridge pickup: Ibanez STD-C2 covered (H)",
                "estado": 10,
                "permuta": "no",
                "venta": False,
                "notas": "",
            }]
        })
        gid = res.json()["guitars"][0]["id"]
        db.merge_ficha("ibanez grg220dex", {
            "ok": True,
            "nombre": "Ibanez GRG220DEX",
            "cuerdas": 6,
            "escala": '25,5"',
            "mastil": "apernado",
            "puente": "Edge III",
            "pastillas": "HH: Ibanez STD-C1 y STD-C2",
            "origen": "China",
            "anios": "2007–2011",
            "src": ["https://ibanez.fandom.com/wiki/GRG220DEX"],
        })
        wiki_img = "https://static.wikia.nocookie.net/ibanez/images/1/12/GRG220DEX_BKN.png/revision/latest"
        logs: list[str] = []
        with (
            mock.patch.object(photos, "extract_page_images", return_value=[{
                "url": wiki_img,
                "source": "Ibanez Wiki",
                "title": "Ibanez GRG220DEX Black Night",
                "page_url": "https://ibanez.fandom.com/wiki/GRG220DEX",
            }]),
            mock.patch.object(ranker, "resolve_redirect_url", side_effect=lambda u: u),
            mock.patch.object(misetup, "_ddg_photo_candidates", return_value=[]),
            mock.patch.object(misetup, "_reverb_photo_candidates", return_value=[]),
            mock.patch("hub.scrapers.SCRAPERS", {"facebook": mock.Mock(search=mock.Mock(return_value=[]))}),
            mock.patch.object(ranker, "pick_setup_photo", return_value={
                "url": wiki_img,
                "de": "Ibanez GRG220DEX Black Night",
                "fuente": "Ibanez Wiki",
                "tuya": False,
                "por_que": "Foto oficial de estudio completa en acabado Black Night",
            }) as mock_pick,
            mock.patch.object(photos, "fetch_web_image", return_value=(_png_bytes((600, 180)), "image/png")),
        ):
            out = misetup.find_photos([gid], logs.append)

        self.assertEqual(out["fotos"], 1)
        self.assertTrue(mock_pick.called)
        # El agente recibió la foto oficial de Ibanez Wiki en sus candidatos
        passed_cands = mock_pick.call_args[0][1]
        self.assertEqual(passed_cands[0]["source"], "Ibanez Wiki")
        self.assertEqual(passed_cands[0]["photos"][0], wiki_img)

        g = misetup.view()["guitars"][0]
        # Foto descargada localmente + metadatos limpios
        self.assertEqual(len(g["fotos_propias"]), 1)
        self.assertEqual(g["foto_auto"]["local"], g["fotos_propias"][0])
        self.assertEqual(g["foto_auto"]["fuente"], "Ibanez Wiki")
        # Campos vacíos completados desde la ficha, SIN pisar las pastillas que escribió el usuario
        self.assertEqual(g["origen"], "China")
        self.assertEqual(g["cuerdas"], 6)
        self.assertEqual(g["puente"], "Edge III")
        self.assertEqual(g["pastillas"], "Bridge pickup: Ibanez STD-C2 covered (H)")
        # Specs complementarios no duplican pastillas/puente/origen/cuerdas
        self.assertIn('escala 25,5"', g["specs"])
        self.assertIn("mástil apernado", g["specs"])
        self.assertTrue(all("STD-C1" not in s and s != "China" and s != "Edge III" for s in g["specs"]))

    def test_value_forces_reprice_auto_fills_and_attaches_ficha_photo(self) -> None:
        res = self.client.put("/api/setup", json={
            "guitars": [{
                "marca": "Ibanez",
                "modelo": "GRG220DEX",
                "pastillas": "Mis pastillas editadas",
                "estado": 9,
                "permuta": "no",
                "venta": False,
                "notas": "",
            }]
        })
        gid = res.json()["guitars"][0]["id"]
        wiki_img = "https://static.wikia.nocookie.net/ibanez/images/1/12/GRG220DEX_BKN.png/revision/latest"
        fake_card = {
            "key": "ibanez grg220dex",
            "valor_clp": 260000,
            "valor_ejemplar": 270000,
            "certeza": "media",
            "respaldo": {"usd": [240, 290]},
            "avisos_chile": 0,
            "foto": None,
            "ficha": {
                "ok": True,
                "nombre": "Ibanez GRG220DEX",
                "cuerdas": 6,
                "escala": '25,5"',
                "mastil": "apernado",
                "puente": "Edge III",
                "pastillas": "HH Ibanez STD-C1/C2",
                "origen": "China",
                "anios": "2007–2011",
                "imagenes": [{"url": wiki_img, "source": "Ibanez Wiki", "title": "GRG220DEX"}],
            },
        }
        logs: list[str] = []
        with (
            mock.patch.object(misetup.trade, "card", return_value=fake_card) as mock_card,
            mock.patch.object(photos, "fetch_web_image", return_value=(_png_bytes((600, 180)), "image/png")),
        ):
            out = misetup.value([gid], logs.append)

        self.assertEqual(out["tasadas"], 1)
        self.assertTrue(mock_card.call_args.kwargs.get("force_reprice"))
        g = misetup.view()["guitars"][0]
        self.assertEqual(g["valor_ejemplar"], 270000)
        self.assertEqual(g["origen"], "China")
        self.assertEqual(g["puente"], "Edge III")
        self.assertEqual(g["pastillas"], "Mis pastillas editadas")
        self.assertEqual(len(g["fotos_propias"]), 1)
        self.assertEqual(g["foto_auto"]["local"], g["fotos_propias"][0])
        self.assertTrue(all("STD-C1" not in s and s != "China" and s != "Edge III" for s in g["specs"]))


if __name__ == "__main__":
    unittest.main()
