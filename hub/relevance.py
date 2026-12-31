"""Filtro local: ¿el aviso es una guitarra eléctrica?

Facebook rellena las búsquedas con avisos sin relación. Este filtro los aparta antes de
leer su detalle o gastar cuota de Claude. Nada se borra: quedan en «Descartados» y se
pueden recuperar a mano. Ante la duda se deja pasar, y Claude decide.
"""
from __future__ import annotations

import re
import unicodedata

GUITAR, BASS, ACOUSTIC, GEAR, OTHER = "guitarra", "bajo", "acustica", "equipo", "otro"
HARDWARE = "hardware"  # lo único suelto que interesa: Floyds y pastillas de guitarra

_BASS = re.compile(
    r"\b(?:bajo|bjo|bass|bajos|sting\s?ray|bongo|sadowsky|spector|precision (?:american|deluxe|player|standard))\b|\bsoun?d?gear\b|\b(?:gsr|srx|srh|srf|btb|tmb)\s?-?\d+|\bsr\s?-?\d{3,4}\b")
_ACOUSTIC = re.compile(
    r"\b(?:electro\s?-?acusticas?|acusticas?|acoustic|nylon|newporter|ukelele|ukulele|charango|guitarron)\b"
    r"|\bguitarra (?:clasica|de palo)\b|\bibanez (?:v|aw|aeg|pf|ga)\d+")
_GEAR = re.compile(
    r"\b(?:amplificador(?:es)?|ampli|amp|cabezal|combo|pedal(?:es)?|pedalera|multiefectos?|interfaz|interface|"
    r"mastil|cuerpos?(?! (?:solido|macizo))|tambor|bombo|redoblante|snare|hi ?hat|shell ?pack|\d{2} ?x ?\d{1,2} - \d{2}|neck only|clavijas?|clavijeros?|pastillas?|capsulas?|pickups?|puente|edge pro|estuche|funda|hardcase|"
    r"organo|gabinete|cabinet|caja acustica|atril|soporte|correa|cuerdas sueltas|bateria|platillos?|ride|crash|teclado|piano|sintetizador|microfono|"
    r"parlantes?|rock band|guitar hero|cables?|pickguard|case|rockbag|calibracion|^partes|repuestos|accesorios|articulos|"
    r"compro|dvds?|cds?|vinilos?|vinil|libros?|gorros?|zapatos?|zapatillas?|poleras?|michael jackson)\b")
# Partes que suelen nombrarse como característica: "Jackson Dinky japonesa puente Gotoh".
_FEATURE = re.compile(r"clavij|pastilla|capsula|pickup|puente|estuche|funda|hardcase|case")
_NOUN = re.compile(r"\bguitarras?\b|\bguitar\b(?! hero)")
_INSTRUMENT = re.compile(r"\b(?:mandolinas?|mandolas?|banjos?|charangos?|violin(?:es)?|violas?|violonchelos?|cellos?|contrabajos?|saxo(?:fon(?:es)?)?|trompetas?|acordeon(?:es)?|arpas?|cajon peruano)\b")
_BRAND = re.compile(
    r"\b(?:stratocaster|strato?|telecaster|jazzmaster|les paul|flying v|superstrat|"
    r"semi\s?-?hol+ow|hol+ow\s?body|fender|squier|gibson|epiphone|ibanez|esp|ltd|jackson|charvel|schecter|prs|"
    r"suhr|fgn|fujigen|cort|soloking|harley benton|washburn|godin|tagima|steinberger|gretsch|g\s?&\s?l|"
    r"music ?man|sterling|strandberg|kiesel|tokai|greco|burny|edwards|pacifica|"
    r"majesty|petrucci|paul reed smith|tom anderson|vigier|shawn lane|balaguer|reverend|framus|fernandes|spira|b\.?\s?c\.?\s?rich|warlock|mockingbird|razorback|"
    r"dean (?:ml|v|z|dime|vendetta|custom|cadillac|exile)|wolfgang|revstar|yamaha sg\s?-?\d+|teisco|guyatone|heritage (?:standard|h-?1\d\d)|eastman sb\d+|xotic xs\w*|duesenberg|"
    r"hagstrom|rickenbacker|danelectro|parker (?:fly|nitefly)|ormsby|skervesen|legator|abasi|nick johnston|firebird|starfire|jet js|goc vajra|"
    r"mayones|caparison|blackat|carvin|hamer|aristides|evh|parallaxe|e-ii|setius|solar (?:guitars?|[a-z]{1,3}\s?\d)|kramer|agile|vimana|chapman|westone|rg[a-z]{0,4}\s?-?\d+[a-z]*)\b")
