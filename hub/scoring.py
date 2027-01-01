"""El puntaje se calcula aquí, con la misma fórmula para todas las guitarras.

Claude no pone la nota: evalúa por separado cada parte (calce, nivel, estado, valor del modelo, riesgo) y el resto es
aritmética. Así dos avisos se diferencian solo por lo que de verdad cambia, y un cambio de precio no gasta cuota.
"""
from __future__ import annotations

import re
import unicodedata
from statistics import median

FAKE_PRICE = 10_000  # bajo esto, el precio de una guitarra es de relleno o está abreviado en miles
TOO_CHEAP = .5
GUESS_ERROR = .15
PRICE_MAX = 5.0  # «Mejores para mí» es calidad y gusto: un precio normal solo desempata (las gangas tienen su pestaña)…
OVERPRICED, OVERPRICED_MAX = 40, 20  # …pero uno inflado sí resta: 4 puntos por cada 10% sobre el precio justo, hasta 20,
NOT_GREAT = 15  # y otros 15 si no es buenísima: con precio alto solo esas se quedan arriba
HAGGLE_PRICE, HAGGLE = 600_000, 60_000  # en una barata, pedir un poco de más se conversa: hasta ese precio y ese sobreprecio es «Conversable» y no resta
AVOIDED = 20  # vendedor que prefieres evitar
SPECTACULAR = 9  # nivel de una guitarra buenísima
PRICED = ("ganga", "muy_buena", "buena", "precio_justo", "conversable", "cara")
MAX_BY_VERDICT = {"sin_datos": (45, "Falta saber qué guitarra es"), "sospechosa": (24, "Aviso sospechoso"), "no_es_guitarra": (10, "No es una guitarra eléctrica")}
# La comparación entre finalistas suma o resta poco y a la vista: así el número de la tarjeta es siempre el orden de la lista.
DECIDED = {"ver": ("Recomendada al compararla con las demás", 4), "pasar": ("Otra finalista la supera", -6)}


def clean_parts(r: dict) -> dict | None:
    """Valida lo que respondió Claude. None si falta una parte indispensable."""
    def num(key: str, lo: float, hi: float, default: float | None = None) -> float | None:
        v = r.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return default
        return max(lo, min(hi, float(v)))

    parts = {"cal": num("cal", 0, 10), "niv": num("niv", 0, 10), "est": num("est", 0, 10, 8.0), "base": num("base", 0, 1e9),
             "riesgo": num("k", 0, 10, 0.0), "nota": num("g", -60, 15, 0.0), "tope": num("t", 0, 100),
             "sin_permuta": r.get("sp") is True}
    if parts["cal"] is None or parts["niv"] is None:
        return None
    parts["base"] = int(parts["base"]) if parts["base"] else None
    return parts


def condition_factor(est: float) -> float:
    """Ajuste multiplicativo según el estado del ejemplar respecto a estado 8 (buen estado)."""
    return 1 + (est - 8) * (.03 if est > 8 else .05)


def fair_price(base: int | None, est: float) -> int | None:
    """Valor del modelo original y bien cuidado (estado 8), ajustado por el estado de este ejemplar."""
    if not base:
        return None
    return int(round(base * condition_factor(est), -4)) or None


def price_verdict(verdict: str, price: int | None, fair: int | None, sure: bool = True) -> str:
    """La etiqueta de precio también sale de la cuenta: así nunca contradice al precio justo.

    Sin ventas que lo respalden, el valor lo estimó la IA y suele errar en 15% o más: solo se llama bueno o caro lo que se aleja más que eso.
    """
    if verdict == "conversable":  # lo decide `apply` cada vez, con el precio de hoy
        verdict = "precio_justo"
    if verdict not in PRICED or not fair or not price:
        return verdict
    if price < FAKE_PRICE:
        return "buena" if verdict in ("ganga", "muy_buena") else verdict
    off = round(1 - price / fair, 3)
    if not sure:
        return "buena" if off >= GUESS_ERROR else "precio_justo" if off >= -GUESS_ERROR else "cara"
    return "ganga" if off >= .25 else "muy_buena" if off >= .095 else "buena" if off >= 0 else "precio_justo" if off >= -.08 else "cara"


def is_pack(title: str | None) -> bool:
    return bool(_PACK_RE.search(str(title or "")))


def avoided(listing: dict, settings: dict) -> bool:
    """¿Lo vende alguien con quien prefieres no tratar?"""
    seller, title = _norm_ascii(listing.get("seller")).strip(), str(listing.get("title") or "").strip()
    for line in str(settings.get("avoid_sellers") or "").splitlines():
        name, _, start = (x.strip() for x in line.partition("|"))
        if name and seller == _norm_ascii(name) or start and not seller and title.startswith(start):
            return True
    return False


def _worth_it(p: dict, settings: dict) -> bool:
    """Muy espectacular, o cumple de lleno tu primer rol o el de modelos deseados."""
    roles = [str(r.get("nombre") or "") for r in settings.get("my_roles") or []]
    wanted = roles[:1] + [r for r in roles[1:] if "desead" in r.lower()]
    return p["niv"] >= SPECTACULAR or p.get("sirve") in [f"Para tu rol «{r}»." for r in wanted]


