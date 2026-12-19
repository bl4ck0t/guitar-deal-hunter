"""Lectura de la respuesta línea a línea de Claude (sin llamar a Claude)."""
import unittest
from datetime import date

from hub import fichas, photos, scoring
from hub.jobs import equipo
from hub.ranker import ClaudeError, clean_prices, price_year, parallel, reach, _check_rejection, _expand, _LineReader, _seen, drop_contradicted, drop_unsupported


guarded = equipo.guarded


class LineReaderTest(unittest.TestCase):
    def test_rows_split_across_chunks_and_noise(self):
        rows = []
        r = _LineReader(rows.append)
        for chunk in ['```json\n{"i":0,"s":7', '0}\n{"i":1,', 'roto\n', '{"i":2}']:
            r.feed(chunk)
        self.assertEqual([x["i"] for x in rows], [0])
        r.close()
        self.assertEqual([x["i"] for x in rows], [0, 2])


ROW = {"cal": 8, "niv": 8, "est": 8, "base": 1_200_000, "v": "buena"}
CFG = {"budget_max_clp": 1_800_000, "trade_max_clp": 3_500_000}


def score(price, **kw):
    return scoring.apply(_expand({**ROW, **kw}), price, CFG)


class ExpandTest(unittest.TestCase):
    def test_valid(self):
        out = _expand({**ROW, "cal": 14, "base": 450000.0, "pro": "una", "h": "ok"})
        self.assertEqual((out["parts"]["cal"], out["parts"]["base"], out["pros"], out["red_flags"]), (10, 450000, ["una"], []))

    def test_rejects_bad_rows(self):
        self.assertIsNone(_expand({"v": "buena"}))
        self.assertIsNone(_expand({**ROW, "v": "inventado"}))


class NotAGuitarTest(unittest.TestCase):
    def test_answer_without_level_is_accepted_so_it_is_not_asked_again(self):
        self.assertEqual(_expand({**ROW, "v": "no_es_guitarra", "cal": 0, "niv": None, "base": None})["verdict"], "no_es_guitarra")
        self.assertIsNone(_expand({**ROW, "niv": None}))


class ScoreTest(unittest.TestCase):
    def test_original_beats_slightly_cheaper_refinished(self):
        stock, stripped = score(1_000_000), score(900_000, est=5.5)
        self.assertGreater(stock["score"], stripped["score"])
        self.assertGreater(stock["fair_price_clp"], stripped["fair_price_clp"])
        self.assertLess(stock["score"] - stripped["score"], 10)

    def test_cheaper_is_better_and_small_change_is_small(self):
        a, b = score(1_000_000)["score"], score(1_100_000)["score"]
        self.assertTrue(0 <= a - b <= 2)  # el precio solo desempata: la nota es calidad y gusto

    def test_caps_notes_and_budget(self):
        self.assertEqual(score(1_000_000, x="Marca que el perfil rechaza")["score"], 30)
        self.assertEqual(score(1_000_000, t=45)["score"], 45)
        self.assertEqual(score(1_000_000)["score"] - score(1_000_000, g=-40)["score"], 40)
        self.assertEqual(score(9_000_000, base=9_000_000)["score"], score(9_000_000, base=9_000_000, sp=True)["score"])  # el presupuesto no resta: es solo un indicador
        self.assertLessEqual(score(650_000, v="sin_datos", base=None)["score"], 45)
        self.assertEqual(score(650)["breakdown"]["rows"][2][1], 2.5)  # precio de relleno: ni suma ni resta

    def test_a_brutal_one_beats_a_regular_bargain(self):
        brutal, regular = score(1_000_000, cal=7, niv=9.5), score(800_000, cal=8, niv=6)
        self.assertGreater(brutal["score"], regular["score"])

    def test_too_cheap_is_a_warning_not_a_bargain(self):
        odd, fine = score(400_000), score(800_000)
        self.assertEqual((odd["verdict"], fine["verdict"]), ("buena", "ganga"))
        self.assertLess(odd["score"], fine["score"])

    def test_same_model_shares_yardstick(self):
        p = [_expand({**ROW, "cal": c, "base": b})["parts"] for c, b in ((8, 1_200_000), (9, 1_150_000), (8, 1_250_000))]
        self.assertEqual([x["base"] for x in scoring.level(p)], [1_200_000] * 3)
        far = [_expand({**ROW, "base": b})["parts"] for b in (500_000, 1_000_000, 1_050_000)]
        self.assertNotIn("base", scoring.level(far)[0])  # otra versión del modelo: se respeta


