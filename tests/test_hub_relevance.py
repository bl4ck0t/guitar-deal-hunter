"""Títulos reales vistos en Facebook Marketplace."""
import unittest

from hub.relevance import classify

CASES = {
    "guitarra": [
        "Guitarra Ibanez con amplificador", "Ibanez AZ2204N", "V o P Epiphone Emperor Swingster",
        "Fender Stratocaster American Pro I + cápsulas VMod II", "Guitarra LTD EC-50 pedal american sound",
        "Pack completo guitarra eléctrica + amplificador + 5 pedales + Zoom 505 + accesorios",
        "FGN Iliad Dark Evolution (Japan) 10/10 + Soft Case Reunion Blues", "Electrica semi Holow",
        "Guitarra eléctrica con mástil de squier california y cuerpo de lenga.", "Guitarra y pedalera",
        "Permuta/venta cort source 335 +rockbag", "Guitarra Squier Classic Vibe 60s Jazzmaster Sonic Blue",
        "Guitarra eléctrica con estuche", "Vendo guitarra con precio bajo", "Ibanez Coreana RG27SP",
        "Solar A1.6 Vinter", "Solar guitars A1.6C", "E-II TE-7 Bare Knuckle", "RGAIX7U impecable", "Mayones Setius",
        "Jackson Dinky japonesa (rojo swirl) puente GOTOH", "Hermosa Ibanez RG 7321 7 cuerdas, negra, con Seymor Duncan Black Winter en el puente",
        "Vimana Kepler - Headless 7 Cuerdas Multiescala", "RG 170premium", "PERMUTO SCHECTER 7 CUERDAS POR DOBLE PEDAL DE BATERIA",
    ],
    "bajo": ["Bajo Ibanez GSR190", "IBANEZ SRX705 UNA PIEZA ASH CAPSULAS BASSLINE", "PACK BAJO IBANEZ + AMPLIFICADOR",
             "Bjo Squier Jazz Bass Vintage modified 70", "bajo steinberger",
             "Ibanez TMB100 Bajo Electrico 4 cuerdas + Atril, funda y Amplificador de bajo Hartke"],
    "acustica": ["Guitarra Electroacústica Ibanez V40CE-OPN + Bolso acolchado RockBag", "Guitarra Ibanez V40-OPN",
                 "Ibanez electroacustica Nylon Frh10n", "Guitarra Fender Newporter"],
    "equipo": ["Permuto pedal Boss por guitarra Ibanez", "Amplificador Marshall MG30DFX guitarra electrica", "Capsulas Fender Stratocaster", "Puente Ibanez", "Suhr Riot | Pedal de Distorsión",
               "Mastil fender Stratocaster Classic 60s Lacquer", "Ibanez Edge Pro original japonés upgrade",
               "Se vende pedalera multiefecto para guitarra eléctrica zoom g1x four", "BATERIA ELÉCTRICA ROLAND TD25KV",
               "Batería y Guitarra Rock Band 4 para PS4 / PS5", "INTERFAZ DE AUDIO FOCUSRITE SCARLETT 2i2",
               "Amplificador de guitarra eléctrica o electroacústica."],
    "otro": ["✨SE ARRIENDA AMPLIA Y HERMOSA HABITACIÓN EN PEDRO AGUIRRE CERDA 🏡", "Condominio Mantagua arriendo",
             "Panel solar 550W", "Lámpara solar LED 100w", "Apple Watch SE (GPS + Cellular) (2a. generación)", "Intercooler der. Porsche Cayenne 2015 al 18, original"],
}


class RelevanceTest(unittest.TestCase):
    def test_titles(self):
        for kind, titles in CASES.items():
            for title in titles:
                with self.subTest(title=title):
                    self.assertEqual(classify(title), kind)

    def test_description_rescues_vague_title(self):
        self.assertEqual(classify("Vendo joya", "Guitarra eléctrica coreana, 2005"), "guitarra")


if __name__ == "__main__":
    unittest.main()


class VehicleTest(unittest.TestCase):
    def test_cars_are_not_ltd_guitars(self):
        self.assertEqual(classify("2025 Ford ranger ltd 4x4 3.0 aut"), "otro")
        self.assertEqual(classify("LTD EC-1000 Deluxe"), "guitarra")
        self.assertEqual(classify("Guitarra ESP LTD, cambio por auto"), "guitarra")
