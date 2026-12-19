"""Pruebas para Mi setup: edición de ficha completa, galería multiphoto y buscador visual (Reverb + Hub)."""
from __future__ import annotations

import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

from hub import db, misetup, photos, server


def _png_data_url(color: tuple[int, int, int] = (20, 120, 200)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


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
        self.assertEqual(data["en_permuta"], 360000)
        self.assertIn("tu_precio", g["venta_sugerida"])

        # Eliminar guitarra limpia todo
        d = self.client.delete(f"/api/setup/{gid}")
        self.assertEqual(d.status_code, 200)
        self.assertEqual(len(d.json()["guitars"]), 0)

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
        with mock.patch("httpx.get", return_value=fake_reverb):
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


if __name__ == "__main__":
    unittest.main()
