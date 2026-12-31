"""El trato: qué cosa tuya conviene entregar, cuánta plata pondrías y cómo pesa eso en la nota."""
import unittest
from unittest.mock import patch

from hub import deal, ranker, revision, scoring
from hub.ranker import _expand

MINE = [
    {"id": "a", "marca": "Gibson", "modelo": "Les Paul Studio", "permuta": "si", "valor_ejemplar": 1_340_000},
    {"id": "b", "marca": "Ibanez", "modelo": "RGIB6 barítona", "permuta": "si", "valor_ejemplar": 700_000},
    {"id": "c", "marca": "Neural DSP", "modelo": "Nano Cortex", "tipo": "equipo", "permuta": "si", "valor_manual": 580_000},
    {"id": "d", "marca": "Ibanez", "modelo": "J.Custom RG8420ZD", "permuta": "muy_buena", "valor_ejemplar": 2_490_000},
    {"id": "e", "marca": "Ibanez", "modelo": "GRG220DEX", "permuta": "no"},
]
CFG = {"budget_max_clp": 800_000, "trade_first": True, "my_guitars": MINE}


def ad(price, text="", source="facebook", **more):
    return {"id": "x", "source": source, "title": "Ibanez RG", "description": text, "price": price, **more}


class OfferTest(unittest.TestCase):
    def test_only_what_you_marked_and_one_item_per_trade(self):
        self.assertEqual([x["short"] for x in deal.offers(CFG)], ["Gibson", "Barítona", "Nano Cortex"])
        self.assertEqual(deal.limit(CFG), 2_140_000)  # la Gibson más el efectivo, no la suma de todo

    def test_picks_the_item_that_needs_least_cash(self):
        for price, item, cash in ((2_000_000, "Gibson", 660_000), (1_340_000, "Gibson", 0), (1_300_000, "Barítona", 600_000), (1_000_000, "Barítona", 300_000),
                                  (650_000, "Nano Cortex", 70_000)):
            best = deal.best(price, CFG)
            self.assertEqual((best["short"], best["cash"]), (item, cash), price)
        self.assertIsNone(deal.best(560_000, CFG))  # todo lo tuyo vale más: nadie te paga la diferencia
        self.assertIsNone(deal.best(650, CFG))  # precio abreviado
        self.assertIsNone(deal.best(900_000, {**CFG, "my_guitars": []}))


class AcceptsTest(unittest.TestCase):
    def test_the_ad_speaks_first_then_the_ai(self):
        yes, no, mute = ad(1, "Vendo o permuto"), ad(1, "Solo venta, no permuto"), ad(1, "Cuerdas nuevas, cambio de pastillas")
        self.assertEqual([deal.accepts(x, {}) for x in (yes, no, mute)], [True, False, None])
        self.assertIs(deal.accepts(mute, {"parts": {"sin_permuta": True}}), False)
        self.assertIs(deal.accepts(yes, {"parts": {"sin_permuta": True}}), True)
        self.assertIs(deal.accepts(yes, {"parts": {"sin_permuta": True}, "before_note": {"cal": 8}}), False)  # lo anotaste tú después de preguntar
        self.assertIs(deal.accepts(ad(1, source="permuta"), {}), True)

    def test_more_ways_of_saying_it(self):
        for text, want in (("precio $400.000 venta o cambio", True), ("consultas serias. Priorizo venta.", True), ("la vendo por cambio de estilo", None),
                           ("se le hizo cambio de cuerdas", None), ("VOP Ibanez", True), ("🚫 Solo venta · no se aceptan permutas", False)):
            self.assertIs(revision.trade(ad(1, text)), want, text)

    def test_a_no_said_with_other_words(self):
        for text in ("No estoy buscando permutas", "NO RESPONDO A PERMUTAS", "Nada de permutas.", "no me interesa ningún tipo de permuta", "No se aceptan permutas",
                     "No puedo permutar, pero acepto Mercado Libre", "no permuto", "sin permutas", "solo venta"):
            self.assertIs(revision.trade(ad(1, text)), False, text)
        for text in ("No me cierro a la posibilidad de permutas", "Permuto. No tengo apuro en vender o permutar", "Permuto por Jackson. No recibo nada más como permuta",
                     "Vendo o permuto. No realizo cambios mano a mano", "Solo la vendo porque no la uso, recibo guitarra en parte de pago"):
            self.assertIs(revision.trade(ad(1, text)), True, text)
        for text in ("Solo la vendo por no uso", "Sin cambios, todo original"):
            self.assertIsNone(revision.trade(ad(1, text)), text)

    def test_what_they_want_in_return(self):
        self.assertEqual(revision.wanted_swap(ad(1, "Solo permuto por Charvel Desolation DS-1 o venta.")), "Charvel Desolation DS-1 o venta")
        self.assertIsNone(revision.wanted_swap(ad(1, "Permuto guitarra")))
        self.assertEqual(revision.wanted_swap(ad(1, "Permuto por algo clásico )esta joya suena increíble")), "algo clásico")
        self.assertEqual(revision.wanted_swap(ad(1, "Permuto por " + "guitarra " * 20)), " ".join(["guitarra"] * 10) + "…")