class ModelCapTest(unittest.TestCase):
    def test_cap_belongs_to_the_model(self):
        a, b = (_expand({**ROW, "cal": 4, **k})["parts"] for k in ({}, {"t": 45}))
        self.assertEqual([x["tope"] for x in scoring.level([a, b])], [45, 45])
        self.assertEqual([x["tope"] for x in scoring.level([{**a, "cal": 8}, {**b, "cal": 8}])], [None, None])


class PriceTest(unittest.TestCase):
    YEAR = date.today().year
    FOUND = f"Links: https://tienda.com/a https://tienda.com/b https://tienda.com/c https://reverb.com/item/2702479-x https://reverb.com/item/96016914-y {YEAR}. Sold for $1,500.00, $600 and US$700; listed $2,100, C$650, €900 and 800 USD."

    def p(self, usd, **k):
        return {"usd": usd, "usada": True, "vendida": True, "misma": True, "url": "https://tienda.com/a", "fecha": self.YEAR, **k}

    def test_only_prices_written_in_the_search_results_survive(self):
        got = clean_prices([self.p(600), self.p(700, url="https://tienda.com/b"), self.p(800, vendida=False, url="https://tienda.com/c"), self.p(650), self.p(900), self.p(555), self.p(1500, misma=False),
                            self.p(700, url="https://reverb.com/inventado"), self.p(2100, usada=False), {"usd": "x"}, None], self.FOUND)
        self.assertEqual([x["usd"] for x in got["precios"]], [600, 700, 800, 1500])
        self.assertEqual((got["usd"], got["usd_mid"], got["usd_n"]), ([600, 744], 700, 3))
        self.assertEqual(clean_prices([self.p(1500, misma=False)], self.FOUND)["usd"], [])

    def test_old_listings_do_not_set_the_price(self):
        old, new = "https://reverb.com/item/2702479-x", "https://reverb.com/item/96016914-y"
        self.assertEqual(price_year(old, 2026, "2026"), 2016)  # el número de aviso manda sobre lo que diga Claude
        got = clean_prices([self.p(1500, url=old), self.p(700, url=new), self.p(800, url=new)], self.FOUND)
        self.assertEqual((got["usd"], got["usd_n"], len(got["precios"])), ([700, 700], 1, 3))  # y un aviso con dos precios es un solo dato
        self.assertEqual(clean_prices([self.p(1500, url=old)], self.FOUND)["usd"], [])
        self.assertEqual(clean_prices([self.p(600, fecha=None)], self.FOUND)["usd_n"], 0)  # sin fecha no da certeza

    def test_certainty_needs_real_prices_that_agree(self):
        sheet = {"precios_at": "2026-12-16T00:00:00+00:00", "usd": [600, 744], "usd_mid": 700, "usd_n": 3}
        self.assertEqual(fichas.value(sheet, [], 1000)["certeza"], "alta")
        self.assertEqual(fichas.value({**sheet, "usd_n": 1}, [], 1000)["certeza"], "baja")
        self.assertIsNone(fichas.value({"usd": [600, 744]}, [], 1000))  # rango antiguo, sin precios comprobados ni fecha
        self.assertEqual(fichas.value(None, [700_000, 720_000, 750_000], 1000)["certeza"], "media")

    def test_no_bargain_without_backing(self):
        ai = {**_expand({**ROW, "base": 1_000_000}), "price_basis": None}
        self.assertEqual(scoring.apply(ai, 600_000, {})["verdict"], "buena")
        self.assertEqual(scoring.apply({**ai, "price_basis": {"certeza": "alta"}}, 600_000, {})["verdict"], "ganga")