def apply(
    ai: dict,
    price: int | None,
    settings: dict,
    *,
    fair_override: int | None = None,
    fair_chile_clp: int | None = None,
    fair_abroad_usd: int | None = None,
) -> dict:
    """Devuelve el análisis con puntaje, precio justo, etiqueta y desglose recalculados."""
    from . import deal
    p = {**ai["parts"], **(ai.get("level") or {})}
    # «Sin datos» es no saber qué modelo es: ahí no hay con qué comparar el precio. Si el modelo se pudo tasar, se sabe.
    # Si la IA dudó de que fuera una eléctrica, tampoco: queda así hasta que lo confirmen la descripción o las fotos.
    known = bool(ai.get("verified") or (ai.get("model") or "model" not in ai) and not ai.get("dijo_no_guitarra"))
    given = "sin_datos" if ai["verdict"] in PRICED and not known else "precio_justo" if ai["verdict"] == "sin_datos" and p["base"] and known else ai["verdict"]
    base_fair = fair_price(p["base"], p["est"]) if given != "sin_datos" else None
    fair = fair_override if fair_override else base_fair
    real = price if price and price >= FAKE_PRICE else None
    # A menos de la mitad de su valor casi nunca es una ganga: suele ser otra versión (Sterling por Music Man) o una estafa.
    too_cheap = bool(real and fair and real < fair * TOO_CHEAP)
    half = PRICE_MAX / 2
    price_pts = half if too_cheap else max(0.0, min(PRICE_MAX, half + 2 * PRICE_MAX * (1 - real / fair))) if real and fair else half
    # price_basis llega cuando ya se cruzó con el mercado. Si no hay respaldo, el descuento vale la mitad.
    unsure = "price_basis" in ai and (ai["price_basis"] or {}).get("certeza") not in ("alta", "media")
    if unsure:
        price_pts = half + (price_pts - half) / 2
    rows = [["Calce contigo", p["cal"] * 4, 40], ["Nivel", 45 * (p["niv"] / 10) ** 1.5, 45], ["Precio", price_pts, PRICE_MAX], ["Estado", p["est"], 10]]
    extra = []
    if too_cheap:
        extra.append(["Precio demasiado bajo: confirma que sea ese modelo", -10])
    if p["riesgo"]:
        extra.append(["Riesgo", -3 * p["riesgo"]])
    if p["nota"]:
        extra.append(["Tu nota", p["nota"]])
    extra += deal.rows(ai.get("trato"), price, settings)
    verdict = "buena" if too_cheap and given in PRICED else price_verdict(given, price, fair, not unsure)
    if verdict == "cara" and not fair_override and real and fair and real <= HAGGLE_PRICE and real - fair <= HAGGLE:  # las importadas de tienda no se regatean
        verdict = "conversable"
    if verdict == "cara" and real and fair and real > fair:
        extra.append([f"Pide {round(100 * (real / fair - 1))}% más de lo que vale", -min(OVERPRICED_MAX, OVERPRICED * (real / fair - 1))])
        if p["niv"] < SPECTACULAR:
            extra.append(["Precio alto sin ser una guitarra buenísima", -NOT_GREAT])
    if ai.get("evitado") and not _worth_it(p, settings):
        extra.append(["Vendedor que prefieres evitar", -AVOIDED])
    total = sum(r[1] for r in rows) + sum(e[1] for e in extra)
    caps = [c for c in ((p["tope"], p.get("porque") or "Según tu perfil"), MAX_BY_VERDICT.get(verdict)) if c and c[0] is not None]
    cap, why = min(caps, default=(None, None))
    if cap is not None and cap >= total:
        cap = why = None
    raw = int(round(max(0.0, min(100.0, total if cap is None else cap))))  # por sí sola, antes de compararla: con esta se eligen las finalistas
    label, pts = DECIDED.get(ai.get("decision"), ("", 0))
    if pts and (cap is None or pts < 0):
        extra.append([label, pts])
    else:
        pts = 0
    score = max(0, min(100, raw + pts))
    out = {k: v for k, v in ai.items() if k not in ("fair_chile_clp", "fair_abroad_usd", "fair_basis")}
    out.update({
        "score": score,
        "raw": raw,
        "fair_price_clp": fair,
        "verdict": verdict,
        "breakdown": {"rows": [[n, round(v, 1), m] for n, v, m in rows], "extra": [[n, round(v, 1)] for n, v in extra], "cap": cap, **({"cap_why": why} if why else {})},
    })
    if fair_override:
        out["fair_basis"] = "landed"
        if fair_chile_clp or base_fair:
            out["fair_chile_clp"] = fair_chile_clp or base_fair
        if fair_abroad_usd:
            out["fair_abroad_usd"] = int(round(fair_abroad_usd))
    return out


# Marcas que se escriben de varias formas o tienen más de una palabra: (cómo aparece al comienzo, nombre en la clave).
_KEY_BRANDS = tuple((tuple(a.split()), b) for a, b in (
    ("sterling by music man", "sterling"), ("sterling by ernie ball", "sterling"), ("ernie ball music man", "musicman"), ("music man", "musicman"),
    ("ernie ball", "musicman"), ("ebmm", "musicman"), ("esp ltd", "ltd"), ("fgn fujigen", "fgn"), ("fujigen", "fgn"), ("paul reed smith", "prs"),
    ("b c rich", "bcrich"), ("bc rich", "bcrich"), ("g l", "gl"), ("carvin kiesel", "carvin"), ("kiesel carvin", "carvin"), ("kiesel", "carvin"),
    ("tokay", "tokai"), ("harley benton", "harleybenton"), ("greg bennett", "gregbennett"), ("tom anderson", "tomanderson"), ("solar guitars", "solar"),
    ("d angelico", "dangelico"), ("scorpions", "scorpion"), ("schaftesbury", "shaftesbury")))