class DealTest(unittest.TestCase):
    def test_cash_limit(self):
        self.assertEqual(deal.of(ad(2_000_000, "Vendo o permuto"), CFG), {"acepta": True, "con": "Gibson", "pone": 660_000})
        self.assertEqual(deal.of(ad(2_500_000, "Vendo o permuto"), CFG)["falta"], 360_000)
        only_sale = deal.of(ad(1_500_000, "Solo venta"), CFG)
        self.assertEqual(only_sale, {"acepta": False, "falta": 700_000})  # sin permuta hay que pagarla entera
        self.assertNotIn("falta", deal.of(ad(700_000, "Solo venta"), CFG))
        self.assertEqual(deal.of(ad(None, "Permuto"), CFG), {"acepta": True})
        self.assertIsNone(deal.of(ad(900_000, source="reverb"), CFG))

    def test_offer_that_asks_for_something_you_do_not_trade(self):
        asks = "Te la ofrecen a cambio de tu {} y te pasan $90.000. Es una permuta."
        row = ad(2_580_000, asks.format("Ibanez J.Custom RG8420ZD"), "permuta")
        # Lo que piden no lo entregas: cuenta como cualquier otra de ese precio, con lo que podrías ofrecer tú.
        self.assertEqual(deal.of(row, CFG), {"acepta": True, "ofrecida": True, "piden": "RG8420ZD", "con": "Gibson", "pone": 1_240_000, "falta": 440_000})
        self.assertEqual([v for _, v in deal.rows(deal.of(row, CFG), row["price"], CFG)], [-8, -27.5])
        self.assertEqual(deal.told(row, CFG), "se la ofrecen, pero por su RG8420ZD, que no entrega; habría que contraofertar; "
                         "entregando su Gibson pone $1.240.000: pasa su tope de efectivo por $440.000")
        self.assertEqual(deal.of(ad(1_500_000, asks.format("Gibson Les Paul Studio 1996"), "permuta"), CFG), {"acepta": True, "ofrecida": True})

    def test_mercado_libre_is_cash_unless_the_ad_says_it_trades(self):
        silent, says = ad(1_500_000, source="mercadolibre"), ad(1_500_000, "Vendo o permuto", "mercadolibre")
        self.assertEqual(deal.of(silent, CFG), {"acepta": None, "lejos": True, "falta": 700_000})
        self.assertIn("solo en efectivo", deal.told(silent, CFG))
        self.assertIsNone(deal.opening(silent, CFG))
        self.assertEqual(deal.of(says, CFG)["con"], "Gibson")
        self.assertEqual(deal.of(ad(1_500_000), CFG)["con"], "Gibson")  # Marketplace: se le pregunta

    def test_without_the_preference_it_only_informs(self):
        cfg = {**CFG, "trade_first": False}
        self.assertEqual(deal.rows(deal.of(ad(2_000_000, "Permuto"), cfg), 2_000_000, cfg), [])
        self.assertEqual(deal.rows(deal.of(ad(700_000, "Solo venta"), cfg), 700_000, cfg), [])
        self.assertEqual([v for _, v in deal.rows(deal.of(ad(880_000, "Solo venta"), cfg), 880_000, cfg)], [-5])  # pasarse del tope pesa igual
        self.assertNotIn("con", deal.of(ad(500_000), cfg))  # le alcanza en efectivo: no hace falta entregar nada


class ScoreTest(unittest.TestCase):
    def score(self, row):
        ai = _expand({"cal": 8, "niv": 8, "est": 8, "base": row["price"], "v": "buena", "b": "Ibanez", "m": "RG1570"})
        return scoring.apply({**ai, "trato": deal.of(row, CFG, ai)}, row["price"], CFG)

    def test_trades_go_up_and_out_of_reach_goes_down(self):
        base = self.score(ad(1_500_000))["score"]
        yes, no, far = self.score(ad(1_500_000, "Permuto")), self.score(ad(1_500_000, "Solo venta")), self.score(ad(4_500_000))
        self.assertEqual(yes["score"], base + 8)
        self.assertEqual(no["score"], base - 8 - 40)
        self.assertEqual(far["score"], base - 40)
        self.assertEqual(self.score(ad(300_000, "Permuto"))["score"], self.score(ad(300_000))["score"])  # más barata que todo lo tuyo: que permute no suma
        self.assertIn(["Acepta permuta", 8.0], yes["breakdown"]["extra"])  # siempre a la vista
        self.assertEqual(yes["raw"], yes["score"])  # también decide cuáles se analizan primero


