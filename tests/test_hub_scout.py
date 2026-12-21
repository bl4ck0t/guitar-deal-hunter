"""Casos de búsqueda de instrumentos sin tasación o con precios anómalos."""
import unittest
from unittest.mock import patch

from hub import db, fichas, jobs, ranker, scout

CFG = {"budget_max_clp": 2_000_000, "trade_max_clp": 3_340_000}
ESP = {"id": "esp", "source": "facebook", "title": "ESP SE-185MS Exotic Wood Series 1985",
       "price": 2_200_000, "kind": "guitarra", "photos": ["example.jpg"], "has_detail": True,
       "description": "ESP SE-185MS Japón. Permuta $2.500.000",
       "ai": {"verdict": "sin_datos", "verified": 1, "model": "SE-185MS", "brand": "ESP", "score": 45,
              "parts": {"cal": 6, "niv": 7, "base": None, "riesgo": 3}}}
JACKSON = {**ESP, "id": "j", "title": "Guitarra Jackson año 98 con funda", "price": 280000,
           "description": "", "ai": {"verdict": "sin_datos", "parts": {"niv": 5}}}
REPORT = {"marca": "ESP", "modelo": "SE-185MS", "evidencia": "Código declarado por el vendedor",
          "duda": "No se ve la unión", "pregunta": "¿Hay foto de la unión del mástil?", "certeza": "alta"}


class ScoutTests(unittest.TestCase):
    def test_price_filter_and_priority_interleave_lanes(self):
        rows = [
            {**ESP, "id": "ib", "price": 7_500_000, "title": "Ibanez JS1CR"},
            {**JACKSON, "id": "cheap", "title": "Guitarra ibanez"},
            {**ESP, "id": "other", "title": "Fender Strat", "description": "", "price": 800000,
             "photos": ["a.jpg", "b.jpg"], "ai": None},
            {**ESP, "id": "sin pistas", "title": "Fender Strat", "description": "", "price": 800000, "ai": None},
            ESP, JACKSON, {**JACKSON, "id": "f", "title": "Funda para Jackson año 98"},
        ]
        selected = scout.queue(rows, CFG, 4)
        self.assertEqual([x["id"] for x in selected], ["esp", "j", "other", "cheap"])
        self.assertTrue(scout.candidate(JACKSON, CFG)["bargain"])
        self.assertIn("permuta", scout.candidate(ESP, CFG)["reason"])
        self.assertEqual(ESP["ai"]["score"], 45)

    def test_never_auto_investigate_discarded_or_out_of_range(self):
        for field in [{"price": None}, {"price": 1234567}, {"price": 1}, {"price": 8000000},
                      {"hidden": True}, {"attributes": {"Vendido": True}}, {"source": "reverb"},
                      {"kind_user": "otro"}, {"description": "NO ACEPTO PERMUTAS"},
                      {"ai": {"verdict": "sospechosa"}}, {"ai": {"parts": {"descartada": True}}}]:
            with self.subTest(field=field):
                self.assertIsNone(scout.candidate({**ESP, **field}, CFG))

    def test_unusually_low_price_is_a_lead_not_a_confirmed_deal(self):
        row = {**JACKSON, "ai": {"fair_price_clp": 900000, "verdict": "buena"}}
        self.assertIn("autenticidad", scout.candidate(row, CFG)["reason"])
        self.assertEqual(row["ai"]["verdict"], "buena")

    def test_no_repeat_for_same_photos_and_no_stale_analysis_after_price_change(self):
        row = {**ESP, "photos": ["example.jpg?new=1"], "ai": {**ESP["ai"], "identification": {
            "checked": scout.time.time(), "fingerprint": scout._signature(ESP)}}}
        self.assertEqual(scout.queue([row], CFG, 2), [])
        self.assertEqual(len(scout.queue([{**row, "price": 1800000}], CFG, 2)), 1)

    def test_no_visual_proof_downgrades_unsubstantiated_claim(self):
        with (patch.object(ranker, "_photo_blocks", return_value=([], 0)),
              patch.object(ranker, "_call", return_value={"structured_output": REPORT})):
            self.assertEqual(scout.identify(JACKSON, CFG)["certeza"], "baja")
            self.assertEqual(scout.identify(ESP, CFG)["certeza"], "alta")

    def test_failed_sheet_gets_a_new_attempt_only_for_scout(self):
        proposal = {**ESP, "ai": {**ESP["ai"], "key": "esp se185ms"}}
        cached = {"esp se185ms": {"ok": False, "at": db.now()}}
        with (patch.object(db, "get_fichas", return_value=cached),
              patch.object(fichas, "_research") as research, patch.object(jobs, "progress")):
            fichas.ensure([proposal], CFG, lambda _: None)
            research.assert_not_called()
            fichas.ensure([proposal], CFG, lambda _: None, retry_failed=True)
            research.assert_called_once()

    def test_research_use_exact_key_and_reprice_only_with_match(self):
        for confirmed in (True, False):
            row = {**ESP}
            def update(lid, **data):
                row.update(data)
            with (patch.object(db, "get_settings", return_value=CFG),
                  patch.object(db, "list_listings", return_value=[row]),
                  patch.object(db, "get_listing", side_effect=lambda _: dict(row)),
                  patch.object(db, "get_fichas", return_value={"esp se185ms": {"ok": confirmed}}),
                  patch.object(db, "update_listing", side_effect=update),
                  patch.object(fichas, "ensure") as ensure, patch.object(jobs, "progress"),
                  patch.object(jobs, "verify_listings") as verify,
                  patch.object(ranker, "_photo_blocks", return_value=([], 0)),
                  patch.object(ranker, "_call", return_value={"structured_output": REPORT})):
                out = scout.investigate(lambda _: None)
                self.assertEqual(ensure.call_args.args[0][0]["ai"]["key"], "esp se185ms")
                self.assertEqual(out["identified"], int(confirmed))
                self.assertEqual(verify.call_count, int(confirmed))
                self.assertIn("identification", row["ai"])
                self.assertEqual(row["ai"]["score"], 45)