# LTD y ESP comparten nombres, pero estos códigos solo existen en LTD: «ESP EC-1000» es una LTD EC-1000.
_LTD_CODE = re.compile(r"(?:ec|ex|mh|mt|mk|m|h|f|b|v|kh|jh|sc|te|st|sn|tl|xj|ax|dx|ph|vp|viper|arrow|phoenix|snakebyte|bk)\d{2,4}[a-z0-9]*")
# Palabras que cambian la guitarra aunque el código sea el mismo: una reedición, o la línea económica de la misma forma.
_KEY_VARIANTS = ("genesis", "se", "s2", "squier")
_KEY_NOISE = {"serie", "series", "guitar", "guitars", "guitarra", "electrica", "electric", "model", "modelo", "cuerdas", "strings", "string",
              "de", "con", "y", "la", "el", "the", "by", "and"}


def _key_words(text: str) -> list[str]:
    flat = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    flat = re.sub(r"['’´`]", "", flat)  # «SG '61» y «SG 61», «60's» y «60s»
    flat = re.sub(r"\b([a-z]{1,3})[\s-]?(\d)\.(\d)(?!\d)", r"\1\2\3", flat)  # «Solar A 2.6» y «A2.6»
    flat = re.sub(r"(?<=[a-z])[\s-]+(?=\d{2,}(?!\d*(?:s|th|st|nd|rd)\b))(?!(?:19|20)\d\d\b)", "", flat)  # «EC-1000» y «EC1000»
    return re.findall(r"[a-z0-9]+", flat)


def _key_brand(words: list[str]) -> tuple[str, list[str]]:
    for start, name in _KEY_BRANDS:
        if tuple(words[:len(start)]) == start:
            return name, words[len(start):]
    return (words[0], words[1:]) if words else ("", [])


def _is_code(word: str) -> bool:
    """«rg550», «rgib6», «594» o «080s» nombran un modelo; un año, una década o un aniversario, no."""
    if re.fullmatch(r"[a-z]{3,}\d[a-z]{0,3}", word):
        return True
    return bool(re.search(r"\d{2,}", word) and (re.search(r"[a-z]", word) or len(word) > 2)
                and not re.fullmatch(r"(?:19|20)\d\d|(?:19|20)?\d0s|\d+(?:th|st|nd|rd)", word))


def build_key(brand: str | None, model: str | None) -> str | None:
    """Marca y modelo escritos de cualquier forma → una sola clave."""
    model = re.sub(r"\([^)]*(?:confirm|posible|desconoc|pack|ampli|estuche|aprox|\+|\?)[^)]*\)", " ", str(model or ""), flags=re.I)
    name, rest = _key_brand(_key_words(str(brand or "")))
    words = rest + _key_words(str(model or ""))
    own = {w for start, b in _KEY_BRANDS if b == name for w in start} | {name}
    if name in ("esp", "ltd"):  # «LTD» puede venir en el modelo y «ESP» en la marca
        name = "ltd" if "ltd" in words or any(_LTD_CODE.fullmatch(w) for w in words) else name
        own |= {"esp", "ltd"}
    words = [w for w in words if w not in own and w not in _KEY_NOISE and not re.fullmatch(r"(?:199|20\d)\d", w)]
    if not name or not words:
        return None
    # El código más completo manda («McCarty 594 10-Top» es la 594); uno de una sola cifra o un número suelto, solo si no hay otro.
    codes = sorted((w for w in words if _is_code(w)), key=lambda w: (not re.search(r"[a-z]", w), not re.search(r"\d{2}", w), -len(w), w))
    variants = [w for w in (*_KEY_VARIANTS, *(("7",) if name == "prs" else ())) if w in words]  # en PRS el código no dice si es de 7 cuerdas
    return " ".join([name, *(codes[:1] + variants if codes else sorted(set(words)))])


def raw(listing: dict) -> float:
    """Nota de la guitarra por sí sola, sin lo que suma o resta la comparación entre finalistas."""
    own = (listing.get("ai") or {}).get("raw")
    return float(own if own is not None else listing.get("ai_score") or 0)


def model_key(ai: dict | None) -> str | None:
    """Clave para juntar avisos del mismo modelo aunque estén escritos distinto: «Prestige RG1527» y «RG1527 Prestige»."""
    if ai and ai.get("key") and ai.get("verdict") in (*PRICED, "sin_datos"):
        return ai["key"]  # ya verificada: conserva la ficha con que se contrastó aunque se haya corregido el nombre
    if not ai or not ai.get("brand") or not ai.get("model") or ai.get("verdict") not in PRICED:
        return None
    key = build_key(ai["brand"], ai["model"])
    return f"{key} @{ai['version']}" if key and ai.get("version") else key  # otra versión del mismo código: su ficha y sus precios van aparte