class GuardTest(unittest.TestCase):
    def test_one_failure_does_not_stop_the_team_but_an_empty_quota_does(self):
        def agent(x):
            raise ClaudeError(x)
        logs = []
        parallel(guarded(agent, logs.append, "Tasador"), ["JSON inválido", "se colgó"], 2)
        self.assertEqual(len(logs), 2)
        with self.assertRaises(ClaudeError):
            parallel(guarded(agent, logs.append, "Tasador"), ["You've hit your session limit"], 1)


class ReachTest(unittest.TestCase):
    def test_money_is_checked_by_code(self):
        money = {"budget_max_clp": 1_800_000, "trade_max_clp": 3_500_000}
        got = [reach({"price": p, "ai": {"parts": {"sin_permuta": no}}}, money)[0] for p, no in
               ((1_500_000, True), (2_600_000, True), (2_600_000, False), (4_000_000, False), (None, False))]
        self.assertEqual(got, [True, False, None, False, None])


class RejectionTest(unittest.TestCase):
    def test_only_what_the_profile_names(self):
        profile = "Ya tengo: Ibanez RG8420ZD J.Custom. No quiero la marca VOS."
        for row, stays in (({"b": "Ibanez", "m": "JEM7 BSB", "x": "ya tiene una J.Custom"}, False),
                           ({"b": "Ibanez", "m": "RG8420ZD", "x": "ya la tiene"}, True), ({"b": "VOS", "m": "ST", "x": "marca rechazada"}, True)):
            r = _expand({**ROW, **row})
            _check_rejection(r, profile)
            self.assertEqual(r["parts"]["descartada"], stays)


class PhotoTest(unittest.TestCase):
    def test_each_photo_once_and_large(self):
        base = "https://http2.mlstatic.com/D_NQ_NP_"
        got = photos.best([base + "646412-MLC121585959090_122026-R-jackson.webp", base + "2X_646412-MLC121585959090_122026-F-jackson.webp",
                           base + "2X_800064-MLC121013972016_112026-E--esp.webp", "https://scontent.fbcdn.net/a.jpg"])
        self.assertEqual(got, [base + "2X_646412-MLC121585959090_122026-F.webp", base + "2X_800064-MLC121013972016_112026-F.webp",
                               "https://scontent.fbcdn.net/a.jpg"])

    def test_what_is_seen_beats_the_sheet(self):
        seen = _seen({"cuerdas": 6, "puente": "fijo, cuerdas a través del cuerpo", "mastil": "apernado", "pastillas": "EMG"})
        self.assertEqual(seen, {"cuerdas": 6, "puente": "fijo", "mastil": "apernado", "pastillas": "EMG"})
        r = _expand({**ROW, "pro": ["Posible Floyd y mástil pasante", "Clavijeros Gotoh"]})
        drop_contradicted(r, seen)
        self.assertEqual(r["pros"], ["Clavijeros Gotoh"])
        r["questions_for_seller"] = ["¿Puente Floyd original?", "¿Modelo exacto?", "¿Mástil pasante o apernado?"]
        drop_contradicted(r, seen)
        self.assertEqual(r["questions_for_seller"], ["¿Modelo exacto?"])
        self.assertEqual(_seen({"puente": None, "mastil": "no se ve"}), {})