class NoteTest(unittest.TestCase):
    def test_if_you_like_one_its_twins_are_not_punished(self):
        row = {"id": "a", "title": "RG1527", "ai": {"parts": {"est": 8}}}
        twin = {"id": "b", "title": "RG1527", "description": "Puente Gotoh", "ai": {}}
        for g, sim, want, peers in ((3, -12, 0, []), (-15, -30, -15, [0]), (-15, 10, 10, [0]), (5, 5, 5, [0])):
            out = {"g": g, "est": 8, "sp": False, "x": None, "datos": {}, "respuesta": "Ok", "para_modelo": True, "aplicar_a": [0], "g_similares": sim}
            with patch.object(ranker, "_call", return_value={"structured_output": out}) as call:
                got = ranker.rescore_note(row, [{"role": "user", "text": "me interesa, lo malo es el puente"}], {}, [twin])
            self.assertEqual((got["g_similares"], got["aplicar_a"]), (want, peers))
            self.assertIn("Puente Gotoh", call.call_args.args[0])


class PriceAndSellerTest(unittest.TestCase):
    def test_an_inflated_price_lowers_the_score(self):
        ai = {**_expand({"cal": 8, "niv": 8, "est": 8, "base": 1_000_000, "v": "buena", "b": "Ibanez", "m": "RG1570"}), "price_basis": {"certeza": "alta"}}
        score = lambda price: scoring.apply(ai, price, {})
        self.assertFalse(score(1_050_000)["breakdown"]["extra"])  # un precio normal solo desempata
        self.assertEqual(score(1_300_000)["breakdown"]["extra"], [["Pide 30% más de lo que vale", -12.0], ["Precio alto sin ser una guitarra buenísima", -15]])
        great = scoring.apply({**ai, "level": {"niv": 9}}, 1_300_000, {})["breakdown"]["extra"]
        self.assertEqual(great, [["Pide 30% más de lo que vale", -12.0]])  # una buenísima solo paga el sobreprecio
        self.assertEqual(score(2_500_000)["breakdown"]["extra"][0][1], -20)

    def test_a_seller_to_avoid(self):
        cfg = {"avoid_sellers": "Pedro Pérez | ⚡\n", "my_roles": [{"nombre": "7 cuerdas"}, {"nombre": "Drop"}, {"nombre": "Modelos deseados"}]}
        for seller, title, want in (("pedro perez", "RG", True), ("Pedro Pérez Soto", "RG", False), (None, "⚡️Vendo RG", True), ("Ana", "⚡️Vendo RG", False), (None, "RG", False)):
            self.assertIs(scoring.avoided({"seller": seller, "title": title}, cfg), want, (seller, title))
        self.assertFalse(scoring.avoided({"title": "RG"}, {}))
        ai = {**_expand({"cal": 8, "niv": 8, "est": 8, "base": 1_000_000, "v": "buena", "b": "Ibanez", "m": "RG1570"}), "evitado": True}
        less = lambda **level: any(n.startswith("Vendedor") for n, _ in scoring.apply({**ai, "level": level}, 1_000_000, cfg)["breakdown"]["extra"])
        self.assertTrue(less(sirve="Para tu rol «Drop»."))
        self.assertTrue(less(sirve="A medias para tu rol «7 cuerdas»."))
        for level in ({"niv": 9}, {"sirve": "Para tu rol «7 cuerdas»."}, {"sirve": "Para tu rol «Modelos deseados»."}):
            self.assertFalse(less(**level), level)


class WordsTest(unittest.TestCase):
    def test_what_the_agents_read(self):
        self.assertEqual(deal.told(ad(2_000_000, "Permuto"), CFG), "acepta permuta; entregando su Gibson pone $660.000")
        self.assertEqual(deal.told(ad(3_000_000), CFG), "no dice si acepta permuta; entregando su Gibson pone $1.660.000: pasa su tope de efectivo por $860.000")
        self.assertEqual(deal.told(ad(1_500_000, "Solo venta"), CFG), "no acepta permuta; cuesta $1.500.000 en efectivo: pasa su tope de efectivo por $700.000")

    def test_opening_never_gives_the_limit_away(self):
        self.assertEqual(deal.opening(ad(2_000_000, "Permuto"), CFG), {"entrego": "Gibson Les Paul Studio", "pongo": 500_000, "acepta_permuta": True})
        self.assertEqual(deal.opening(ad(3_000_000, "Permuto"), CFG)["pongo"], 800_000)
        self.assertIsNone(deal.opening(ad(300_000, "Permuto"), CFG))  # nunca se pide plata a favor
        self.assertEqual(deal.opening(ad(1_340_000, "Permuto"), CFG), {"entrego": "Gibson Les Paul Studio", "acepta_permuta": True})
        self.assertEqual(deal.told(ad(300_000, "Permuto"), CFG), "acepta permuta; cuesta $300.000 en efectivo")
        self.assertIsNone(deal.opening(ad(4_000_000), CFG))  # ni con todo le alcanza: no hay propuesta que hacer


if __name__ == "__main__":
    unittest.main()