_TITLE_NOISE = re.compile(
    r"\b(?:vendo|permuto|remato|v/?o/?p|v/p|venta/?permuta|solo venta|used|pre-?owned|"
    r"guitarra(?:s)?\s+el[eé]ctrica(?:s)?|electric\s+guitars?|guitars?|"
    r"made\s+in\s+(?:japan|usa|u\.s\.a\.?|korea|indonesia|china|mexico|poland|germany)|"
    r"20\d\d\s*[-–]\s*(?:present|20\d\d))\b",
    re.I,
)
_CASE_FIXES = (
    (re.compile(r"\bj\.?\s*-?\s*custom\b", re.I), "J.Custom"),
    (re.compile(r"\be[\s-]?ii\b", re.I), "E-II"),
    (re.compile(r"\bltd\b", re.I), "LTD"),
    (re.compile(r"\besp\b", re.I), "ESP"),
    (re.compile(r"\busa\b", re.I), "USA"),
    (re.compile(r"\bprs\b", re.I), "PRS"),
    (re.compile(r"\bemg\b", re.I), "EMG"),
    (re.compile(r"\bmij\b", re.I), "MIJ"),
    (re.compile(r"\bse\b", re.I), "SE"),
    (re.compile(r"\bsg\b", re.I), "SG"),
    (re.compile(r"\bnt\b", re.I), "NT"),
    (re.compile(r"\bfr\b", re.I), "FR"),
    (re.compile(r"\bht\b", re.I), "HT"),
    (re.compile(r"\bgio\b", re.I), "GIO"),
    (re.compile(r"\bprestige\b", re.I), "Prestige"),
    (re.compile(r"\bpremium\b", re.I), "Premium"),
    (re.compile(r"\bgenesis\b", re.I), "Genesis"),
    (re.compile(r"\bduvelle\b", re.I), "Duvell"),
)
_PICKUP_UPGRADE_RE = re.compile(
    r"(?:upgrade(?:s)?\s+(?:de\s+)?(?:pastillas?|c[aá]psulas?|pickups?)|"
    r"(?:pastillas?|c[aá]psulas?|pickups?)\s+(?:cambiadas?|mejoradas?|upgradeadas?|no\s+originales)|"
    r"(?:c[aá]psulas?|pastillas?|pickups?|\+|\bcon)\s+(?:emg|seymour\s*duncan|dimarzio|bare\s*knuckle|fishman|lundgren)\b)",
    re.I,
)
_GENERIC_UPGRADE_RE = re.compile(
    r"\b(?:upgrades?|upgradeada|mejorada|con\s+mejoras|clavijas?\s+(?:gotoh|grover|sperzel|locking))\b",
    re.I,
)
_LEFTY_RE = re.compile(r"\b(?:zurda|zurdo|left[- ]?handed|lefty|lh)\b", re.I)
_PACK_RE = re.compile(r"(?:\+\s*(?:ampli(?:ficador)?|amp|pedales?|pedalera|interfaz)|pack\s+guitarra)", re.I)
_CASE_RE = re.compile(r"\b(?:con\s+estuche|c/\s*case|w/\s*(?:ohsc|case|hard\s*case)|estuche\s+r[ií]gido|hard\s*case)\b", re.I)
_REPAIR_RE = re.compile(r"\b(?:para\s+reparar|repintada|con\s+reparaci[oó]n|detalle\s+est[eé]tico)\b", re.I)


_NO_NAME = re.compile(r"\W*(?:null|none|n/?a|(?:por|sin) confirmar|desconocid[ao]|sin (?:modelo|marca|datos)|no (?:especificad|indicad|confirmad|identificad)[ao])?\W*", re.I)


def named(value) -> str | None:
    """Marca, modelo o país que anotó la IA. «null», «por confirmar» o «desconocido» no son un nombre."""
    return None if value is None or _NO_NAME.fullmatch(str(value)) else str(value).strip()


def _norm_ascii(s: str | None) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(s or "").lower()) if not unicodedata.combining(c))