# Un modelo antes de «mástil» o «cuerpo» indica que se describe una guitarra entera: "Telecaster 1999, mástil de maple".
_MODEL = re.compile(r"\b(?:stratocaster|strato?|telecaster|jazzmaster|les paul|flying v|[a-z]{1,4}\s?-?\d{2,4}[a-z]*)\b")
# Marcas que se reconocen aunque vengan mal escritas («Jasckson», «Ephiphone») o pegadas al modelo («ibanezGRG170dx»).
_MAKERS = ("ibanez", "jackson", "schecter", "epiphone", "gibson", "charvel", "squier", "strandberg", "sterling", "aristides", "godin")
# Autos y otras cosas que Facebook mete en las búsquedas («Ford Ranger LTD» no es una ESP LTD).
_VEHICLE = re.compile(
    r"\b(?:camioneta|automovil|auto|vehiculo|4x4|4x2|4wd|awd|sedan|hatchback|suv|pickup truck|kilometraje|kms?|diesel|bencinero|"
    r"automatica|mecanica|ford (?:ranger|f-?150|explorer|ltd|mustang|focus|fiesta|ecosport|territory|maverick)|toyota|hilux|chevrolet|nissan|"
    r"mazda|kia|hyundai|suzuki|peugeot|renault|mitsubishi|volkswagen|subaru|jeep|dodge|ram \d{4}|moto|motocicleta)\b|\b\d\.\d\s?(?:aut|mec|at|mt|tdi|cc)\b")
# Lo que el filtro descarta pero también nombra una guitarra: «P por amp Telecaster Aristides», «Vendo pedales y guitarra LTD», «mástil RG1620 cuerpo GRG121».
_SWAP = re.compile(r"\b(?:p|v ?/? ?o? ?/? ?p|permut\w*|cambi[oa]\w*)\b")
_ALONG = re.compile(r"(?:\+|,|&|\by|\bcon)\s+(?:\w+\s+)?guitarra\b(?! (?:electro ?acustica|acustica|clasica|hero|rock band))|\bmastil\b.*\bcuerpo\b|\bcuerpo\b.*\bmastil\b")
_LEFT_OUT = {BASS: _BASS, ACOUSTIC: _ACOUSTIC, GEAR: _GEAR}
# Un título hecho solo de esto no dice qué se vende: «Vendo o permuto», «Rebajada», «Impecable, poco uso».
_SAYS_NOTHING = set("""vendo vende venden vendemos venta ventas permuto permuta permutas permutaria cambio cambia vop vp se me la lo las los el un una uno unos unas o y e de del en por para con sin al a mi su
    remato remata remate rebajo rebajado rebajada rebajados rebajadas rebaja oferta ofertas ofrezco ofrezcan ofrescan oportunidad ganga precio precios conversable negociable urgente urge liquido liquidacion
    impecable impecables joya joyita nuevo nueva nuevos nuevas usado usada usados usadas poco uso excelente buen buena bueno estado muy bien cuidado cuidada cuidados cuidadas hermosa hermoso linda lindo bella
    algo cosa cosas interesante interesantes leer lea descripcion solo esta este estas estos semana hoy motivo viaje fuera pais dos tres juntas juntos no busco nada especial todo todos todas titulo original
    originales barato barata santiago chile mil lucas clp pesos entrega inmediata disponible aun ultima ultimo unica unico""".split())
_MADE_UP = re.compile(r"(\d)\1+|123\d*|9+0*")  # «$1.234», «$11.111»: precios puestos por poner
CHEAP, DEAR = 40_000, 8_000_000
# Lo que sigue a "+", "con", "incluye"… es un extra, no lo que se vende.
_EXTRA = re.compile(r"(?:\+|\bcon|\bmas|\bincluye|\by|/|\bjunto a)\s*(?:\w+\s+){0,2}$")
# «ESP Stream» no dice qué es, pero su descripción sí: «vendo este increíble bajo». No confundir con «vendo bajo su precio».
_SELLS_BASS = re.compile(r"\b(?:vend[oe]|permuto|remato|ofrezco|venta de)\s+(?:(?:este|mi|un|el|gran|increible|hermoso|precioso|excelente|tremendo|lindo|bello|bonito|exclusivo)\s+)*"
                         r"(?:bajo\b(?! (?:precio|su|el|la|lo|costo|licencia|pedido|encargo|consulta))|bajo electrico\b)")
_WANTED = re.compile(r"(?:busco|se busca|compro|buscando)\b")