class FichaTest(unittest.TestCase):
    def test_invented_specs_are_removed(self):
        r = _expand({**ROW, "b": "ESP", "m": "SE-185MS", "h": "ESP multiescala ideal para 7 cuerdas", "pro": ["Multiescala japonesa", "Incluye estuche"]})
        drop_unsupported(r, "ESP SE-185MS Exotic Wood Series 1985")
        self.assertNotIn("multiescala", r["headline"].lower())
        self.assertEqual(r["pros"], ["Incluye estuche"])
        r = _expand({**ROW, "h": "Siete cuerdas con Fishman"})
        drop_unsupported(r, "Schecter KM-7 con Fishman Fluence")
        self.assertEqual(r["headline"], "Siete cuerdas con Fishman")

    def test_value_uses_local_ads_and_abroad(self):
        self.assertIsNone(fichas.value(None, [900_000], 1000))  # un solo aviso no es un mercado
        v = fichas.value({"precios_at": "x", "usd": [900, 1100]}, [1_000_000, 1_200_000, 1_100_000], 1000)
        self.assertTrue(1_000_000 <= v["valor"] <= 1_045_000 and v["avisos"] == 3)
        wrong = fichas.value({"precios_at": "x", "usd": [3000, 3200]}, [1_000_000, 1_200_000, 1_100_000], 1000)
        self.assertEqual((wrong["valor"], wrong["usd"]), (1_040_000, []))
        mix = fichas.value({"precios_at": "x", "usd": [549, 2144]}, [600_000, 800_000], 1000)  # dos versiones en la misma ficha: mandan los avisos
        self.assertEqual((mix["valor"], mix["usd"]), (660_000, []))


class PriceVerdictTest(unittest.TestCase):
    def test_label_follows_fair_price(self):
        from hub.scoring import price_verdict as v
        self.assertEqual(v("buena", 3_000_000, 2_700_000), "cara")
        self.assertEqual(v("muy_buena", 3_000_000, 3_200_000), "buena")
        self.assertEqual(v("buena", 700_000, 1_000_000), "ganga")
        self.assertEqual(v("ganga", 650, 650_000), "buena")  # precio de relleno
        self.assertEqual(v("sospechosa", 100_000, 900_000), "sospechosa")
        self.assertEqual(v("buena", 500_000, None), "buena")


class ModelKeyTest(unittest.TestCase):
    def test_same_model_written_differently(self):
        from hub.scoring import model_key as k
        a = lambda m, b="Ibanez", v="buena": k({"brand": b, "model": m, "verdict": v})
        self.assertEqual(a("RG1527 Prestige"), a("Prestige RG1527"))
        self.assertEqual(a("RG 570"), a("RG570 (2003)"))
        self.assertNotEqual(a("RG1527"), a("RG1570"))
        self.assertNotEqual(a("Kelly", "Jackson"), a("Soloist", "Jackson"))
        self.assertIsNone(a("RG1527", v="sin_datos"))
        self.assertIsNone(k(None))


if __name__ == "__main__":
    unittest.main()


class StringCountTest(unittest.TestCase):
    def test_photos_must_agree(self):
        from hub.ranker import agreed
        self.assertEqual(agreed([6, 6, 6, 7]), 6)
        self.assertIsNone(agreed([6, 7]))  # se contradicen: queda por confirmar
        self.assertIsNone(agreed([7]))  # una sola foto no basta
        self.assertEqual(agreed([7, 7, 7, 7, 7]), 7)

    def test_disagreement_triggers_a_blind_count(self):
        l = {"title": "LEF Custom USA", "description": "", "seen": {"cuerdas": 6}, "ai": {"seen": {"cuerdas": 7}}}
        self.assertEqual(equipo.claims(l, {"ok": True, "cuerdas": None}), {6, 7})
        self.assertEqual(equipo.claims({**l, "title": "Ibanez 7 cuerdas", "seen": {}, "ai": {"seen": {"cuerdas": 7}}}, None), {7})


class TradeTest(unittest.TestCase):
    def test_money_and_accounts(self):
        from hub import trade
        self.assertEqual(trade.money({"dinero": {"monto": 300000, "paga": "el"}}), 300000)
        self.assertEqual(trade.money({"dinero": {"monto": 300000, "paga": "yo"}}), -300000)
        self.assertEqual(trade.money({"dinero": {"monto": 300000, "paga": "nadie"}}), 0)
        acc = trade.accounts({"valor_ejemplar": 3_000_000}, {"valor_ejemplar": 2_200_000}, 300_000)
        self.assertEqual((acc["diferencia_pareja"], acc["balance"]), (800_000, -500_000))
        self.assertNotIn("balance", trade.accounts({}, {"valor_ejemplar": 1}, 0))