def _clean_model_text(s: str) -> str:
    has_jcustom = bool(re.search(r"\bj\.?\s*-?\s*custom\b", s, re.I))
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", s)
    s = _TITLE_NOISE.sub(" ", s)
    # Quita códigos de acabado al final tras guión (ej. RG5170B-BK -> RG5170B, RG8870-AGT -> RG8870)
    s = re.sub(r"\b([A-Za-z]{1,4}\d{2,5}[A-Za-z]{0,3})-(?:[A-Z]{2,4})\b", r"\1", s)
    # Quita códigos de color sueltos de 2-3 letras tras un modelo Ibanez RG de 4 dígitos (ej. RG8670 DR -> RG8670)
    s = re.sub(r"\b(RG[A-Z]{0,2}\d{4})\s+(?:DR|BK|SDE|AGT|BQZ|BSR|BX|WH|TB|RB)\b", r"\1", s)
    # Compacta códigos separados tipo "RG 3550 ZDX" -> "RG3550ZDX"
    s = re.sub(r"\b(RG[A-Z]{0,2}|AZ|EC|MH|JS|SL|RR|KV|DK|KH|EX|TE|AR|SA|GRG|RGD|RGA)\s+(\d{2,5})\b", r"\1\2", s, flags=re.I)
    s = re.sub(r"\s*[-–—/|·]+\s*$", "", s)
    s = re.sub(r"^\s*[-–—/|·]+\s*", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ,.;:-–—")
    for rx, rep in _CASE_FIXES:
        s = rx.sub(rep, s)
    if has_jcustom and not re.search(r"\bJ\.Custom\b", s):
        s = re.sub(r"^(Ibanez)\s+", r"\1 J.Custom ", s, count=1, flags=re.I) if re.match(r"^Ibanez\b", s, re.I) else f"J.Custom {s}".strip()
    return s


def standardize_name(listing: dict, ficha: dict | None = None) -> tuple[str | None, str | None]:
    """Nombre estandarizado del modelo y título limpio para tarjetas (ej. «Ibanez Prestige RG570 — Con upgrades»). 0 cuota IA."""
    ai = listing.get("ai") or {}
    if not ai or ai.get("verdict") == "no_es_guitarra":
        return None, None
    brand = str(ai.get("brand") or "").strip()
    model = str(ai.get("model") or "").strip()
    if ai.get("verdict") == "sin_datos" and not (brand and model):
        return None, None
    if not brand and not model:
        return None, None

    b_low = _norm_ascii(brand)
    if b_low in ("ltd", "esp ltd", "esp/ltd", "esp - ltd"):
        brand = "ESP LTD"
    elif b_low in ("esp", "esp e-ii", "e-ii"):
        brand = "ESP"
    elif b_low == "prs":
        brand = "PRS"
    elif b_low in ("fgn", "fgn fujigen", "fujigen"):
        brand = "FGN"
    elif b_low == "evh":
        brand = "EVH"
    elif b_low in ("g&l", "g & l"):
        brand = "G&L"
    elif b_low in ("bc rich", "b.c. rich"):
        brand = "B.C. Rich"
    elif brand.isupper() and len(brand) > 3:
        brand = brand.title()

    raw_name = ""
    f_name = str((ficha or {}).get("nombre") or "").strip() if (ficha or {}).get("ok") else ""
    if f_name:
        raw_name = _clean_model_text(f_name)
    if not raw_name:
        m_clean = _clean_model_text(model)
        if brand and m_clean:
            b_norm, m_norm = _norm_ascii(brand), _norm_ascii(m_clean)
            if m_norm.startswith(b_norm + " ") or m_norm == b_norm:
                raw_name = m_clean
            elif b_norm in ("esp ltd", "esp") and m_norm.startswith("ltd "):
                raw_name = "ESP " + m_clean
            else:
                b_words, m_words = brand.split(), m_clean.split()
                if len(b_words) > 1 and m_words and _norm_ascii(b_words[-1]) == _norm_ascii(m_words[0]):
                    raw_name = f"{brand} {' '.join(m_words[1:])}".strip()
                else:
                    raw_name = f"{brand} {m_clean}".strip()
        else:
            raw_name = brand or m_clean

    raw_name = re.sub(r"^LTD\b", "ESP LTD", raw_name, flags=re.I)
    raw_name = re.sub(r"\s+", " ", raw_name).strip()
    if not raw_name:
        return None, None
    if len(raw_name) > 58:
        raw_name = raw_name[:58].rsplit(" ", 1)[0]

    title = str(listing.get("title") or "")
    desc_head = str(listing.get("description") or "")[:300]
    tags: list[str] = []
    if _PICKUP_UPGRADE_RE.search(title) or _PICKUP_UPGRADE_RE.search(desc_head):
        tags.append("Upgrade de pastillas")
    elif _GENERIC_UPGRADE_RE.search(title):
        tags.append("Con upgrades")
    if _LEFTY_RE.search(title) and not _LEFTY_RE.search(raw_name):
        tags.append("Zurda")
    if _PACK_RE.search(title):
        tags.append("Pack")
    if _REPAIR_RE.search(title):
        tags.append("Con detalle")
    if not tags and _CASE_RE.search(title):
        tags.append("Con estuche")

    display = f"{raw_name} — {' · '.join(tags[:2])}" if tags else raw_name
    return raw_name, display


def std_key(std_name: str | None) -> str | None:
    """Clave normalizada del nombre estandarizado para encontrar copias del mismo modelo al instante."""
    if not std_name:
        return None
    words = re.findall(r"[a-z0-9]+", _norm_ascii(std_name))
    return " ".join(words) if words else None


_BRAND_JUNK_RE = re.compile(
    r"^(?:[?¿.\-]+|generica|generic|desconocida|sin marca|unknown|none|n/a|multiple|varias|otra|other)$|"
    r"\b(?:replica|clon|copia|chibson|fake|imitacion)\b",
    re.I,
)
_BRAND_ALIASES: dict[str, str] = {
    "ltd": "ESP LTD",
    "esp ltd": "ESP LTD",
    "esp/ltd": "ESP LTD",
    "esp - ltd": "ESP LTD",
    "esp": "ESP",
    "esp e-ii": "ESP",
    "e-ii": "ESP",
    "sterling": "Sterling by Music Man",
    "sterling by music man": "Sterling by Music Man",
    "sterling by ernie ball": "Sterling by Music Man",
    "music man": "Music Man",
    "ernie ball music man": "Music Man",
    "ernie ball": "Music Man",
    "ebmm": "Music Man",
    "fgn": "FGN / FujiGen",
    "fgn fujigen": "FGN / FujiGen",
    "fujigen": "FGN / FujiGen",
    "solar": "Solar",
    "solar guitars": "Solar",
    "carvin": "Carvin / Kiesel",
    "kiesel": "Carvin / Kiesel",
    "carvin kiesel": "Carvin / Kiesel",
    "carvin/kiesel": "Carvin / Kiesel",
    "jackson": "Jackson",
    "grover jackson": "Jackson",
    "jackson stars": "Jackson",
    "bc rich": "B.C. Rich",
    "b.c. rich": "B.C. Rich",
    "prs": "PRS",
    "paul reed smith": "PRS",
    "g&l": "G&L",
    "g & l": "G&L",
    "d'angelico": "D'Angelico",
    "dangelico": "D'Angelico",
    "strandberg": "Strandberg",
    ".strandberg*": "Strandberg",
    "evh": "EVH",
    "grassroots": "GrassRoots",
    "grassroots by esp": "GrassRoots",
    "scorpion": "Scorpion",
    "scorpions": "Scorpion",
    "tokai": "Tokai",
    "tokay": "Tokai",
    "shaftesbury": "Shaftesbury",
    "schaftesbury": "Shaftesbury",
    "musicman": "Music Man",
    "bcrich": "B.C. Rich",
    "gl": "G&L",
    "harleybenton": "Harley Benton",
    "gregbennett": "Greg Bennett",
    "tomanderson": "Tom Anderson",
    "harley benton": "Harley Benton",
    "epic": "Epic",
    "vos": "Vos",
    "sgr": "SGR",
    "sgr by schecter": "SGR",
    "ibanez": "Ibanez",
    "fender": "Fender",
    "gibson": "Gibson",
    "epiphone": "Epiphone",
    "squier": "Squier",
    "schecter": "Schecter",
    "charvel": "Charvel",
    "cort": "Cort",
    "washburn": "Washburn",
    "kramer": "Kramer",
    "gretsch": "Gretsch",
    "dean": "Dean",
    "yamaha": "Yamaha",
    "mayones": "Mayones",
    "suhr": "Suhr",
    "aristides": "Aristides",
    "caparison": "Caparison",
    "chapman": "Chapman",
    "godin": "Godin",
    "tagima": "Tagima",
    "soloking": "Soloking",
    "sire": "Sire",
    "greco": "Greco",
    "burny": "Burny",
    "edwards": "Edwards",
    "peavey": "Peavey",
    "hamer": "Hamer",
    "parker": "Parker",
    "guild": "Guild",
    "freeman": "Freeman",
    "samick": "Samick",
    "agile": "Agile",
    "eastwood": "Eastwood",
    "warmoth": "Warmoth",
    "framus": "Framus",
    "orville": "Orville",
    "abasi": "Abasi",
    "ormsby": "Ormsby",
    "legator": "Legator",
    "dingwall": "Dingwall",
    "reverend": "Reverend",
    "danelectro": "Danelectro",
    "rickenbacker": "Rickenbacker",
    "hofner": "Höfner",
    "aria": "Aria",
    "tokai": "Tokai",
}
_TITLE_BRAND_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsterling\s+by\s+music\s*man\b|\bsterling\b", re.I), "Sterling by Music Man"),
    (re.compile(r"\b(?:ernie\s+ball\s+)?music\s*man\b", re.I), "Music Man"),
    (re.compile(r"\bharley\s+benton\b", re.I), "Harley Benton"),
    (re.compile(r"\bb\.?\s*c\.?\s*rich\b", re.I), "B.C. Rich"),
    (re.compile(r"\b(?:esp\s*[/\-]?\s*)?ltd\b", re.I), "ESP LTD"),
    (re.compile(r"\b(?:fgn|fujigen)\b", re.I), "FGN / FujiGen"),
    (re.compile(r"\b(?:carvin|kiesel)\b", re.I), "Carvin / Kiesel"),
    (re.compile(r"\bpaul\s+reed\s+smith\b|\bprs\b", re.I), "PRS"),
    (re.compile(r"\bg\s*&\s*l\b", re.I), "G&L"),
    (re.compile(r"\bd['’]?angelico\b", re.I), "D'Angelico"),
    (re.compile(r"\bgrover\s+jackson\b|\bjackson\b", re.I), "Jackson"),
    (re.compile(r"\bsquier\b", re.I), "Squier"),
    (re.compile(r"\bepiphone\b", re.I), "Epiphone"),
    (re.compile(r"\bibanez\b", re.I), "Ibanez"),
    (re.compile(r"\bfender\b", re.I), "Fender"),
    (re.compile(r"\bgibson\b", re.I), "Gibson"),
    (re.compile(r"\besp\b|\be-?ii\b", re.I), "ESP"),
    (re.compile(r"\bschecter\b", re.I), "Schecter"),
    (re.compile(r"\bcharvel\b", re.I), "Charvel"),
    (re.compile(r"\bcort\b", re.I), "Cort"),
    (re.compile(r"\bwashburn\b", re.I), "Washburn"),
    (re.compile(r"\bsolar\b", re.I), "Solar"),
    (re.compile(r"\bkramer\b", re.I), "Kramer"),
    (re.compile(r"\bgretsch\b", re.I), "Gretsch"),
    (re.compile(r"\bstrandberg\b", re.I), "Strandberg"),
    (re.compile(r"\bdean\b", re.I), "Dean"),
    (re.compile(r"\byamaha\b", re.I), "Yamaha"),
    (re.compile(r"\bmayones\b", re.I), "Mayones"),
    (re.compile(r"\bsuhr\b", re.I), "Suhr"),
    (re.compile(r"\baristides\b", re.I), "Aristides"),
    (re.compile(r"\bcaparison\b", re.I), "Caparison"),
    (re.compile(r"\btokai\b", re.I), "Tokai"),
    (re.compile(r"\bgreco\b", re.I), "Greco"),
    (re.compile(r"\bburny\b", re.I), "Burny"),
    (re.compile(r"\bedwards\b", re.I), "Edwards"),
    (re.compile(r"\bchapman\b", re.I), "Chapman"),
    (re.compile(r"\bgodin\b", re.I), "Godin"),
    (re.compile(r"\btagima\b", re.I), "Tagima"),
    (re.compile(r"\bsoloking\b", re.I), "Soloking"),
    (re.compile(r"\bsire\b", re.I), "Sire"),
    (re.compile(r"\bpeavey\b", re.I), "Peavey"),
    (re.compile(r"\bfreeman\b", re.I), "Freeman"),
    (re.compile(r"\bsamick\b", re.I), "Samick"),
    (re.compile(r"\bhamer\b", re.I), "Hamer"),
    (re.compile(r"\bparker\b", re.I), "Parker"),
    (re.compile(r"\bguild\b", re.I), "Guild"),
    (re.compile(r"\bevh\b", re.I), "EVH"),
    (re.compile(r"\bormsby\b", re.I), "Ormsby"),
    (re.compile(r"\blegator\b", re.I), "Legator"),
    (re.compile(r"\bframus\b", re.I), "Framus"),
)
_TRADE_WANT_SPLIT_RE = re.compile(r"\b(?:permut\w*|cambi\w*|busco)\s+por\b", re.I)


