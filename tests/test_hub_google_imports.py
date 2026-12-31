"""Pruebas del enrutador Google Antigravity CLI y del módulo de importación internacional."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Usar una base temporal para nunca tocar hub-data/hub.db real.
_TMP = tempfile.TemporaryDirectory(prefix="guitar-hub-test-")
os.environ["GUITAR_HUB_DATA"] = _TMP.name

from hub import config, db, imports, ranker  # noqa: E402


class GoogleRoutingTest(unittest.TestCase):
    def test_model_discovery_and_retry_window_with_a_local_response(self):
        reply = mock.Mock(status_code=200)
        reply.json.return_value = {"models": [
            {"name": "models/gemini-demo", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-image", "supportedGenerationMethods": ["generateContent"]},
        ]}
        with (
            mock.patch.object(ranker, "_gemini_discovered", (0, [])),
            mock.patch.object(ranker, "_gemini_dead_models", {}),
            mock.patch("httpx.get", return_value=reply) as get,
        ):
            self.assertEqual(ranker._gemini_discover_models("demo"), ["gemini-demo"])
            self.assertEqual(ranker._gemini_discover_models("demo"), ["gemini-demo"])
            get.assert_called_once()
            first = ranker._gemini_api_models("standard")[0]
            ranker._gemini_dead_models[first] = ranker.time.time()
            self.assertNotIn(first, ranker._gemini_api_models("standard"))

    def test_legacy_aliases_map_to_google_models(self):
        self.assertEqual(ranker._normalize_model("haiku"), "gemini-4-hydrogen-low")
        self.assertEqual(ranker._normalize_model("sonnet"), "gemini-helium-medium")
        self.assertEqual(ranker._normalize_model("opus"), "gemini-4-neon-high")
        self.assertEqual(ranker._normalize_model("gemini-helium-high"), "gemini-helium-high")

    def test_hybrid_uses_claude_only_when_quota_healthy_and_falls_back_to_google(self):
        with mock.patch("hub.db.get_settings", return_value={
            "llm_provider": "google_hybrid",
            "prefer_claude_via_google": True,
            "final_model": "gemini-4-neon-high",
        }):
            with mock.patch("hub.ranker._claude_3p_healthy", return_value=True):
                chain = ranker._model_candidates("gemini-4-neon-high", task="final", thinking=True)
                self.assertEqual(chain[0], "claude-opus-5-5-medium")
                self.assertIn("gemini-4-neon-high", chain)
                self.assertIn("gemini-helium-high", chain)
            with mock.patch("hub.ranker._claude_3p_healthy", return_value=False):
                chain = ranker._model_candidates("gemini-4-neon-high", task="final", thinking=True)
                self.assertEqual(chain[0], "gemini-4-neon-high")
                self.assertTrue(all(not m.startswith("claude-") for m in chain))

    def test_google_only_mode_never_picks_claude(self):
        with mock.patch("hub.db.get_settings", return_value={
            "llm_provider": "google",
            "prefer_claude_via_google": True,
            "final_model": "gemini-4-neon-high",
        }), mock.patch("hub.ranker._claude_3p_healthy", return_value=True):
            chain = ranker._model_candidates("claude-opus-5-5-medium", task="final", thinking=True)
            self.assertTrue(all(not m.startswith("claude-") for m in chain))
            self.assertEqual(chain[0], "gemini-4-neon-high")

    def test_grounded_prices_require_search_and_valid_url(self):
        row = {"monto": 1200, "dice": "$1,200 sold", "moneda": "USD", "usada": True, "vendida": True, "misma": True, "fecha": 2026, "url": "https://reverb.com/item/96016914-x"}
        rows = [row, {**row, "monto": 1300, "dice": "$1,300", "url": "http://127.0.0.1/bad"}]
        self.assertEqual(ranker.clean_prices(rows, ranker._proof({"_provider": "google", "_used_search": False}))["usd"], [])
        got = ranker.clean_prices(rows, ranker._proof({"_provider": "google", "_used_search": True}))
        self.assertEqual(([p["usd"] for p in got["precios"]], got["usd_mid"]), ([1200], 1200))


class ImportsTest(unittest.TestCase):
    def setUp(self):
        db._conn = None
        db.DB_PATH = Path(_TMP.name) / "test.db"
        db.conn().execute("DELETE FROM listings")
        db.conn().execute("DELETE FROM settings")
        db.conn().commit()

    def tearDown(self):
        if db._conn is not None:
            db._conn.close()
            db._conn = None

    def test_customs_math_tlc_vs_general_vs_under_500(self):
        cfg = {
            "import_freight_usd": 200.0,
            "import_us_shipping_usd": 50.0,
            "import_insurance_pct": 2.0,
            "import_courier_fee_usd": 25.0,
            "import_customs_broker_clp": 100000,
            "import_tlc_usa": True,
            "import_other_clp": 0,
        }
        usa = imports.estimate(1500, 1000.0, cfg, origin="usa", source="sweetwater")
        non_usa = imports.estimate(1500, 1000.0, cfg, origin="other", source="sweetwater")
        cheap = imports.estimate(350, 1000.0, cfg, origin="other", source="sweetwater")
        self.assertEqual(usa["tax_mode"], "tlc_usa")
        self.assertEqual(usa["duty_usd"], 0.0)
        self.assertTrue(usa["requires_broker"])
        self.assertEqual(non_usa["tax_mode"], "general_used")
        self.assertGreater(non_usa["landed_clp"], usa["landed_clp"])
        self.assertEqual(cheap["tax_mode"], "under_500")
        self.assertEqual(cheap["duty_usd"], 0.0)
        self.assertFalse(cheap["requires_broker"])

    def test_guess_origin_detects_usa_and_non_usa(self):
        self.assertEqual(imports.guess_origin("Fender American Pro II Stratocaster"), "usa")
        self.assertEqual(imports.guess_origin("Ibanez Prestige RG5170B Made in Japan"), "other")
        self.assertEqual(imports.guess_origin("Aristides 080S 7-String"), "other")
        self.assertEqual(imports.guess_origin("Gibson Les Paul Standard USA"), "usa")

    def test_recalculate_does_not_stale_ai_or_fake_price_drop(self):
        res = imports.add_manual(
            title="Ibanez Prestige RG5170B",
            price_usd=1600,
            url="https://reverb.com/item/12345678-ibanez-rg5170b",
            condition="Excellent",
            origin="other",
        )
        lid = res["item"]["id"]
        db.update_listing(lid, ai={"score": 82, "verdict": "buena"}, ai_score=82.0, ai_stale=False)
        before = db.get_listing(lid)
        hist_len = len(before["price_history"])
        with mock.patch("hub.fichas.dollar", return_value=900.0):
            imports.recalculate({**config.DEFAULT_SETTINGS, "import_freight_usd": 180.0})
        after = db.get_listing(lid)
        self.assertFalse(after["ai_stale"])
        self.assertEqual(len(after["price_history"]), hist_len)
        self.assertNotEqual(after["price"], before["price"])

    def test_local_vs_import_filter_and_discount_sort(self):
        db.upsert_listing({"source": "facebook", "external_id": "1", "url": "https://www.facebook.com/marketplace/item/1/", "title": "Ibanez RG550 Guitarra eléctrica", "price": 800000})
        db.update_listing("facebook:1", ai={"fair_price_clp": 1000000, "verdict": "muy_buena"}, ai_score=80.0, ai_stale=False)
        db.upsert_listing({"source": "facebook", "external_id": "2", "url": "https://www.facebook.com/marketplace/item/2/", "title": "Fender Stratocaster precio relleno", "price": 650})
        db.update_listing("facebook:2", ai={"fair_price_clp": 1000000, "verdict": "buena"}, ai_score=70.0, ai_stale=False)
        imports.add_manual(title="Ibanez Prestige RG5170B", price_usd=1200, url="https://reverb.com/item/87654321-ibanez")
        local_ids = {r["id"] for r in db.list_listings(source="local")}
        imp_ids = {r["id"] for r in db.list_listings(source="import")}
        self.assertEqual(local_ids, {"facebook:1", "facebook:2"})
        self.assertEqual(len(imp_ids), 1)
        by_disc = db.list_listings(source="local", sort="discount")
        self.assertEqual(by_disc[0]["id"], "facebook:1")  # $650 fake price no debe ganar como "mayor descuento"

    def test_worldwide_international_stores_currencies_regions_and_strict_scope_isolation(self):
        db.upsert_listing({"source": "facebook", "external_id": "fb1", "url": "https://www.facebook.com/marketplace/item/10/", "title": "Ibanez RG550 Chile", "price": 900000})
        db.update_listing("facebook:fb1", ai={"fair_price_clp": 1100000, "verdict": "muy_buena", "verified": True}, ai_score=85.0, ai_stale=False)

        with mock.patch("hub.fichas.dollar", return_value=1000.0), mock.patch("hub.fichas.euro", return_value=1100.0):
            jp = imports.add_manual(
                title="Ibanez J.Custom RG8570Z Japan",
                price_usd=260000,
                currency="JPY",
                url="https://www.digimart.net/cat01/shop123/DS09876543/",
                direct_shipping_usd=25000,
            )["item"]
            eu = imports.add_manual(
                title="ESP E-II Horizon NT-II",
                price_usd=1900,
                currency="EUR",
                url="https://www.thomann.de/intl/esp_e_ii_horizon.htm",
                direct_shipping_usd=120,
            )["item"]
            us = imports.add_manual(
                title="Jackson USA Soloist SL2H",
                price_usd=2200,
                currency="USD",
                url="https://www.sweetwater.com/used/listings/12345-jackson-sl2h",
            )["item"]
            other = imports.add_manual(
                title="Mayones Duvell Elite 7",
                price_usd=2500,
                currency="EUR",
                seller_country="PL",
                url="https://guitarshop-example.pl/guitars/mayones-duvell-7",
            )["item"]

        # Verificar ubicaciones reales (no todo "EE. UU.")
        self.assertEqual(jp["source"], "digimart")
        self.assertIn("Japón", jp["location"])
        self.assertEqual(jp["attributes"]["Importación"]["shipping_mode"], "direct")
        self.assertEqual(eu["source"], "thomann")
        self.assertIn("Alemania", eu["location"])
        self.assertEqual(us["source"], "sweetwater")
        self.assertIn("EE. UU.", us["location"])
        self.assertEqual(other["source"], "international")
        self.assertIn("Polonia", other["location"])

        # Nunca se mezclan Local e Internacional
        local_rows = db.list_listings(scope="local")
        intl_rows = db.list_listings(scope="international")
        self.assertEqual({r["id"] for r in local_rows}, {"facebook:fb1"})
        self.assertEqual({r["id"] for r in intl_rows}, {jp["id"], eu["id"], us["id"], other["id"]})
        self.assertFalse({r["id"] for r in local_rows} & {r["id"] for r in intl_rows})

        # Filtros por región internacional
        self.assertEqual({r["id"] for r in db.list_listings(scope="international", region="JP")}, {jp["id"]})
        self.assertEqual({r["id"] for r in db.list_listings(scope="international", region="EU")}, {eu["id"], other["id"]})
        self.assertEqual({r["id"] for r in db.list_listings(scope="international", region="US")}, {us["id"]})

        # Stats y finalistas separados por scope
        db.update_listing(jp["id"], ai={"fair_price_clp": 2500000, "verdict": "buena", "verified": True}, ai_score=91.0, ai_stale=False)
        st_local = db.stats(scope="local")
        st_intl = db.stats(scope="international")
        self.assertEqual(st_local["total"], 1)
        self.assertEqual(st_intl["total"], 4)
        self.assertEqual(st_local["by_scope"], {"local": 1, "international": 4})
        self.assertEqual(st_intl["by_scope"], {"local": 1, "international": 4})
        self.assertEqual({r["id"] for r in db.finalists(scope="local")}, {"facebook:fb1"})
        self.assertEqual({r["id"] for r in db.finalists(scope="international")}, {jp["id"]})

    def test_reverb_extracts_real_seller_country_and_direct_chile_shipping(self):
        fake_reverb = {
            "listings": [
                {
                    "title": "Ibanez J.Custom RG8570Z Made in Japan",
                    "condition": {"slug": "excellent", "display_name": "Excellent"},
                    "categories": [{"full_name": "Electric Guitars / Solid Body"}],
                    "price": {"amount": "2100.00", "currency": "USD"},
                    "shop_name": "Ishibashi Music Tokyo",
                    "location": {"country_code": "JP"},
                    "shipping": {"rates": [
                        {"region_code": "US_CON", "rate": {"amount": "220.00", "currency": "USD"}},
                        {"region_code": "CL", "rate": {"amount": "195.00", "currency": "USD"}},
                    ]},
                    "_links": {"web": {"href": "https://reverb.com/item/99900011-ibanez-j-custom"}},
                    "photos": [],
                }
            ]
        }
        fake_resp = mock.Mock(status_code=200)
        fake_resp.json.return_value = fake_reverb
        with mock.patch("httpx.get", return_value=fake_resp), mock.patch("hub.fichas.dollar", return_value=950.0), mock.patch("hub.fichas.euro", return_value=1050.0):
            res = imports.discover("Ibanez J.Custom", 500, 4000, region="JP")
        self.assertEqual(res["found"], 1)
        rows = db.list_listings(scope="international", region="JP")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["location"], "Reverb · Japón")
        self.assertEqual(rows[0]["seller"], "Ishibashi Music Tokyo")
        self.assertEqual(rows[0]["attributes"]["Importación"]["shipping_mode"], "direct")
        self.assertEqual(rows[0]["attributes"]["Importación"]["freight_usd"], 195.0)

    def test_manual_price_update_records_price_drop_history(self):
        db.upsert_listing({
            "source": "mercadolibre",
            "external_id": "MLC999999",
            "url": "https://www.mercadolibre.cl/test-guitar/up/MLCU999999",
            "title": "Jackson RR2 USA Flying V",
            "price": 1200000,
        })
        updated = db.update_price("mercadolibre:MLC999999", 1000000)
        self.assertEqual(updated["price"], 1000000)
        self.assertEqual([h["price"] for h in updated["price_history"]], [1200000, 1000000])
        dropped = db.list_listings(scope="local", dropped=True)
        self.assertEqual([r["id"] for r in dropped], ["mercadolibre:MLC999999"])

    def test_facebook_sold_deleted_and_tiered_round_robin_recheck(self):
        from hub.scrapers import facebook as fb

        # 1. Tarjeta con "Vendido" debe marcarse vendida y no quedar activa
        card = fb.parse_card("$1.500.000\nVendido\nIbanez Prestige RG\nSantiago", "/marketplace/item/123456/", None)
        self.assertIsNotNone(card)
        self.assertEqual(card["attributes"].get("Vendido"), "sí")

        # 2. Aviso eliminado devuelve marcador _gone y upsert lo marca vendido preservando título y precio
        db.upsert_listing({
            "source": "facebook", "external_id": "777", "url": "https://www.facebook.com/marketplace/item/777/",
            "title": "Carvin Kiesel DC7X", "price": 2500000,
        }, query="kiesel")
        gone = fb.parse_item_html("<html><body>Esta publicación ya no está disponible</body></html>", "https://www.facebook.com/marketplace/item/777/")
        self.assertTrue(gone and gone.get("_gone"))
        db.upsert_listing(gone)
        row = db.get_listing("facebook:777")
        self.assertEqual(row["title"], "Carvin Kiesel DC7X")
        self.assertEqual(row["price"], 2500000)
        self.assertEqual(row["attributes"].get("Vendido"), "sí")
        self.assertEqual(db.list_listings(scope="local"), [])

        # 3. Redirect a /login/?next=%2Fmarketplace%2F sin item id se distingue de un login con item id
        self.assertTrue(fb._is_deleted_login_redirect("https://www.facebook.com/login/?next=%2Fmarketplace%2F", "29208453228786492"))
        self.assertFalse(fb._is_deleted_login_redirect("https://www.facebook.com/login/?next=%2Fmarketplace%2Fitem%2F29208453228786492%2F", "29208453228786492"))

        # 4. Rotación por antigüedad (last_seen ASC) + prioridad para desaparecidos de búsqueda no truncada
        for ext, score, seen_ts in (
            ("101", 80.0, "2026-12-10T00:00:00+00:00"),
            ("102", 85.0, "2026-12-12T00:00:00+00:00"),
            ("103", 70.0, "2026-12-09T00:00:00+00:00"),
        ):
            db.upsert_listing({
                "source": "facebook", "external_id": ext, "url": f"https://www.facebook.com/marketplace/item/{ext}/",
                "title": f"Ibanez RG {ext}", "price": 900000,
            }, query="kiesel")
            db.update_listing(f"facebook:{ext}", ai={"verdict": "buena"}, ai_score=score, ai_stale=False)
            db.conn().execute("UPDATE listings SET last_seen=? WHERE id=?", (seen_ts, f"facebook:{ext}"))
        db.conn().commit()

        vanished = db.vanished_from_query("facebook", "kiesel", {"101", "102"})
        self.assertEqual(vanished, ["facebook:103"])
        queue = db.listings_to_recheck("facebook", limit=3, prioritize_ids=vanished)
        # 103 va primero por desaparecer; luego entre 101 y 102 (ambos Tier 1 >=75), 101 va antes porque su last_seen es más antiguo
        self.assertEqual([r["id"] for r in queue], ["facebook:103", "facebook:101", "facebook:102"])

    def test_international_fair_landed_pricing_and_bargains(self) -> None:
        from hub import fichas, jobs, scoring

        db.save_ficha("_dolar", {"valor": 1000.0})
        db.save_ficha(
            "ibanez rg8527",
            {
                "ok": True,
                "nombre": "Ibanez J.Custom RG8527",
                "usd": [2400, 2900],
                "usd_mid": 2700,
                "usd_n": 4,
                "precios_at": db.now(),
            },
        )
        # 1) Ganga internacional real: US$1.950 (28% bajo US$2.700), envío estándar
        cheap = imports.add_manual(
            title="Ibanez J.Custom RG8527 Cheap",
            price_usd=1950,
            url="https://reverb.com/item/9910001-rg8527-cheap",
            origin="other",
            seller_country="US",
            us_shipping_usd=0,
        )["item"]
        # 2) Precio justo internacional: US$2.700 con envío estándar
        fair_item = imports.add_manual(
            title="Ibanez J.Custom RG8527 Fair",
            price_usd=2700,
            url="https://reverb.com/item/9910002-rg8527-fair",
            origin="other",
            seller_country="US",
            us_shipping_usd=45,
        )["item"]
        # 3) Cara internacional: US$3.600
        dear = imports.add_manual(
            title="Ibanez J.Custom RG8527 Expensive",
            price_usd=3600,
            url="https://reverb.com/item/9910003-rg8527-dear",
            origin="other",
            seller_country="US",
            us_shipping_usd=100,
        )["item"]
        # 4) Aviso local del mismo modelo para confirmar que Local no se toca ni se mezcla
        local, _ = db.upsert_listing(
            {
                "source": "facebook",
                "external_id": "rg8527-local-1",
                "url": "https://www.facebook.com/marketplace/item/9910004/",
                "title": "Ibanez J.Custom RG8527 Local",
                "price": 2_700_000,
                "currency": "CLP",
                "location": "Santiago, RM",
            },
            "rg8527",
        )
        base_ai = {
            "brand": "Ibanez",
            "model": "RG8527",
            "score": 80,
            "verdict": "precio_justo",
            "parts": {"cal": 9.0, "niv": 9.5, "est": 8.0, "base": 2_700_000, "riesgo": 0.0, "nota": 0.0, "tope": None, "sin_permuta": False},
        }
        for row in (cheap, fair_item, dear, local):
            db.update_listing(row["id"], ai=dict(base_ai), ai_score=80.0, ai_stale=False)

        jobs.recompute()

        c = db.get_listing(cheap["id"])
        f = db.get_listing(fair_item["id"])
        d = db.get_listing(dear["id"])
        loc = db.get_listing(local["id"])

        # Internacionales usan costo justo importado (fair_basis='landed')
        self.assertEqual(c["ai"]["fair_basis"], "landed")
        self.assertEqual(c["ai"]["fair_abroad_usd"], 2700)
        self.assertEqual(c["ai"]["fair_chile_clp"], 2_700_000)
        self.assertGreater(c["ai"]["fair_price_clp"], 3_500_000)
        self.assertIn(c["ai"]["verdict"], ("ganga", "muy_buena"))
        self.assertEqual(c["ai"]["price_basis"]["certeza"], "alta")

        self.assertIn(f["ai"]["verdict"], ("buena", "precio_justo"))
        self.assertEqual(d["ai"]["verdict"], "cara")

        # Local mantiene su valoración en CLP chileno sin fair_basis
        self.assertNotIn("fair_basis", loc["ai"])
        self.assertEqual(loc["ai"]["fair_price_clp"], 2_700_000)
        self.assertIn(loc["ai"]["verdict"], ("buena", "precio_justo"))

        # stats(scope="international").deals cuenta la ganga verificada
        self.assertEqual(db.stats("international")["deals"], 1)

        # Comparación en Importación sigue contrastando landed_clp contra valor en Chile (NO contra fair_landed)
        compared = {r["id"]: r for r in imports.list_with_comparison()}
        self.assertEqual(compared[fair_item["id"]]["chile_valor"], 2_700_000)
        self.assertEqual(compared[fair_item["id"]]["import_verdict"], "mas_cara")

    def test_value_international_uses_ficha_over_overpriced_asks(self) -> None:
        from hub import fichas

        ficha = {"usd": [1395, 1899], "usd_mid": 1650, "usd_n": 8, "precios_at": db.now()}
        v = fichas.value_international(ficha, [2000.0, 2100.0, 2600.0], rate=1000.0, factor=1.15)
        self.assertIsNotNone(v)
        # Ficha comprobada (n>=2) manda sobre avisos sin vender más caros
        self.assertEqual(v["usd_mid"], 1650.0)
        self.assertEqual(v["certeza"], "alta")

        # Sin ficha, >=3 avisos internacionales respaldan con certeza media
        v2 = fichas.value_international(None, [1600.0, 2000.0, 2400.0], rate=1000.0, factor=1.15)
        self.assertIsNotNone(v2)
        self.assertEqual(v2["usd_mid"], 1900.0)
        self.assertEqual(v2["certeza"], "media")
        self.assertEqual(v2["avisos_intl"], 3)

    def test_note_forum_thread_rescore_reply_and_restore(self) -> None:
        from unittest.mock import patch
        from hub import jobs, ranker, scoring

        row, _ = db.upsert_listing(
            {
                "source": "facebook",
                "external_id": "forum-note-1",
                "url": "https://www.facebook.com/marketplace/item/777001/",
                "title": "Mayones Duvell 7 cuerdas",
                "price": 2_600_000,
                "currency": "CLP",
                "location": "Santiago, RM",
            },
            "mayones",
        )
        db.update_settings({"budget_max_clp": 3_000_000})
        base_ai = scoring.apply(
            {
                "brand": "Mayones",
                "model": "Duvell 7",
                "verdict": "precio_justo",
                "parts": {"cal": 9.5, "niv": 10.0, "est": 8.5, "base": 2_600_000, "riesgo": 0.0, "nota": 0.0, "tope": None, "sin_permuta": False},
            },
            2_600_000,
            db.get_settings(),
        )
        db.update_listing(row["id"], ai=base_ai, ai_score=float(base_ai["score"]), ai_stale=False)
        initial_score = db.get_listing(row["id"])["ai_score"]

        # 1) Nota heredada en texto plano se expone automáticamente como hilo
        db.update_listing(row["id"], notes="es la elite, no acepta permutas")
        legacy_row = db.get_listing(row["id"])
        self.assertEqual(len(legacy_row["note_thread"]), 1)
        self.assertEqual(legacy_row["note_thread"][0]["role"], "user")

        # 2) Publicar una nueva nota + recalcular agrega la respuesta breve del LLM al hilo
        _, u_entry = db.add_note_entry(row["id"], "user", "además el dueño atiende pésimo")
        with patch.object(
            ranker,
            "rescore_note",
            return_value={
                "g": -15.0,
                "est": 8.5,
                "sp": True,
                "x": None,
                "respuesta": "Anotado que es la Elite; resté 15 pts por el mal trato y marqué que no acepta permuta.",
                "llm": "Google · Hydrogen Low",
            },
        ) as mocked:
            updated = jobs.rescore(row["id"], reply_to=u_entry["id"])

        self.assertTrue(mocked.called)
        self.assertLess(updated["ai_score"], initial_score)
        self.assertTrue(updated["ai"]["parts"]["sin_permuta"])
        self.assertEqual(updated["ai"]["parts"]["nota"], -15.0)
        self.assertIn("además el dueño atiende pésimo", updated["notes"])
        thread = updated["note_thread"]
        self.assertEqual(len(thread), 3)  # legacy user + new user + brief LLM reply
        reply = thread[-1]
        self.assertEqual(reply["role"], "assistant")
        self.assertEqual(reply["reply_to"], u_entry["id"])
        self.assertEqual(reply["delta_nota"], -15)
        self.assertEqual(reply["score_before"], round(initial_score))
        self.assertEqual(reply["score_after"], round(updated["ai_score"]))
        self.assertIn("no acepta permuta", reply["text"])

        # 3) Eliminar la segunda nota elimina también su respuesta vinculada
        after_del = jobs.delete_note(row["id"], u_entry["id"])
        self.assertEqual(len(after_del["note_thread"]), 1)

        # 4) Eliminar la última nota restaura el puntaje original sin gastar cuota IA
        last_id = after_del["note_thread"][0]["id"]
        restored = jobs.delete_note(row["id"], last_id)
        self.assertEqual(restored["note_thread"], [])
        self.assertEqual(restored["notes"], "")
        self.assertEqual(restored["ai_score"], initial_score)
        self.assertFalse(restored["ai"]["parts"]["sin_permuta"])

    def test_a_fact_in_a_note_corrects_the_evaluation_and_the_analysis(self) -> None:
        from unittest.mock import patch
        from hub import fichas, jobs, ranker, scoring

        row, _ = db.upsert_listing({"source": "facebook", "external_id": "fact-note-1", "url": "https://www.facebook.com/marketplace/item/777009/",
                                    "title": "Jackson soloist sl2 con upgrades", "price": 850_000, "currency": "CLP", "location": "Santiago"}, "jackson")
        ai = scoring.apply({"brand": "Jackson", "model": "Soloist SL2", "origin": "Japón", "verdict": "precio_justo", "verified": 1, "key": "jackson sl2 soloist",
                            "analysis": "La guitarra: es una MJ japonesa.", "decision": "preguntar", "decision_why": "Falta el país.",
                            "parts": {"cal": 8.0, "niv": 8.0, "est": 7.0, "base": 1_700_000, "riesgo": 0.0, "nota": 0.0, "tope": None, "sin_permuta": False}}, 850_000, db.get_settings())
        db.update_listing(row["id"], ai=ai, ai_score=float(ai["score"]), ai_stale=False)
        db.merge_ficha("jackson sl2 soloist", {"ok": True, "nombre": "Jackson MJ Series Soloist SL2", "origen": "Japón", "src": ["https://x.cl"]})
        _, note = db.add_note_entry(row["id"], "user", "Es indonesa no es japonesa")
        reply = {"g": 0.0, "est": 7.0, "sp": False, "x": None, "respuesta": "Corregido: es indonesa.", "llm": "x", "datos": {"origen": "Indonesia"}}
        with patch.object(ranker, "rescore_note", return_value=reply):
            got = jobs.rescore(row["id"], reply_to=note["id"])["ai"]
        self.assertEqual((got["origin"], got["confirmado"]), ("Indonesia", {"origen": "Indonesia"}))
        self.assertEqual(scoring.model_key(got), "jackson sl2 soloist @indonesia", "no comparte ficha ni precios con la japonesa")
        self.assertEqual(fichas.canon(scoring.model_key(got), {"ok": True, "nombre": "Jackson Pro Series Soloist SL2"}), "jackson pro sl2 soloist @indonesia")
        self.assertTrue(got["releer"] and got["analysis_old"])
        self.assertFalse(got.get("verified") or got.get("decision"))

        def evaluate(log, rows, **_):  # el evaluador insiste en que es japonesa: manda lo que dijiste
            jobs._save_ai(rows[0], {**{k: v for k, v in ai.items() if k not in ("analysis", "decision")}, "key": scoring.model_key(rows[0]["ai"]), "at": "2026-12-31T00:00:00+00:00"})
        with patch.object(jobs, "verify_listings", side_effect=evaluate), patch.object(ranker, "explain", return_value="La guitarra: es indonesa.") as wrote:
            self.assertTrue(jobs.notes_waiting())
            self.assertEqual(jobs.read_notes(lambda _m: None), 1)
            self.assertFalse(jobs.notes_waiting())
            self.assertEqual(jobs.read_notes(lambda _m: None), 0, "no se repite")
        self.assertEqual(wrote.call_count, 1)
        self.assertEqual(wrote.call_args[0][0]["ai"]["origin"], "Indonesia")
        done = db.get_listing(row["id"])["ai"]
        self.assertEqual((done["origin"], done["analysis"], done.get("releer"), done.get("analysis_old")), ("Indonesia", "La guitarra: es indonesa.", None, None))

        back = jobs.delete_note(row["id"], note["id"])["ai"]
        self.assertEqual((back["origin"], scoring.model_key(back), back.get("confirmado"), back["analysis_old"]), ("Japón", "jackson sl2 soloist", None, True))

    def test_confirming_the_known_country_does_not_split_the_model(self) -> None:
        from hub import jobs, ranker, scoring
        ai = {"brand": "Ibanez", "model": "RG1527", "origin": "Japón", "verdict": "precio_justo", "verified": 1, "key": "ibanez rg1527"}
        new, seen = jobs._confirm({"seen": None}, ai, {"origen": "Japón", "cuerdas": 7, "modelo": "Prestige RG1527"})
        self.assertEqual((scoring.model_key(new), new["confirmado"]), ("ibanez rg1527", {"origen": "Japón", "cuerdas": 7}))
        self.assertEqual((seen["cuerdas"], seen["por_ti"]), (7, 1))
        self.assertEqual(ranker.note_facts({"marca": None, "origen": "desconocido", "cuerdas": True, "puente": "raro", "otros": ["año 2015", 3]}), {"otros": ["año 2015"]})

    def test_standardize_name_and_note_propagation_to_copies(self) -> None:
        from unittest.mock import patch
        from hub import jobs, ranker, scoring

        # 1) Estandarización limpia de nombres y etiquetas de upgrades
        sn1, dt1 = scoring.standardize_name(
            {
                "title": "⚡️Vendo o Permuto Guitarra Eléctrica Ibanez RG 570 Japón + upgrade de pastillas",
                "description": "",
                "ai": {"brand": "Ibanez", "model": "RG 570 Prestige", "verdict": "buena"},
            }
        )
        self.assertEqual(sn1, "Ibanez RG570 Prestige")
        self.assertEqual(dt1, "Ibanez RG570 Prestige — Upgrade de pastillas")

        sn2, dt2 = scoring.standardize_name(
            {
                "title": "Guitarra Electrica Zurda Ltd Ec-1000 Deluxe",
                "description": "",
                "ai": {"brand": "LTD", "model": "EC-1000 Deluxe", "verdict": "buena"},
            }
        )
        self.assertEqual(sn2, "ESP LTD EC-1000 Deluxe")
        self.assertEqual(dt2, "ESP LTD EC-1000 Deluxe — Zurda")

        # 2) Dos copias del mismo modelo (una con código abreviado) + un modelo distinto
        base_parts = {"cal": 8.5, "niv": 8.5, "est": 8.0, "base": 1_800_000, "riesgo": 0.0, "nota": 0.0, "tope": None, "sin_permuta": False}
        ml_row, _ = db.upsert_listing(
            {
                "source": "mercadolibre",
                "external_id": "MLC-RGDR1",
                "url": "https://articulo.mercadolibre.cl/MLC-1001",
                "title": "Ibanez Prestige Rgdr4327r 7 Cuerdas (Usado)",
                "price": 1_650_000,
                "currency": "CLP",
                "location": "Santiago",
            },
            "ibanez",
        )
        fb_copy, _ = db.upsert_listing(
            {
                "source": "facebook",
                "external_id": "FB-RG4327",
                "url": "https://www.facebook.com/marketplace/item/2002/",
                "title": "Ibanez prestige rg4327 (Venta/Permuta)",
                "price": 1_900_000,
                "currency": "CLP",
                "location": "Santiago",
            },
            "ibanez",
        )
        other_guitar, _ = db.upsert_listing(
            {
                "source": "facebook",
                "external_id": "FB-OTHER",
                "url": "https://www.facebook.com/marketplace/item/3003/",
                "title": "Jackson Soloist SL1 USA",
                "price": 2_200_000,
                "currency": "CLP",
                "location": "Santiago",
            },
            "jackson",
        )
        for row, brand, model in (
            (ml_row, "Ibanez", "Prestige RGDR4327R"),
            (fb_copy, "Ibanez", "Prestige RG4327"),
            (other_guitar, "Jackson", "Soloist SL1"),
        ):
            ai = scoring.apply({"brand": brand, "model": model, "verdict": "precio_justo", "parts": dict(base_parts)}, row["price"], db.get_settings())
            db.update_listing(row["id"], ai=ai, ai_score=float(ai["score"]), ai_stale=False)

        jobs.recompute()
        self.assertEqual(db.get_listing(ml_row["id"])["ai"]["std_name"], "Ibanez Prestige RGDR4327R")
        self.assertEqual(db.get_listing(fb_copy["id"])["ai"]["std_name"], "Ibanez Prestige RG4327")
        copy_score_before = db.get_listing(fb_copy["id"])["ai_score"]

        # Publica nota de diseño en la ML y el mock del LLM elige aplicar también a la copia de FB (índice 0)
        _, u_entry = db.add_note_entry(ml_row["id"], "user", "esta buena pero el diseño no me gusta")
        captured_cands = []

        def fake_rescore(listing, thread, settings, candidates=None):
            captured_cands.extend(candidates or [])
            return {
                "g": -15.0,
                "est": 8.0,
                "sp": False,
                "x": None,
                "respuesta": "Anotado que el diseño no te gusta: resté 15 pts.",
                "llm": "Google · Hydrogen Low",
                "aplicar_a": [0] if candidates else [],
                "g_similares": -15.0,
            }

        with patch.object(ranker, "rescore_note", side_effect=fake_rescore):
            res = jobs.rescore(ml_row["id"], reply_to=u_entry["id"])

        # Preselección encontró exactamente la copia FB (y NO la Jackson)
        self.assertEqual([c["id"] for c in captured_cands], [fb_copy["id"]])
        self.assertEqual(len(res["propagated"]), 1)
        self.assertEqual(res["propagated"][0]["id"], fb_copy["id"])
        self.assertIn("1 aviso más del mismo modelo", res["note_thread"][-1]["text"])

        # La copia FB recibió el ajuste y el registro automático en su foro
        fb_after = db.get_listing(fb_copy["id"])
        self.assertLess(fb_after["ai_score"], copy_score_before)
        self.assertEqual(fb_after["ai"]["parts"]["nota"], -15.0)
        self.assertEqual(len(fb_after["note_thread"]), 1)
        self.assertEqual(fb_after["note_thread"][0]["auto_from"], ml_row["id"])

        # Al borrar la nota original en ML, la copia FB vuelve a su puntaje original sin cuota IA
        jobs.delete_note(ml_row["id"], u_entry["id"])
        fb_restored = db.get_listing(fb_copy["id"])
        self.assertEqual(fb_restored["note_thread"], [])
        self.assertEqual(fb_restored["ai_score"], copy_score_before)

    def test_model_library_caches_future_listings_and_inherits_preferences(self) -> None:
        from unittest.mock import patch
        from hub import jobs, model_cache, ranker, scoring

        # 1) Primera guitarra evaluada alimenta la tabla `models` vía recompute()
        first, _ = db.upsert_listing(
            {
                "source": "facebook",
                "external_id": "cache-src-1",
                "url": "https://www.facebook.com/marketplace/item/555001/",
                "title": "Ibanez Prestige RG5170B Black",
                "price": 1_800_000,
                "currency": "CLP",
                "location": "Santiago",
            },
            "rg5170b",
        )
        base_ai = scoring.apply(
            {
                "brand": "Ibanez",
                "model": "Prestige RG5170B",
                "origin": "Japón",
                "headline": "Prestige japonesa con Fishman de fábrica",
                "pros": ["Nivel japonés"],
                "cons": [],
                "verdict": "buena",
                "parts": {"cal": 9.5, "niv": 8.5, "est": 8.0, "base": 1_900_000, "riesgo": 0.0, "nota": 0.0, "tope": None, "sin_permuta": False},
            },
            1_800_000,
            db.get_settings(),
        )
        db.update_listing(first["id"], ai=base_ai, ai_score=float(base_ai["score"]), ai_stale=False)
        jobs.recompute()

        models_map = db.get_models_map()
        self.assertIn("ibanez rg5170b", models_map)
        self.assertEqual(models_map["ibanez rg5170b"]["std_name"], "Ibanez Prestige RG5170B")

        # 2) El usuario deja una nota de modelo (sin otras copias aún) → queda persistida en `models`
        _, u_entry = db.add_note_entry(first["id"], "user", "no me gusta el puente dorado de este modelo")
        with patch.object(
            ranker,
            "rescore_note",
            return_value={
                "g": -12.0,
                "est": 8.0,
                "sp": False,
                "x": None,
                "respuesta": "Anotado: bajé 12 pts por el diseño del hardware.",
                "llm": "Google · Hydrogen Low",
                "para_modelo": True,
                "aplicar_a": [],
                "g_similares": -12.0,
            },
        ):
            res = jobs.rescore(first["id"], reply_to=u_entry["id"])
        self.assertTrue(res["saved_model_pref"])
        self.assertEqual(db.get_models_map()["ibanez rg5170b"]["user_nota"], -12.0)

        # 3) Llega un aviso NUEVO del mismo modelo → rank_pending lo puntúa con 0 llamadas LLM y hereda el -12!
        new_copy, _ = db.upsert_listing(
            {
                "source": "facebook",
                "external_id": "cache-new-2",
                "url": "https://www.facebook.com/marketplace/item/555002/",
                "title": "Vendo Ibanez RG5170B Prestige impecable solo venta",
                "price": 1_750_000,
                "currency": "CLP",
                "location": "Providencia",
            },
            "rg5170b",
        )
        # Y un aviso con upgrades NO debe saltarse la IA
        upgraded, _ = db.upsert_listing(
            {
                "source": "facebook",
                "external_id": "cache-upg-3",
                "url": "https://www.facebook.com/marketplace/item/555003/",
                "title": "Ibanez RG5170B Prestige + upgrade de pastillas Bare Knuckle",
                "price": 1_900_000,
                "currency": "CLP",
                "location": "Ñuñoa",
            },
            "rg5170b",
        )
        sent_to_llm = []

        def fake_rank_all(batch, settings, on_result, log):
            sent_to_llm.extend(l["id"] for l in batch)
            return 0

        with patch.object(ranker, "rank_all", side_effect=fake_rank_all):
            out = jobs.rank_pending(lambda _m: None)

        self.assertEqual(out["cached"], 1)
        self.assertEqual(sent_to_llm, [upgraded["id"]])  # solo el con upgrades fue a la IA!

        cached_row = db.get_listing(new_copy["id"])
        self.assertTrue(cached_row["ai"]["from_cache"])
        self.assertEqual(cached_row["ai"]["parts"]["nota"], -12.0)
        self.assertTrue(cached_row["ai"]["parts"]["sin_permuta"])  # detectado por regex «solo venta»
        self.assertEqual(len(cached_row["note_thread"]), 1)
        self.assertEqual(cached_row["note_thread"][0]["auto_from"], "model:ibanez rg5170b")
        self.assertEqual(db.model_cache_stats()["total_hits"], 1)

        # 4) Cambiar buyer_profile invalida la caché de `cal` automáticamente
        db.update_settings({"buyer_profile": "Busco solo Telecaster vintage single-coil"})
        p_hash_new = model_cache.profile_hash(db.get_settings())
        self.assertIsNone(model_cache.match_cached_model(new_copy, db.get_models_map(), p_hash_new))

    def test_facebook_cdn_token_rotation_does_not_stale_ai(self) -> None:
        item = {
            "source": "facebook",
            "external_id": "fb-cdn-1",
            "url": "https://www.facebook.com/marketplace/item/666001/",
            "title": "Ibanez Prestige RG1570",
            "price": 950_000,
            "currency": "CLP",
            "photos": ["https://scontent.fscl1-1.fna.fbcdn.net/v/t39.30808-6/12345_n.jpg?stp=dst-jpg&oh=OLD1&oe=69001"],
            "has_detail": True,
            "description": "Guitarra japonesa en excelente estado.",
        }
        row, _ = db.upsert_listing(item, "ibanez")
        db.update_listing(
            row["id"],
            ai={"score": 78, "verdict": "buena", "parts": {"cal": 8, "niv": 8, "est": 8, "base": 1_000_000, "riesgo": 0, "nota": 0, "tope": None, "sin_permuta": False}},
            ai_score=78.0,
            ai_stale=False,
            cover={"url": item["photos"][0], "n": 1},
        )
        # Re-lectura de vigilancia: misma foto pero con tokens CDN rotados (?oh=NEW2&oe=69999)
        refreshed = {**item, "photos": ["https://scontent.fscl1-1.fna.fbcdn.net/v/t39.30808-6/12345_n.jpg?stp=dst-jpg&oh=NEW2&oe=69999"]}
        after, _ = db.upsert_listing(refreshed)
        self.assertFalse(after["ai_stale"])  # NO se desperdicia cuota re-rankeando!
        self.assertEqual(after["cover"]["url"], refreshed["photos"][0])  # y la portada se refresca sola!

    def test_canonical_brand_normalization_and_listing_brand_filter(self) -> None:
        from hub import scoring

        self.assertEqual(scoring.canonical_brand("LTD"), "ESP LTD")
        self.assertEqual(scoring.canonical_brand("ESP LTD"), "ESP LTD")
        self.assertEqual(scoring.canonical_brand("ESP"), "ESP")
        self.assertEqual(scoring.canonical_brand("Sterling"), "Sterling by Music Man")
        self.assertEqual(scoring.canonical_brand("FGN Fujigen"), "FGN / FujiGen")
        self.assertEqual(scoring.canonical_brand("Solar Guitars"), "Solar")
        self.assertEqual(scoring.canonical_brand("Grover Jackson"), "Jackson")
        self.assertEqual(scoring.canonical_brand("Gibson (réplica)"), "")
        self.assertEqual(scoring.canonical_brand("?"), "")
        # Sin ai.brand: infiere del título ignorando «permuto por X»
        self.assertEqual(scoring.canonical_brand("", "Vendo Ibanez RG550 permuto por Jackson"), "Ibanez")

        r_ib, _ = db.upsert_listing({
            "source": "facebook",
            "external_id": "brand-ib-1",
            "url": "https://www.facebook.com/marketplace/item/777001/",
            "title": "Ibanez Prestige RG1570",
            "price": 900_000,
            "currency": "CLP",
        }, "ibanez")
        db.update_listing(r_ib["id"], ai={"brand": "Ibanez", "model": "RG1570", "verdict": "buena", "score": 80}, ai_score=80.0, ai_stale=False)

        r_ltd, _ = db.upsert_listing({
            "source": "facebook",
            "external_id": "brand-ltd-1",
            "url": "https://www.facebook.com/marketplace/item/777002/",
            "title": "LTD EC-1000 Deluxe",
            "price": 850_000,
            "currency": "CLP",
        }, "ltd")
        db.update_listing(r_ltd["id"], ai={"brand": "LTD", "model": "EC-1000", "verdict": "buena", "score": 76}, ai_score=76.0, ai_stale=False)

        r_pend, _ = db.upsert_listing({
            "source": "facebook",
            "external_id": "brand-ib-2",
            "url": "https://www.facebook.com/marketplace/item/777003/",
            "title": "Guitarra electrica Ibanez RG421 sin detalles",
            "price": 320_000,
            "currency": "CLP",
        }, "ibanez")

        ibanez_rows = db.list_listings(scope="local", brand="ibanez", limit=100)
        self.assertEqual({r["id"] for r in ibanez_rows}, {r_ib["id"], r_pend["id"]})
        self.assertTrue(all(r["brand"] == "Ibanez" for r in ibanez_rows))

        ltd_rows = db.list_listings(scope="local", brand="ESP LTD", limit=100)
        self.assertEqual([r["id"] for r in ltd_rows], [r_ltd["id"]])
        self.assertEqual(ltd_rows[0]["brand"], "ESP LTD")

        # /api/ask respeta el filtro de marca activo
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        from hub import ranker, server

        asked_rows = []

        def fake_ask(q, rows, settings):
            asked_rows.extend(rows)
            return {"answer": "Solo Ibanez", "picks": []}

        client = TestClient(server.app)
        with patch.object(ranker, "ask", side_effect=fake_ask):
            resp = client.post("/api/ask", json={"question": "Mejores opciones", "scope": "local", "brand": "Ibanez"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual({r["id"] for r in asked_rows}, {r_ib["id"], r_pend["id"]})

    def test_refresh_pipeline_handles_covers_and_rejected_totals(self) -> None:
        from unittest.mock import patch
        from hub import equipo, jobs

        logs: list[str] = []
        with (
            patch.object(jobs, "SCRAPERS", {}),  # Un refresh sin búsqueda explícita usa las fuentes por defecto.
            patch.object(jobs, "rank_pending", return_value={"ranked": 2, "cached": 0}),
            patch.object(jobs, "sync_freshness", return_value={"fb_checked": 0, "fb_sold": 1, "fb_price_changed": 1, "reverb_sold": 0, "reverb_price_changed": 0}),
            patch.object(jobs, "analyze_top", return_value=1),
            patch.object(equipo, "price_top", return_value=1),
            patch.object(equipo, "covers_top", return_value=3),
            patch.object(equipo, "confirm_rejections", return_value=2),
            patch.object(equipo, "decide_top", return_value=1),
            patch.object(jobs, "recompute", return_value=0),
        ):
            totals = jobs.refresh(logs.append, search_ids=[], rank=True)
        self.assertEqual(totals["covers"], 3)
        self.assertEqual(totals["rejected"], 2)
        self.assertEqual(totals["decided"], 1)
        self.assertEqual(totals["sold"], 1)
        self.assertEqual(totals["price_changed"], 1)

    def test_attach_duplicates_links_twins_without_chaining_or_color_mismatch(self) -> None:
        from hub import scoring

        rows = [
            # Par gemelo real FB + ML
            {"id": "a1", "source": "facebook", "title": "Ibanez RG550 Genesis Purple Neon", "price": 700_000, "location": "Santiago", "ai": {"std_name": "Ibanez RG550 Genesis Collection", "verdict": "buena"}},
            {"id": "a2", "source": "mercadolibre", "title": "Guitarra Ibanez RG550 Genesis Purple", "price": 700_000, "location": "Santiago", "ai": {"std_name": "Ibanez RG550 Genesis Collection", "verdict": "buena"}},
            # Mismo modelo pero color explícito distinto: NO debe agruparse
            {"id": "a3", "source": "mercadolibre", "title": "Ibanez RG550 Genesis Road Flare Red", "price": 700_000, "location": "Santiago", "ai": {"std_name": "Ibanez RG550 Genesis Collection", "verdict": "buena"}},
            # Modelo genérico («Ibanez GIO»): NUNCA se agrupa aunque tengan mismo precio
            {"id": "g1", "source": "facebook", "title": "Guitarra Ibanez GIO negra", "price": 180_000, "location": "Santiago", "ai": {"std_name": "Ibanez GIO", "verdict": "precio_justo"}},
            {"id": "g2", "source": "mercadolibre", "title": "Guitarra Ibanez GIO negra", "price": 180_000, "location": "Santiago", "ai": {"std_name": "Ibanez GIO", "verdict": "precio_justo"}},
            # Cadena de precios lejanos (no transitiva): 1.62M / 1.70M / 1.82M
            {"id": "c1", "source": "facebook", "title": "Fender Am Pro II Stratocaster Sunburst", "price": 1_620_000, "location": "Providencia", "ai": {"std_name": "Fender American Professional II Stratocaster", "verdict": "buena"}},
            {"id": "c2", "source": "mercadolibre", "title": "Fender Am Pro II Stratocaster Sunburst", "price": 1_700_000, "location": "Providencia", "ai": {"std_name": "Fender American Professional II Stratocaster", "verdict": "buena"}},
            {"id": "c3", "source": "facebook", "title": "Fender Am Pro II Stratocaster Sunburst", "price": 1_820_000, "location": "Providencia", "ai": {"std_name": "Fender American Professional II Stratocaster", "verdict": "buena"}},
        ]
        scoring.attach_duplicates(rows)
        by_id = {r["id"]: r for r in rows}

        self.assertIsNotNone(by_id["a1"].get("dup_group"))
        self.assertEqual(by_id["a1"]["dup_group"], by_id["a2"]["dup_group"])
        self.assertEqual([t["id"] for t in by_id["a1"]["twins"]], ["a2"])
        self.assertNotIn("dup_group", by_id["a3"])  # color distinto (red vs purple)
        self.assertNotIn("dup_group", by_id["g1"])  # modelo genérico protegido
        self.assertNotIn("dup_group", by_id["g2"])
        # c1 y c3 están a >12% de distancia: nunca quedan en el mismo grupo por encadenamiento
        self.assertNotEqual(by_id["c1"].get("dup_group") or "x", by_id["c3"].get("dup_group") or "y")

    def test_standardize_name_preserves_esp_ltd_and_stats_consistency(self) -> None:
        from hub import misetup, scoring

        # ESP LTD nunca debe quedar capitalizado como «Esp Ltd»
        std, _ = scoring.standardize_name({"title": "ESP LTD EC-1000", "ai": {"brand": "ESP LTD", "model": "EC-1000 Deluxe", "verdict": "buena"}})
        self.assertEqual(std, "ESP LTD EC-1000 Deluxe")

        # Favorito oculto NO debe contarse en stats.favorites; baja a precio abreviado (<10k) NO cuenta en stats.dropped
        r1, _ = db.upsert_listing({
            "source": "facebook",
            "external_id": "cons-1",
            "url": "https://www.facebook.com/marketplace/item/888001/",
            "title": "Ibanez RG550",
            "price": 900_000,
            "currency": "CLP",
        }, "ibanez")
        db.update_listing(r1["id"], favorite=True, hidden=True)
        r2, _ = db.upsert_listing({
            "source": "facebook",
            "external_id": "cons-2",
            "url": "https://www.facebook.com/marketplace/item/888002/",
            "title": "Ibanez RG421",
            "price": 300_000,
            "currency": "CLP",
        }, "ibanez")
        db.update_price(r2["id"], 650)  # precio abreviado (<10k)
        st = db.stats(scope="local")
        self.assertEqual(st["favorites"], 0)
        self.assertEqual(st["dropped"], 0)

        # Foto de Mi setup guardada en photo_blobs se restaura automáticamente cuando falta en disco (modo nube)
        fname = "a1b2c3d4_ff0011.png"
        fake_webp = b"RIFF\x18\x00\x00\x00WEBPVP8 " + (b"z" * 100)
        db.save_photo_blobs([(f"setup:{fname}", "image/webp", fake_webp)])
        restored = misetup.photo_path("a1b2c3d4", fname)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.read_bytes(), fake_webp)
        from hub import photos
        self.assertEqual(photos.guess_type(restored), "image/webp")


if __name__ == "__main__":
    unittest.main()
