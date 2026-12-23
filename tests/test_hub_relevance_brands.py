"""Guitarras buenas que el filtro por palabras apartaba sin que nadie las revisara."""
import unittest

from hub.relevance import BASS, GEAR, GUITAR, OTHER, classify


class BrandTests(unittest.TestCase):
    def test_good_guitars_are_not_set_aside(self):
        for title in ("Ernie Ball John Petrucci Majesty 6", "Yamaha sg3000 1985", "Tom Anderson Drop Top 2021", "BC RICH JRV STANDARD + GIGBAG", "Peavey Wolfgang Special",
                      "Jasckson Pro Standard Crakle Effect 90", "Ephiphone Firebird", "VENDO o PERMUTO ibanezGRG170dx", "2003 Paul Reed Smith Custom 24",
                      "Fender Telecaster 1999 Sunburst – Mástil de maple Mx", "VoP - Stratocaster cuerpo sólido Caoba"):
            self.assertEqual(classify(title), GUITAR, title)

    def test_parts_drums_and_unrelated_things_stay_out(self):
        for title in ("Cuerpo Guitarra Eléctrica Squier Stratocaster Affinity", "Vendo Gretsch USA Custom 22x18 - 13 - 16 (Chile)", "Vendo o permuto mástil Stratocaster"):
            self.assertEqual(classify(title), GEAR, title)
        for title in ("Mayonesa kraft", "Jeans talla 40", "Vendo departamento", "2025 Ford ranger ltd 4x4 3.0 aut", "Mandolina Godin A8", "Banjo Fender"):
            self.assertEqual(classify(title), OTHER, title)
        self.assertEqual(classify("Guitarra Ibanez + mandolina"), GUITAR)

    def test_a_bass_that_only_its_description_admits(self):
        self.assertEqual(classify("ESP Stream Original Series (Japón)", "Vendo este increíble bajo, funda incluida"), BASS)
        for title, text in (("Ibanez RG550", "La vendo bajo su precio"), ("Ibanez RG550", "Vendo bajo el valor comercial"), ("Guitarra ESP Horizon", "Vendo mi bajo también")):
            self.assertEqual(classify(title, text), GUITAR, text)


if __name__ == "__main__":
    unittest.main()
