"""Filtro local: ¿el aviso es una guitarra eléctrica?

Facebook rellena las búsquedas con avisos sin relación. Este filtro los aparta antes de
leer su detalle o gastar cuota de Claude. Nada se borra: quedan en «Descartados» y se
pueden recuperar a mano. Ante la duda se deja pasar, y Claude decide.
"""
from __future__ import annotations

import re
import unicodedata

GUITAR, BASS, ACOUSTIC, GEAR, OTHER = "guitarra", "bajo", "acustica", "equipo", "otro"

_BASS = re.compile(
    r"\b(?:bajo|bjo|bass|bajos|sting\s?ray|bongo|sadowsky|spector|precision (?:american|deluxe|player|standard))\b|\bsoun?d?gear\b|\b(?:gsr|srx|srh|srf|btb|tmb)\s?-?\d+|\bsr\s?-?\d{3,4}\b")
_ACOUSTIC = re.compile(
    r"\b(?:electro\s?-?acusticas?|acusticas?|acoustic|nylon|newporter|ukelele|ukulele|charango|guitarron)\b"
    r"|\bguitarra (?:clasica|de palo)\b|\bibanez (?:v|aw|aeg|pf|ga)\d+")
_GEAR = re.compile(
    r"\b(?:amplificador(?:es)?|ampli|amp|cabezal|combo|pedal(?:es)?|pedalera|multiefectos?|interfaz|interface|"
    r"mastil|neck only|clavijas?|clavijeros?|pastillas?|capsulas?|pickups?|puente|edge pro|estuche|funda|hardcase|"
    r"organo|gabinete|cabinet|caja acustica|atril|soporte|correa|cuerdas sueltas|bateria|platillos?|ride|crash|teclado|piano|sintetizador|microfono|"
    r"parlantes?|rock band|guitar hero|cables?|pickguard|case|rockbag|calibracion|^partes|repuestos|accesorios|articulos|"
    r"compro|dvds?|cds?|vinilos?|vinil|libros?|gorros?|zapatos?|zapatillas?|poleras?|michael jackson)\b")
# Partes que suelen nombrarse como característica: "Jackson Dinky japonesa puente Gotoh".
_FEATURE = re.compile(r"clavij|pastilla|capsula|pickup|puente|estuche|funda|hardcase|case")
_NOUN = re.compile(r"\bguitarras?\b|\bguitar\b(?! hero)")
_BRAND = re.compile(
    r"\b(?:stratocaster|strato?|telecaster|jazzmaster|les paul|flying v|superstrat|"
    r"semi\s?-?hol+ow|hol+ow\s?body|fender|squier|gibson|epiphone|ibanez|esp|ltd|jackson|charvel|schecter|prs|"
    r"suhr|fgn|fujigen|cort|soloking|harley benton|washburn|godin|tagima|steinberger|gretsch|g\s?&\s?l|"
    r"music ?man|sterling|strandberg|kiesel|tokai|greco|burny|edwards|pacifica|"
    r"mayones|caparison|blackat|carvin|hamer|aristides|evh|parallaxe|e-ii|setius|solar (?:guitars?|[a-z]{1,3}\s?\d)|kramer|agile|vimana|chapman|westone|rg[a-z]{0,4}\s?-?\d+[a-z]*)\b")
# Autos y otras cosas que Facebook mete en las búsquedas («Ford Ranger LTD» no es una ESP LTD).
_VEHICLE = re.compile(
    r"\b(?:camioneta|automovil|auto|vehiculo|4x4|4x2|4wd|awd|sedan|hatchback|suv|pickup truck|kilometraje|kms?|diesel|bencinero|"
    r"automatica|mecanica|ford (?:ranger|f-?150|explorer|ltd|mustang|focus|fiesta|ecosport|territory|maverick)|toyota|hilux|chevrolet|nissan|"
    r"mazda|kia|hyundai|suzuki|peugeot|renault|mitsubishi|volkswagen|subaru|jeep|dodge|ram \d{4}|moto|motocicleta)\b|\b\d\.\d\s?(?:aut|mec|at|mt|tdi|cc)\b")
# Lo que sigue a "+", "con", "incluye"… es un extra, no lo que se vende.
_EXTRA = re.compile(r"(?:\+|\bcon|\bmas|\bincluye|\by|/|\bjunto a)\s*(?:\w+\s+){0,2}$")


def normalize(text: str | None) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in t if not unicodedata.combining(c)))


def classify(title: str | None, description: str | None = None) -> str:
    t = normalize(title)
    # «Permuto Schecter por pedal»: lo que sigue a "por" es lo que pide, no lo que ofrece.
    if re.search(r"\b(?:permuto|permuta|cambio)\b", t) and (offer := re.split(r"\bpor\b", t)[0]) and (_NOUN.search(offer) or _BRAND.search(offer)):
        t = offer
    noun = _NOUN.search(t)
    if _VEHICLE.search(t) and not noun:
        return OTHER
    if re.match(r"(?:busco|se busca|compro|buscando)\b", t):  # aviso de alguien que busca, no que vende
        return OTHER
    gear = _GEAR.search(t)

    # Lo que se nombra primero es lo que se vende: "Amplificador … guitarra" vs "Guitarra … + amplificador".
    bass = _BASS.search(t)
    if gear and _FEATURE.match(gear[0]) and _BRAND.search(t[:gear.start()]):
        gear = None
    gear_first = gear and not (bass and bass.start() < gear.start())
    if gear_first and (not noun or gear.start() < noun.start()) and not _EXTRA.search(t[:gear.start()]):
        return GEAR
    if bass and (not noun or bass.start() < noun.start()) and not _EXTRA.search(t[:bass.start()]):
        return BASS
    if _ACOUSTIC.search(t):
        return ACOUSTIC
    if noun or _BRAND.search(t):
        return GUITAR
    # Título sin pistas ("Vendo permuto joya"): basta con que la descripción lo diga.
    if re.search(r"\bguitarra electrica\b", normalize(description)):
        return GUITAR
    return OTHER