class SetupTest(unittest.TestCase):
    def test_same_model_family_only(self):
        from hub.misetup import _same_model
        self.assertTrue(_same_model("ibanez rg1570", "ibanez rg1570z"))
        self.assertFalse(_same_model("ibanez rg7421", "ibanez rg"))  # aviso sin modelo: no calza con nada
        self.assertFalse(_same_model("ibanez rg550", "jackson rg550"))

    def test_sale_prices(self):
        from hub.misetup import sale
        s = sale({"valor_ejemplar": 2_000_000, "venta": True, "precio_venta": 3_500_000})
        self.assertEqual((s["publicar"], s["rapida"], s["tu_precio"]["diff"]), (2_160_000, 1_800_000, 75))
        self.assertEqual(sale({}), {})


class CoverTest(unittest.TestCase):
    def test_cover_goes_first_and_bad_answers_are_ignored(self):
        from hub import db, ranker
        row = {"photos": '["a", "b", "c"]', "cover": '{"url": "c", "n": 3}'}
        self.assertEqual(db._row(row)["photos"], ["c", "a", "b"])
        self.assertEqual(db._row({**row, "cover": '{"url": "z"}'})["photos"], ["a", "b", "c"])
        real, ranker._call = ranker._call, lambda *a, **k: {"result": '{"i":0,"portada":2,"es":"equipo"}\n{"i":1,"portada":9}\nbasura'}
        import hub.photos
        thumb, hub.photos.thumb = hub.photos.thumb, lambda u, side=384: b"x"
        try:
            self.assertEqual(ranker.pick_covers([{"photos": ["a", "b"]}, {"photos": ["a", "b"]}], {}), {0: {"portada": 2, "es": "equipo"}})
        finally:
            ranker._call, hub.photos.thumb = real, thumb


class FactsTest(unittest.TestCase):
    def test_ficha_wins_and_texts_are_cleaned(self):
        from hub.ranker import facts_of, ficha_facts, scrub
        ficha = {"ok": True, "mastil": "pasante", "puente": "Floyd Rose Original"}
        self.assertEqual(ficha_facts(ficha), {"mastil": "pasante"})  # el puente no: hay versiones con Floyd y con puente fijo
        self.assertEqual(facts_of({"seen": {"mastil": "apernado", "revisado": 1}}, ficha), {"mastil": "apernado"})
        res = {"headline": "Floyd japonesa de nivel pro, pero apernada... igual mástil pasante: sirve thrasher con Floyd.",
               "pros": ["Mástil pasante japonés"], "cons": ["Apernada, no pasante", "6 cuerdas, no cumple rol de 7"], "questions_for_seller": []}
        scrub(res, facts_of({}, ficha))
        self.assertEqual(res["headline"], "Floyd japonesa de nivel pro, mástil pasante, sirve thrasher con Floyd.")
        self.assertEqual(res["cons"], ["6 cuerdas, no cumple rol de 7"])
        self.assertEqual(res["pros"], ["Mástil pasante japonés"])

    def test_negation_of_the_wrong_thing_stays(self):
        from hub.ranker import scrub
        res = {"pros": ["No es apernada: mástil pasante"], "cons": [], "headline": "Pasante de verdad, sin tornillos."}
        scrub(res, {"mastil": "pasante"})
        self.assertEqual(res["pros"], ["No es apernada: mástil pasante"])


    def test_true_statements_survive(self):
        from hub.ranker import scrub
        res = {"cons": ["Apernada: no cumple rol thrasher neck-through", "Floyd pero apernada"], "pros": ["construcción neck-through confirmada en foto"], "headline": "x"}
        scrub(res, {"mastil": "apernado"})
        self.assertEqual(res["cons"], ["Apernada: no cumple rol thrasher neck-through", "Floyd pero apernada"])
        self.assertEqual(res["pros"], ["construcción neck-through confirmada en foto"])