def canonical_brand(raw: str | None, title: str = "") -> str:
    """Normaliza la marca de una guitarra (unifica alias y detecta desde el título si falta `ai.brand`)."""
    txt = re.sub(r"\s+", " ", str(raw or "")).strip()
    if txt:
        norm = _norm_ascii(txt)
        if _BRAND_JUNK_RE.search(norm):
            return ""
        if norm in _BRAND_ALIASES:
            return _BRAND_ALIASES[norm]
        # Si es sigla corta (ej. MJT, RCR, NK) respeta mayúsculas; si viene todo en mayúsculas largo (EPIC), capitaliza.
        if txt.isupper() and len(txt) > 3:
            return txt.title()
        return txt
    if title:
        head = _TRADE_WANT_SPLIT_RE.split(str(title), maxsplit=1)[0]
        head_norm = _norm_ascii(head)
        if _BRAND_JUNK_RE.search(head_norm):
            return ""
        best_pos: int | None = None
        best_brand = ""
        for rx, name in _TITLE_BRAND_RULES:
            m = rx.search(head)
            if m and (best_pos is None or m.start() < best_pos):
                best_pos = m.start()
                best_brand = name
        if best_brand:
            return best_brand
    return ""


_GENERIC_STD_NAMES = {
    "ibanez", "ibanez gio", "fender stratocaster", "fender telecaster", "fender",
    "gibson les paul", "gibson sg", "gibson", "epiphone les paul", "epiphone sg", "epiphone",
    "squier stratocaster", "squier telecaster", "squier", "jackson", "esp", "esp ltd",
    "prs", "schecter", "charvel", "cort", "yamaha", "washburn", "gretsch", "freeman",
}
_COLOR_GROUPS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("black", re.compile(r"\b(?:negr[ao]s?|black|ebony|obsidian|charcoal)\b", re.I)),
    ("white", re.compile(r"\b(?:blanc[ao]s?|white|ivory|snow|arctic|pearl)\b", re.I)),
    ("red", re.compile(r"\b(?:roj[ao]s?|red|crimson|cherry|burgundy|wine)\b", re.I)),
    ("blue", re.compile(r"\b(?:azul(?:es)?|blue|cobalt|navy|cyan|teal|turquoise)\b", re.I)),
    ("green", re.compile(r"\b(?:verdes?|green|emerald|lime|olive)\b", re.I)),
    ("yellow", re.compile(r"\b(?:amarill[ao]s?|yellow|gold|amber|honey)\b", re.I)),
    ("purple", re.compile(r"\b(?:morad[ao]s?|p[uú]rpura|purple|violet)\b", re.I)),
    ("sunburst", re.compile(r"\b(?:sunburst|tobacco\s*burst|burst)\b", re.I)),
    ("natural", re.compile(r"\b(?:natural|madera|wood)\b", re.I)),
)
_DUP_STOPWORDS = {
    "guitarra", "electrica", "guitar", "electric", "vendo", "permuto", "vop", "usada",
    "usado", "nueva", "nuevo", "como", "con", "sin", "para", "del", "las", "los", "una",
    "excelente", "estado", "estuche", "funda", "original", "chile", "santiago",
}