# Floyds y pastillas sueltos. Lo que se nombra antes manda: «Jackson RR EMG» es una guitarra, «Cápsulas EMG de Jackson» son pastillas.
_PARTS = re.compile(r"\b(?:floyd|lo[ -]?pro edge|edge (?:pro|zero|iii)|kahler|capsulas?|pastillas?|pickups?|humbuckers?|dimarzio|di marzio|seymour|duncan|emg|fishman|bare ?knuckle)\b")
_NOT_PARTS = re.compile(r"\b(?:bajo|bass|spb|contrabajo|p ?bass|jazz bass|acusticas?|electroacusticas?|microfonos?|tornillos?|pernos?|calibrador\w*|entonador\w*|herramientas?|soporte|cables?|pedal(?:es)?|"
                        r"cuerpos?|mastil|clavijeros?|clavijas?|amplificador\w*|preamp|partes|repuestos|accesorios|afinador)\b")


def _hardware(t: str) -> bool:
    part = _PARTS.search(t)
    if not part or _NOT_PARTS.search(t):
        return False
    before = t[:part.start()]
    return not _NOUN.search(before) and (not _BRAND.search(before) or bool(re.match(r"(?:vendo )?(?:puente|tremolo|sistema)\b", t)))


def normalize(text: str | None) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in t if not unicodedata.combining(c)))


def _near(a: str, b: str, limit: int) -> bool:
    """¿Se escriben casi igual? Letras cambiadas, de más o de menos."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1] <= limit


def _misspelled(text: str) -> bool:
    return any(w.startswith(m) or w[0] == m[0] and abs(len(w) - len(m)) <= 2 and _near(w, m, 2 if len(m) >= 8 else 1)
               for w in re.findall(r"[a-z]{5,}", text) for m in _MAKERS)


def doubtful(title: str | None, price: int | None, kind: str) -> str | None:
    """¿Puede ser una guitarra lo que el filtro no dejó pasar? "abrir" si el título no alcanza para saberlo y hay que leer el aviso,
    "preguntar" si dice algo que las reglas no conocen, None si no hay duda. Un precio real de menos de $40.000 o de auto dice por sí solo que no es."""
    t = normalize(title)
    if kind in (GUITAR, HARDWARE) or price and price >= 1000 and not _MADE_UP.fullmatch(str(price)) and not CHEAP <= price <= DEAR:
        return None
    if kind == OTHER:
        if _VEHICLE.search(t) or _WANTED.match(t) or _INSTRUMENT.search(t):
            return None
        return "preguntar" if set(re.findall(r"[a-z]{2,}", t)) - _SAYS_NOTHING else "abrir"
    if not (_NOUN.search(t) or _BRAND.search(t)):
        return None
    offered, swap, _ = t.partition(" por ")
    if swap and _LEFT_OUT[kind].search(offered):
        return None  # «Órgano, permuto por guitarra»: la guitarra es lo que pide
    return "abrir" if swap and _SWAP.search(t) or kind == GEAR and _ALONG.search(t) else None


def says_guitar(title: str | None) -> bool:
    return bool(_NOUN.search(normalize(title)))


def classify(title: str | None, description: str | None = None) -> str:
    t = normalize(title)
    # «Permuto Schecter por pedal»: lo que sigue a "por" es lo que pide, no lo que ofrece.
    if re.search(r"\b(?:permuto|permuta|cambio)\b", t) and (offer := re.split(r"\bpor\b", t)[0]) and (_NOUN.search(offer) or _BRAND.search(offer)):
        t = offer
    noun = _NOUN.search(t)
    if _VEHICLE.search(t) and not noun:
        return OTHER
    if _WANTED.match(t):  # aviso de alguien que busca, no que vende
        return OTHER
    if _hardware(t):
        return HARDWARE
    if (other := _INSTRUMENT.search(t)) and (not noun or other.start() < noun.start()) and not _EXTRA.search(t[:other.start()]):
        return OTHER  # las marcas de guitarra también hacen mandolinas y ukeleles
    gear = _GEAR.search(t)

    # Lo que se nombra primero es lo que se vende: "Amplificador … guitarra" vs "Guitarra … + amplificador".
    bass = _BASS.search(t)
    if gear and (_FEATURE.match(gear[0]) and _BRAND.search(t[:gear.start()]) or re.match("mastil|cuerpo", gear[0]) and _MODEL.search(t[:gear.start()])):
        gear = None
    gear_first = gear and not (bass and bass.start() < gear.start())
    if gear_first and (not noun or gear.start() < noun.start()) and not _EXTRA.search(t[:gear.start()]):
        return GEAR
    if bass and (not noun or bass.start() < noun.start()) and not _EXTRA.search(t[:bass.start()]):
        return BASS
    if _ACOUSTIC.search(t):
        return ACOUSTIC
    if not noun and _SELLS_BASS.search(normalize(description)):
        return BASS
    if noun or _BRAND.search(t) or _misspelled(t):
        return GUITAR
    # Título sin pistas ("Vendo permuto joya"): basta con que la descripción lo diga.
    if re.search(r"\bguitarra electrica\b", normalize(description)):
        return GUITAR
    return OTHER
