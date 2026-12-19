"""Enlaces reales de Mercado Libre Chile (diciembre 2026)."""
import unittest

from hub.ml_window import allowed, page_kind
from hub.scrapers.mercadolibre import item_id


class UrlTest(unittest.TestCase):
    def test_page_kind(self):
        for url, kind in {
            "https://listado.mercadolibre.cl/instrumentos/guitarras/electricas/usado/": "lista",
            "https://www.mercadolibre.cl/prs-ce24-usa/up/MLCU6127950491": "aviso",
            "https://articulo.mercadolibre.cl/MLC-3000000001-x-_JM": "aviso",
            "https://www.mercadolibre.cl/gz/account-verification?go=x": "acceso",
            "https://www.mercadolibre.com/jms/mlc/lgz/login": None,
            "https://www.mercadolibre.cl/": None,
        }.items():
            with self.subTest(url=url):
                self.assertEqual(page_kind(url), kind)

    def test_ids_and_hosts(self):
        self.assertEqual(item_id("https://www.mercadolibre.cl/x/up/MLCU61#polycard&wid=MLC2472594167"), "MLC2472594167")
        self.assertIsNone(item_id("https://www.mercadolibre.cl/prs-ce24-usa/up/MLCU6127950491"))
        self.assertFalse(allowed("https://mercadolibre.cl.evil.com/"))


if __name__ == "__main__":
    unittest.main()