def _colors_of(text: str) -> set[str]:
    return {name for name, rx in _COLOR_GROUPS if rx.search(text or "")}


def _title_tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", _norm_ascii(title)) if w not in _DUP_STOPWORDS}


def attach_duplicates(rows: list[dict]) -> list[dict]:
    """Detecta avisos gemelos/duplicados (misma guitarra en FB + ML o republicada) con 0 cuota IA.

    Conservador por diseño: solo agrupa modelos específicos con precios muy cercanos y señal de coincidencia,
    sin borrar nada de la base de datos. Adjunta `twins` y `dup_group` únicamente donde hay gemelos.
    """
    if len(rows) < 2:
        return rows
    by_std: dict[str, list[dict]] = {}
    for r in rows:
        ai = r.get("ai") or {}
        if ai.get("verdict") in ("no_es_guitarra", "sin_datos"):
            continue
        sn = _norm_ascii(str(ai.get("std_name") or "")).strip()
        if not sn or sn in _GENERIC_STD_NAMES:
            continue
        words = sn.split()
        has_code = bool(re.search(r"\d", sn))
        if not (has_code or len(words) >= 3):
            continue
        if (r.get("price") or 0) < FAKE_PRICE:
            continue
        by_std.setdefault(sn, []).append(r)

    group_seq = 0
    for sn, grp in by_std.items():
        if len(grp) < 2:
            continue
        n = len(grp)
        adj: list[list[int]] = [[] for _ in range(n)]
        toks = [_title_tokens(g.get("title") or "") for g in grp]
        cols = [_colors_of(f"{g.get('title') or ''} {(g.get('description') or '')[:160]}") for g in grp]

        for i in range(n):
            a = grp[i]
            pa = int(a.get("price") or 0)
            sa = str(a.get("seller") or "").strip().lower()
            la = _norm_ascii(str(a.get("location") or "")).split(",")[0].strip()
            for j in range(i + 1, n):
                b = grp[j]
                pb = int(b.get("price") or 0)
                ratio = abs(pa - pb) / max(pa, pb)
                if ratio > 0.08:
                    continue
                # Si ambos declaran colores explícitos y no tienen ninguno en común, son ejemplares distintos.
                if cols[i] and cols[j] and not (cols[i] & cols[j]):
                    continue
                cross_src = a.get("source") != b.get("source")
                sb = str(b.get("seller") or "").strip().lower()
                lb = _norm_ascii(str(b.get("location") or "")).split(",")[0].strip()
                same_seller = bool(sa and sb and sa == sb)
                union = toks[i] | toks[j]
                jaccard = (len(toks[i] & toks[j]) / len(union)) if union else 0.0
                same_loc = bool(la and lb and la == lb)
                # Cross-platform (FB vs ML): precio casi igual (≤2%) o ≤8% con coincidencia real de título/ubicación.
                cross_ok = cross_src and (ratio <= 0.02 or jaccard >= 0.35 or same_loc)
                same_src_ok = (not cross_src) and (
                    same_seller
                    or (ratio <= 0.04 and jaccard >= 0.48)
                    or (ratio <= 0.02 and same_loc and (len(sn.split()) >= 3 or jaccard >= 0.35))
                )
                if cross_ok or same_src_ok:
                    adj[i].append(j)
                    adj[j].append(i)

        # Agrupación sin encadenamiento transitivo: cada miembro debe coincidir directamente con el ancla.
        used = [False] * n
        order = sorted(range(n), key=lambda k: (-len(adj[k]), int(grp[k].get("price") or 0)))
        for anchor in order:
            if used[anchor] or not adj[anchor]:
                continue
            comp = [anchor]
            used[anchor] = True
            for v in adj[anchor]:
                if used[v]:
                    continue
                # Confirma coherencia con todos los miembros ya aceptados (evita cadenas de 6 Strats distintas).
                if all(v in adj[u] for u in comp):
                    comp.append(v)
                    used[v] = True
            if len(comp) < 2:
                used[anchor] = False
                continue
            group_seq += 1
            gid = f"d{group_seq}"
            members = [grp[idx] for idx in comp]
            for m in members:
                others = [
                    {
                        "id": o["id"],
                        "source": o["source"],
                        "price": o.get("price"),
                        "title": o.get("title") or "",
                        "location": o.get("location") or "",
                    }
                    for o in members
                    if o["id"] != m["id"]
                ]
                others.sort(key=lambda x: (x.get("price") or 10**12))
                m["dup_group"] = gid
                m["twins"] = others
    return rows


