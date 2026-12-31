"""Pruebas del estudio de mercado global, tope de precio nueva y bandas por segmento."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from hub import db, fichas, jobs, market_study, mejoras, ranker, server, tasacion, trade


class MarketStudyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_conn = db._conn
        self._old_db = db.DB_PATH
        self._old_data_dir = db.DATA_DIR
        db._conn = None
        db.DATA_DIR = Path(self._tmp.name)
        db.DB_PATH = Path(self._tmp.name) / "hub.db"
        db.conn()

    def tearDown(self):
        if db._conn is not None:
            try:
                db._conn.close()
            except Exception:
                pass
        db._conn = self._old_conn
        db.DB_PATH = self._old_db
        db.DATA_DIR = self._old_data_dir
        self._tmp.cleanup()

    def test_classify_segment_covers_major_brands_and_tiers(self):
        self.assertEqual(market_study.classify_segment("Ibanez", "PIA3761 Stallion White", origin="Japón"), "ibanez_signature_jp")
        self.assertEqual(market_study.classify_segment("Ibanez", "RG5121 Prestige", origin="Japón"), "ibanez_prestige")
        self.assertEqual(market_study.classify_segment("Ibanez", "J.Custom RG8420ZD", origin="Japón"), "ibanez_jcustom")
        self.assertEqual(market_study.classify_segment("Ibanez", "GRG220DEX", origin="China"), "ibanez_gio")
        self.assertEqual(market_study.classify_segment("ESP", "E-II Horizon NT-II", origin="Japón"), "esp_eii")
        self.assertEqual(market_study.classify_segment("ESP LTD", "EC-1000 Deluxe", origin="Corea"), "esp_ltd_1000")
        self.assertEqual(market_study.classify_segment("Jackson", "RR2 USA", origin="USA"), "jackson_usa")
        self.assertEqual(market_study.classify_segment("Gibson", "Les Paul Studio", origin="USA"), "gibson_studio_tribute")
        self.assertEqual(market_study.classify_segment("PRS", "SE Mark Holcomb SVN", origin="Indonesia"), "prs_se")
        self.assertEqual(market_study.classify_segment("Strandberg", "Boden Original NX 8"), "strandberg")

    def test_retail_cap_prevents_fair_price_exceeding_new_store_price(self):
        # Caso real: Ibanez PIA3761 nueva en tienda Chile a $2.500.000, pero Reverb usado inflado a US$3.000–3.260.
        ficha = {
            "nombre": "Ibanez PIA3761 Steve Vai Signature",
            "origen": "Japón",
            "precios_at": db.now(),
            "usd": [3000, 3260],
            "usd_mid": 3130,
            "usd_n": 3,
            "nuevo_clp": 2_500_000,
            "nuevo_url": "https://www.audiomusica.com/ibanez-pia3761",
        }
        study = market_study.get_study(rows=[])
        val = fichas.value(ficha, [], 1000, 1.0, study=study, model_key="ibanez pia3761")
        self.assertIsNotNone(val)
        self.assertTrue(val.get("tope_nueva"))
        self.assertEqual(val["nueva_clp"], 2_500_000)
        self.assertEqual(val["nueva_src"], "chile")
        self.assertEqual(val["segmento"], "Ibanez Signature Japón (PIA / JEM / UV)")
        # El precio justo usado NUNCA puede quedar sobre el techo (~78% de $2.5M = $1.95M)
        self.assertLessEqual(val["valor"], 2_000_000)
        self.assertLess(val["valor"], 2_500_000)

    def test_blends_used_history_with_retail_fair_ratio(self):
        # Ibanez Prestige nueva $2.000.000 (~70% = $1.400.000); usados en Chile a $1.500.000.
        ficha = {
            "nombre": "Ibanez RG5121 Prestige",
            "origen": "Japón",
            "precios_at": db.now(),
            "usd": [1350, 1550],
            "usd_mid": 1450,
            "usd_n": 3,
            "nuevo_clp": 2_000_000,
        }
        study = market_study.get_study(rows=[])
        val = fichas.value(ficha, [1_500_000, 1_550_000, 1_450_000], 1000, 1.0, study=study, model_key="ibanez rg5121 prestige")
        self.assertIsNotNone(val)
        self.assertFalse(val.get("tope_nueva", False))
        self.assertEqual(val["ratio_usado"], 0.7)
        # Mezcla prolija entre histórico usado y 70% de nueva: queda en torno a $1.42M
        self.assertGreaterEqual(val["valor"], 1_350_000)
        self.assertLessEqual(val["valor"], 1_500_000)

    def test_used_prices_are_checked_against_the_new_one(self):
        study = market_study.get_study(rows=[])
        def val(usd, **more):
            ficha = {"nombre": "Ibanez RG5121 Prestige", "origen": "Japón", "precios_at": db.now(), "usd": [usd, usd], "usd_mid": usd, "usd_n": 3, "nuevo_clp": 2_000_000, **more}
            return fichas.value(ficha, [], 1000, 1.0, study=study, model_key="ibanez rg5121 prestige")
        for usd, want, low, high in ((1950, "parece_nueva", 1_400_000, 1_400_000), (1700, "mas_cara", 1_400_000, 1_560_000), (1400, "coincide", 1_400_000, 1_400_000), (1000, "mas_barata", 1_000_000, 1_200_000)):
            got = val(usd)
            self.assertEqual((got["contraste"], got["usada_estimada"], got["usada_hallada"]), (want, 1_400_000, usd * 1000))
            self.assertTrue(low <= got["valor"] <= high, got)
        self.assertEqual(val(1950, nuevo_de="reemplazo")["certeza"], "baja")
        self.assertEqual(val(1950, nuevo_de="antiguo")["valor"], 1_950_000)  # un precio de lista viejo no corrige a los usados de hoy

    def test_every_model_is_checked_against_its_appraisal(self):
        study = market_study.get_study(rows=[])
        guess = {"nueva": 2000, "tipo": "X", "usada": 1400, "seguro": 3}
        def val(asks=(), factor=1.0, **sheet):
            return fichas.value({"nombre": "Ibanez RG5121 Prestige", "origen": "Japón", **{"tasada": guess, **sheet}}, list(asks), 1000, factor, study=study, model_key="ibanez rg5121 prestige")
        alone = val()
        self.assertEqual((alone["valor"], alone["nueva_clp"], alone["nueva_de"], alone["certeza"]), (1_400_000, 2_000_000, "estimada", "baja"))
        self.assertEqual(val([1_450_000, 1_500_000])["certeza"], "media")  # los avisos y la tasación dicen lo mismo
        inflated = val([2_100_000, 2_200_000])  # dos avisos que piden lo de una nueva no fijan el precio
        self.assertEqual((inflated["valor"], inflated["contraste"]), (1_400_000, "parece_nueva"))
        self.assertGreater(val([1_900_000, 1_950_000, 2_000_000, 2_050_000])["valor"], 1_600_000)  # cuatro sí pesan más que una estimación
        used = {"precios_at": db.now(), "usd": [1800, 1900], "usd_mid": 1850, "usd_n": 3}
        self.assertLess(val(factor=1.21, **used)["valor"], 1_800_000)  # llevar a Chile un precio de afuera no lo deja como nuevo
        self.assertLess(val(tasada={**guess, "tipo": "E", "usada": 1000})["valor"], val(tasada={**guess, "usada": 1000})["valor"])  # la nueva es solo un equivalente
        cheap = val([500_000, 550_000, 600_000, 900_000])  # la tasación es una sola voz: no les gana a cuatro avisos
        self.assertLess(cheap["valor"], 900_000)
        self.assertEqual(val(nuevo_clp=1_200_000)["nueva_de"], "estimada")  # una «nueva» que no calza con su serie era de otra cosa
        self.assertEqual(val(nuevo_clp=1_900_000)["nueva_clp"], 1_900_000)

    def test_appraisal_lines(self):
        up = mejoras.read("0|7.5|6|7,5|1|$320.000|3|Fishman Fluence\n1|9|6|10|2|100000|2|EMG 81\n2|7|6|6|0|0|3|nada\nhola\n9|7|6|8|1|1|3|x", 3)
        self.assertEqual((up[0]["queda"], up[0]["costo"], up[0]["que"], "que" in up[2], len(up)), (7.5, 320_000, "Fishman Fluence", False, 3))
        ads = mejoras.read_ads("0|Schecter Diamond de fábrica|A|5|7,5|$385.000|Nazgûl y Sentient|7,2|$735.000|10|1.000.000|Clavijas\n1|Seymour Duncan Jazz y TB-4|A|6|8|300000|DiMarzio|8|1|8|1|nada\n2|no se sabe|X|5|8|300000|EMG|8|1|8|1|nada\n"
                               "3|Duncan Designed HB-102 de fábrica|F|4|7|300000|EMG 81/85|7|1|7|1|nada\n4|V7 y V8 de fábrica|F|8|9|300000|DiMarzio|8|1|8|1|nada\n5|EMG-HZ de fábrica|F|5|7|300000|EMG 81/85|7|600000|7|600000|nada", 6)
        self.assertEqual([i for i in ads if ads[i].get("que")], [0, 3, 5])  # unas pastillas buenas no se cambian, aunque el agente lo proponga
        row = {"title": "KM-7", "description": "Impecable", "ai": {}}
        ad = {**ads[0], "h": mejoras._sign(row)}
        self.assertEqual((mejoras.of(row, up[0], ad, 6)["queda"], mejoras.of(row, {**up[0], "base": 6}, ad, 6)["queda"]), (7.5, 7))  # la base manda
        self.assertEqual(mejoras.of(row, up[0], ad, 6)["etapas"], [{"queda": 7.5, "costo": 550_000}, {"queda": 9.5, "costo": 815_000}])  # las pastillas van a precio de usadas; nunca baja, ni pasa del tope de su base
        self.assertEqual(mejoras.read_ads("0|OEM|A|5|7|300000|Nazgûl|7|600000|8|900000|Floyd Rose Original", 1)[0]["extra"], "")  # el puente no se toca
        for name in ("luthier", "potencial"):
            text = ranker.skill(name)
            self.assertTrue(text.startswith("Eres luthier") and "Responde SOLO una línea" in text, name)
        self.assertEqual((ad["extra"], ads[5]["extra"]), ("Clavijas", ""))
        self.assertIsNone(mejoras.of({**row, "description": "Le puse EMG"}, up[0], ad, 6))  # el aviso cambió: hay que leerlo de nuevo
        self.assertIsNone(mejoras.of(row, up[0], None, 6)); self.assertIsNone(mejoras.of(row, up[0], ad, None))
        got = tasacion.read("0|1499|X|950|3\n1 | $2000 | E | 2600 | 2\n2|900|X|1000|3\nhola\n9|900|X|500|3\n3|999999|X|5|1", 5)
        self.assertEqual(got, {0: {"nueva": 1499, "tipo": "X", "usada": 950, "seguro": 3}, 1: {"nueva": 2000, "tipo": "E", "usada": 2600, "seguro": 2}})

    def test_a_vague_name_does_not_turn_a_copy_into_a_bargain(self):
        guess, backed = {"valor": 2_790_000, "certeza": "baja"}, {"valor": 2_790_000, "certeza": "alta"}
        for basis, own, seen, want in ((guess, 450_000, False, True), (guess, 6_000_000, False, True), (guess, 1_800_000, True, False), (backed, 450_000, False, False), (backed, 450_000, True, True), (guess, None, True, False)):
            self.assertIs(fichas.other_version(basis, own, seen), want, (basis, own, seen))

    def test_a_reposted_ad_counts_once(self):
        asks, seen = {}, {}
        for price, seller in ((900_000, "Ana"), (900_000, "Ana"), (900_000, None), (900_000, "Beto"), (950_000, None), (950_000, "Ana"), (5, "Ana")):
            fichas.add_ask(asks, seen, "k", {"price": price, "seller": seller})
        self.assertEqual(asks, {"k": [900_000, 950_000]})

    def test_one_far_off_price_does_not_move_the_center(self):
        self.assertAlmostEqual(fichas._center([(1000, 1), (1000, 1), (5000, 3)]), 1000)
        self.assertIsNone(fichas._center([]))

    def test_a_search_without_used_prices_keeps_the_ones_already_checked(self):
        old = {"ok": True, "nombre": "RG5170B", "usd": [1395, 1899], "usd_mid": 1650, "usd_n": 3, "precios": [], "precios_at": db.now()}
        found = {"precios": [], "usd": [], "usd_mid": None, "usd_n": 0, "nuevo_usd": 1954, "nuevo_de": "reemplazo"}
        with patch("hub.ranker.price", return_value=found), patch("hub.db.merge_ficha") as saved:
            fichas.reprice("k", old, [], {})
            fichas.reprice("k", {**old, "precios_at": "2020-01-01T00:00:00+00:00"}, [], {})
        kept, stale = (c.args[1] for c in saved.call_args_list)
        self.assertEqual((kept["usd"], kept["nuevo_usd"], kept["nuevo_clp"], stale["usd"]), ([1395, 1899], 1954, None, []))

    def test_sheets_without_a_new_price_are_searched_again(self):
        self.assertFalse(fichas.priced({"precios_at": db.now(), "usd": [900, 1000]}))
        self.assertTrue(fichas.priced({"precios_at": db.now(), "precios_v": fichas.PRICES_V}))
        self.assertTrue(fichas.priced({"precios_at": db.now(), "nuevo_usd": 1500}))

    def test_retail_only_fallback_gives_clean_fair_estimate(self):
        ficha = {
            "nombre": "Ibanez RG550 Genesis",
            "origen": "Japón",
            "nuevo_clp": 1_200_000,
        }
        study = market_study.get_study(rows=[])
        val = fichas.value(ficha, [], 1000, 1.0, study=study, model_key="ibanez rg550 prestige")
        self.assertIsNotNone(val)
        self.assertEqual(val["valor"], 840_000)  # 70% de $1.200.000
        self.assertEqual(val["certeza"], "media")

    def test_vintage_guitar_is_exempt_from_new_retail_cap(self):
        ficha = {
            "nombre": "Gibson Les Paul Custom",
            "origen": "USA",
            "anios": "1978-1981",
            "precios_at": db.now(),
            "usd": [4500, 5200],
            "usd_mid": 4800,
            "usd_n": 3,
            "nuevo_clp": 4_000_000,
        }
        study = market_study.get_study(rows=[])
        val = fichas.value(ficha, [], 1000, 1.0, study=study, model_key="gibson les paul custom 1978")
        self.assertIsNotNone(val)
        self.assertFalse(val.get("tope_nueva", False))
        self.assertGreaterEqual(val["valor"], 4_500_000)

    def test_segment_peer_guardrail_pulls_low_certainty_outlier(self):
        # Simulamos 6 avisos reales de Ibanez Prestige en Chile entre $1.0M y $1.4M
        rows = [
            {"id": f"fb:{i}", "source": "facebook", "title": f"Ibanez RG1570 Prestige #{i}", "price": p, "ai": {"brand": "Ibanez", "model": f"RG157{i} Prestige", "verdict": "buena"}}
            for i, p in enumerate([1_000_000, 1_100_000, 1_150_000, 1_200_000, 1_300_000, 1_400_000])
        ]
        study = market_study.get_study(rows=rows)
        self.assertEqual(study["segments"]["ibanez_prestige"]["local_n"], 6)
        # Una Prestige con 1 sola muestra inflada (certeza baja, sin precio nueva) a US$3.200 ($3.2M)
        ficha = {"nombre": "Ibanez RG652 Prestige", "origen": "Japón", "precios_at": db.now(), "usd": [3200], "usd_mid": 3200, "usd_n": 1}
        val = fichas.value(ficha, [], 1000, 1.0, study=study, model_key="ibanez rg652 prestige")
        self.assertIsNotNone(val)
        self.assertTrue(val.get("ajustado_segmento"))
        self.assertLess(val["valor"], 3_200_000)
        self.assertEqual(val["muestras_segmento"], 6)

    def test_run_study_persists_ai_calibration_and_api_returns_it(self):
        fake_res = {
            "_provider": "google",
            "_used_search": True,
            "result": json.dumps({
                "summary": "Mercado chileno estable: Ibanez Prestige retiene ~70% usada.",
                "diagnosis": {
                    "market_regime": "comprador",
                    "regime_reason": "Inventario lento en gamas altas permite contraofertar 10%-12%.",
                    "executive_summary": "El mercado chileno muestra prima en avisos publicados frente al precio de tienda nueva.",
                    "key_findings": ["Ibanez Prestige nueva en tienda ronda $1.9M-$2.5M; usadas reales cierran en $1.2M-$1.6M."],
                    "negotiation_playbook": ["Ancla siempre contra precio nueva en tienda chilena con garantía."],
                },
                "segments": {
                    "ibanez_prestige": {
                        "used_ratio": 0.69,
                        "max_ratio": 0.77,
                        "liquidity": "media",
                        "bid_ask_discount": 0.10,
                        "retention_grade": "A",
                        "new_clp_band": [1_550_000, 2_550_000],
                        "used_clp_band": [950_000, 1_650_000],
                        "note": "Audiomusica y Reverb coinciden en 69% usado.",
                    }
                },
                "sources": ["https://www.audiomusica.com/guitarras"],
            }),
        }
        with patch.object(ranker, "_call", return_value=fake_res):
            res = market_study.run_study(db.get_settings(), lambda _m: None)
        self.assertTrue(res["ok"])
        self.assertEqual(res["updated_segments"], 1)

        client = TestClient(server.app)
        resp = client.get("/api/market-study")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["diagnosis"]["market_regime"], "comprador")
        self.assertEqual(body["diagnosis"]["source"], "ai+telemetry")
        self.assertTrue(body["diagnosis"]["key_findings"])
        self.assertTrue(body["diagnosis"]["negotiation_playbook"])
        seg = body["segments"]["ibanez_prestige"]
        self.assertEqual(seg["used_ratio"], 0.69)
        self.assertEqual(seg["max_ratio"], 0.77)
        self.assertEqual(seg["liquidity"], "media")
        self.assertEqual(seg["retention_grade"], "A")
        self.assertEqual(seg["bid_ask_discount"], 0.10)

    def test_selling_strategies_fast_optimal_patient_trade_and_store_cap(self):
        seg_ctx = {
            "label": "Ibanez J.Custom (Japón)",
            "liquidity": "baja",
            "retention_grade": "A",
            "bid_ask_discount": 0.12,
            "peer_low": 2_200_000,
            "peer_high": 3_400_000,
            "is_vintage": False,
        }
        res = market_study.selling_strategies(
            2_500_000,
            seg_ctx,
            nueva_clp=3_200_000,
            current_ask=3_000_000,
            on_sale=True,
        )
        by_id = {s["id"]: s for s in res["estrategias"]}
        self.assertEqual(set(by_id.keys()), {"rapida", "equilibrada", "paciente", "permuta"})
        # Orden económico lógico: rápida < justa < equilibrada <= paciente (topada bajo 92% de tienda nueva)
        self.assertLess(by_id["rapida"]["publicar"], 2_500_000)
        self.assertGreater(by_id["equilibrada"]["publicar"], 2_500_000)
        self.assertGreaterEqual(by_id["paciente"]["publicar"], by_id["equilibrada"]["publicar"])
        self.assertTrue(by_id["paciente"]["tope_tienda"])
        self.assertLessEqual(by_id["paciente"]["publicar"], 2_950_000)
        self.assertEqual(res["diagnostico_aviso"]["estrategia"], "paciente")

    def test_trade_card_uses_ficha_images_without_photos_name_error_and_logs_details(self):
        # Regresión del bug `NameError: name 'photos' is not defined` en trade.card() al tasar en Mi setup.
        db.save_ficha("ibanez rg8420zd", {
            "ok": True,
            "nombre": "Ibanez J.Custom RG8420ZD",
            "origen": "Japón",
            "precios_at": db.now(),
            "usd": [2400, 2800],
            "usd_mid": 2600,
            "usd_n": 3,
            "nuevo_clp": 3_400_000,
            "src": ["https://reverb.com/item/123"],
            "imagenes": [{"url": "https://images.reverb.com/image/upload/v1/test.jpg", "source": "Reverb"}],
        })
        logs: list[str] = []
        card = trade.card(
            {"marca": "Ibanez", "modelo": "RG8420ZD", "estado": 8, "detalles": ""},
            db.get_settings(),
            logs.append,
        )
        self.assertEqual(card["foto"], "https://images.reverb.com/image/upload/v1/test.jpg")
        self.assertTrue(card.get("valor_ejemplar"))
        self.assertTrue(any("Valoración lista:" in m for m in logs))

    def test_job_error_logs_origin_frame_and_level(self):
        import time

        def boom(_log):
            raise RuntimeError("fallo de prueba")

        j = jobs.start("test_err", "Tarea prueba", boom)
        for _ in range(40):
            if j["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(j["status"], "error")
        self.assertTrue(any(e.get("lvl") == "error" and "RuntimeError" in e["msg"] for e in j["log"]))
        self.assertTrue(any(e.get("lvl") == "error" and e["msg"].startswith("Origen:") for e in j["log"]))

    def test_buying_strategy_uses_age_leverage_and_retail_cap(self):
        # Caso real: Jackson USA Select SL1 publicada hace 149 días a $2.990.000
        listing = {
            "id": "fb:sl1",
            "source": "facebook",
            "title": "Jackson Soloist SL1 Made in USA",
            "price": 2_990_000,
            "posted_at": "2026-07-23T12:00:00+00:00",
            "ai": {
                "brand": "Jackson",
                "model": "USA Select Soloist SL1",
                "verdict": "buena",
                "fair_price_clp": 3_100_000,
                "price_basis": {
                    "segmento": "Jackson USA Select / Custom",
                    "liquidez_segmento": "baja",
                    "retencion_segmento": "A",
                    "spread_negociacion": 0.12,
                    "certeza": "media",
                },
            },
        }
        plan = market_study.buying_strategy(listing, study=market_study.get_study(rows=[]))
        self.assertIsNotNone(plan)
        self.assertEqual(plan["palanca"], "alta")
        self.assertLess(plan["abrir_en"], plan["tope_max"])
        self.assertLessEqual(plan["tope_max"], 2_990_000)
        self.assertLess(plan["reventa_rapida"], plan["tope_max"])
        self.assertIn("días publicada", plan["palanca_razon"])

    def test_buying_advice_is_one_clear_sentence_for_each_price(self):
        def said(price, **basis):
            listing = {"id": "x", "source": "facebook", "title": "Ibanez RG1570", "price": price, "ai": {
                "brand": "Ibanez", "model": "RG1570", "verdict": "buena", "fair_price_clp": 1_000_000, "price_basis": {"spread_negociacion": 0.09, **basis}}}
            plan = market_study.buying_strategy(listing, study=market_study.get_study(rows=[]))
            for key in ("abrir_en", "tope_max"):
                self.assertIn(f"${plan[key]:,}".replace(",", "."), plan["veredicto"])
            self.assertNotRegex(plan["veredicto"], r"\d,\d|\$\d+k|\dM\b|\. [a-z]")
            return plan["veredicto"]
        self.assertTrue(said(700_000).startswith("Está 30% bajo lo que vale."))
        self.assertTrue(said(1_000_000).startswith("El precio es justo."))
        self.assertTrue(said(1_300_000).startswith("Piden 30% más de lo que vale."))
        self.assertTrue(said(1_300_000, nueva_clp=1_350_000).startswith("Cuesta casi lo mismo que nueva en tienda ($1.350.000)."))

    def test_listing_endpoint_includes_buy_plan_and_reprice_works(self):
        row, _ = db.upsert_listing({
            "source": "facebook",
            "external_id": "test-pia",
            "url": "https://www.facebook.com/marketplace/item/999/",
            "title": "Ibanez PIA3761 Stallion White",
            "price": 2_550_000,
            "currency": "CLP",
            "location": "Las Condes",
            "posted_at": "2026-09-15T10:00:00+00:00",
        })
        lid = row["id"]
        db.update_listing(
            lid,
            ai={
                "brand": "Ibanez",
                "model": "PIA3761",
                "verdict": "buena",
                "fair_price_clp": 2_000_000,
                "parts": {"cal": 8, "niv": 9, "est": 9, "base": 2_000_000, "nota": 0, "riesgo": 0, "mods": 0, "orig": 1, "tope": None, "permuta": False, "descartada": False, "seguro": True},
            },
            ai_score=76,
        )
        db.save_ficha("ibanez pia3761", {"ok": True, "nombre": "Ibanez PIA3761", "origen": "Japón", "src": ["https://ibanez.com"]})
        client = TestClient(server.app)
        resp = client.get(f"/api/listings/{lid}")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("buy_plan", body)
        self.assertEqual(body["buy_plan"]["palanca"], "alta")
        self.assertLess(body["buy_plan"]["abrir_en"], 2_000_000)

        with patch.object(
            ranker,
            "price",
            return_value={
                "precios": [],
                "usd": [2200, 2500],
                "usd_mid": 2350,
                "usd_n": 3,
                "nuevo_clp": 2_500_000,
                "nuevo_url": "https://www.audiomusica.com/pia3761",
            },
        ):
            res = jobs.reprice_listing(lid, lambda _m: None)
        self.assertEqual(res["nuevo_clp"], 2_500_000)
        # Base 8/10 queda acotada a <= $1.95M y con estado 9/10 (+3%) queda en ~$2.01M (muy bajo $2.5M nueva)
        self.assertLessEqual(res["fair_price_clp"], 2_050_000)
        self.assertLess(res["fair_price_clp"], 2_500_000)

    def test_spaceless_boutique_key_classifies_and_avoids_mass_market_premium(self):
        # Regresión del caso real Aristides 080S (`key="aristides080s"` sin espacio):
        # 1) Nunca cae en Cort/Yamaha/Harley Benton (`mid_generic`)
        # 2) En segmento boutique ilíquido en Chile no se infla con +15% sobre Reverb USA
        ficha = {
            "nombre": "Aristides 080S",
            "precios_at": db.now(),
            "usd": [2750, 4700],
            "usd_mid": 3500,
            "usd_n": 9,
        }
        rows = [
            {"id": f"fb:b{i}", "source": "facebook", "title": f"Mayones Duvell 7 #{i}", "price": p, "ai": {"brand": "Mayones", "model": "Duvell 7", "verdict": "buena"}}
            for i, p in enumerate([1_900_000, 2_100_000, 2_300_000, 2_500_000, 2_700_000, 2_900_000, 3_000_000])
        ]
        study = market_study.get_study(rows=rows)
        val = fichas.value(ficha, [], 1013, 1.15, study=study, model_key="aristides080s")
        self.assertIsNotNone(val)
        self.assertIn("Boutique", val["segmento"])
        self.assertEqual(val["liquidez_segmento"], "baja")
        self.assertLessEqual(val["factor"], 1.0)
        self.assertTrue(val.get("ajustado_segmento"))
        # Antes se disparaba a $4.09M-$4.21M; ahora aterriza en ~$3.1M acorde al mercado boutique real en Chile
        self.assertLess(val["valor"], 3_400_000)


if __name__ == "__main__":
    unittest.main()