def level(group: list[dict]) -> list[dict]:
    """Mismo modelo, misma vara: calce, nivel y valor del modelo se toman del centro del grupo.

    Solo se iguala lo que está cerca; una diferencia grande suele ser otra versión (año, serie) y se respeta.
    """
    mid = {k: median(v) if (v := [p[k] for p in group if p[k] is not None]) else None for k in ("cal", "niv", "base")}
    out = []
    for p in group:
        new = {}
        for k, near in (("cal", lambda a, b: abs(a - b) <= 2.5), ("niv", lambda a, b: abs(a - b) <= 2), ("base", lambda a, b: abs(a / b - 1) <= .3)):
            if p[k] is not None and mid[k] and near(p[k], mid[k]):
                new[k] = int(mid[k]) if k == "base" else mid[k]
        out.append(new)
    # Un tope del perfil («no cumple ningún rol») es del modelo, no del aviso: vale para todos o para ninguno.
    shared = [p["tope"] for p in group if p["tope"] is not None and not p.get("descartada")]
    if shared:
        yes, no = len(shared), len(group) - len(shared)
        cap = min(shared) if yes > no or (yes == no and (mid["cal"] or 0) <= 4) else None
        for p, new in zip(group, out):
            if not p.get("descartada"):
                new["tope"] = cap
    return out
