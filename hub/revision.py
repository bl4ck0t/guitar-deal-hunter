"""Que ninguna guitarra quede mal revisada, gastando poco. Va de lo más barato a lo más caro:

  reglas    (gratis)              qué cuenta de verdad un aviso, si el modelo anotado calza con lo que dice, si acepta permuta
  vara      (100 tokens/modelo)   calce y nivel de cada modelo, todos con la misma escala                          → vara.py
  vistazo   (una imagen/aviso)    todas sus fotos en un solo mosaico: qué guitarra es, cómo está y cuál es la portada
  a fondo   (internet y precio)   solo lo que después del vistazo sigue arriba                                     → cola.py

Cada capa le ahorra trabajo a la siguiente: por eso alcanzan para todos los avisos y no solo para los primeros.
"""
from __future__ import annotations

import math
import re

from . import scoring

_ORIGIN = {
    "japón": r"japon\w*|japan\w*|\bmij\b|\bcij\b|fujigen", "ee.uu.": r"\busa\b|\bu\.s\.a|\bamerican[ao]?\b|\bee\.? ?uu\b|estados unidos",
    "corea": r"\bcorea\w*|\bkorea\w*", "indonesia": r"\bindonesi\w*", "méxico": r"\bmexic\w*|\bmim\b", "china": r"\bchin[ao]s?\b", "polonia": r"\bpolonia\b|\bpoland\b"}
_LINE = {
    "j.custom": r"\bj[. -]?custom\b", "custom shop": r"\bcustom shop\b|\bmaster ?built\b", "prestige": r"\bprestige\b", "premium": r"\bpremium\b", "e-ii": r"\be-?ii\b",
    "original": r"\bstandard series\b|\boriginal series\b", "pro": r"\bpro (?:series|plus|mod)\b|\bpro-mod\b", "firma": r"\bsignature\b", "se": r"\bse\b(?= custom| \d|\s*$)",
    "económica": r"\bgio\b|\baffinity\b|\bbullet\b|\bsquier\b", "réplica": r"\breplica\b|\bcopia\b|\bchibson\b|\bimitacion\b"}
_BUILD = {
    "pasante": r"\bneck[- ]?th\w*|\bpasante\b", "floyd": r"\bfloyd\b", "evertune": r"\bevertune\b", "emg": r"\bemg\b", "fishman": r"\bfishman\b|\bfluence\b",
    "duncan": r"\bduncan\b", "dimarzio": r"\bdimarzio\b", "bare knuckle": r"\bbare ?knuckle\b", "multiescala": r"\bmulti-?(?:escala|scale)\b|\bfan(?:ned)? ?fret\b"}
_STATE = {
    "daño": r"\bfisura|\bgrieta|\bquebrad|\btrizad|\bpartid[ao]\b|\brajad|\brota?\b|\bsoldad", "arreglo": r"\breparad|\brepintad|\brefinish|\bluthier\b|\brefret|\bpara reparar\b|\brestaurad",
    "incompleta": r"\bsin (?:pastillas|capsulas|puente|electronica|cuerdas)\b|\bno funciona|\bfalta\b", "cambios": r"\bmodificad|\bcambiad[ao]s?\b|\bupgrade|\bno original"}
_GROUPS = {"origen": _ORIGIN, "línea": _LINE, "construcción": _BUILD, "estado": _STATE}
_FACTS = {(group, name): re.compile(rx) for group, options in _GROUPS.items() for name, rx in options.items()}
_STRINGS = re.compile(r"\b([6-9]) ?(?:cuerdas|strings?)\b|\b(siete|ocho) cuerdas\b")
# Pistas de una guitarra de otro nivel: valen releer un aviso que ya parecía poco interesante.
_STRONG = {("origen", "japón"), ("origen", "ee.uu."), ("línea", "j.custom"), ("línea", "custom shop"), ("línea", "prestige"), ("línea", "e-ii"), ("línea", "original"),
           ("construcción", "pasante"), ("construcción", "evertune"), ("construcción", "fishman"), ("construcción", "bare knuckle"), ("construcción", "multiescala")}
# Palabras que, seguidas de un número, no son un modelo de guitarra: «a 350», «año 2005», «boss gt-10», «emg 81».
_NOT_CODE = re.compile(r"(?:de|del|en|al?|por|con|y|o|la|el|los|las|una?|anos?|clp|usd?|us|kgs?|cms?|mms?|kms?|hz|watts?|w|fono|tel|cel|wsp|nro|num|desde|hasta|son|solo|vale|precio|"
                       r"valor|ofertas?|menos|mas|unos|casi|como|sobre|es|entre|calibre|cuerdas|trastes|escala|radio|x|n|marshall|boss|gt|line|mesa|peavey|vox|orange|laney|blackstar|"
                       r"katana|spider|emg|sh|tb|dp|gotoh|dimarzio|duncan|ampli|amp|pedal|mg|lt|kpa|ts|ds|me|hd|pod|zoom|serie|serial|modelo|made)\d+[a-z]*")


def _flat(text) -> str:
    return re.sub(r"\s+", " ", scoring._norm_ascii(text))


def codes(text: str) -> set[str]:
    """Códigos de modelo escritos en un texto: «RG 5170B» → rg5170b."""
    return {w for w in scoring._key_words(str(text or "")) if scoring._is_code(w) and re.search(r"[a-z]", w) and not _NOT_CODE.fullmatch(w)}


def facts(text: str) -> set[tuple[str, str]]:
    """Datos de la guitarra que se pueden leer sin IA."""
    flat = _flat(text)
    out = {key for key, rx in _FACTS.items() if rx.search(flat)}
    out |= {("cuerdas", {"siete": "7", "ocho": "8"}.get(m[2] or "", m[1])) for m in _STRINGS.finditer(flat)}
    out |= {("marca", name) for rx, name in scoring._TITLE_BRAND_RULES if rx.search(str(text or ""))}
    return out | {("modelo", c) for c in codes(text)}


def countries(text) -> set[str]:
    """Países de fabricación que nombra un texto: «hecha en Indonesia» → indonesia."""
    return {name for group, name in facts(str(text or "")) if group == "origen"}


def own_code(ai: dict) -> str | None:
    """El código del modelo que anotó la IA, si lo tiene: «Ibanez RG550 Genesis» → rg550."""
    return next((w for w in (scoring.build_key(ai.get("brand"), ai.get("model")) or "").split()[1:] if scoring._is_code(w)), None)


# Atributos que no describen la guitarra: el estado lo evalúa la IA y los demás son de la importación.
_ASIDE = {"Estado", "Vendido", "Moneda origen", "País vendedor", "País vendedor nombre", "Origen importación", "Tienda"}


def told(row: dict) -> str:
    """Todo lo que cuenta un aviso de lo que vende: título, descripción y atributos, sin lo que pide a cambio («busco una Fender American»)."""
    attrs = (v for k, v in (row.get("attributes") or {}).items() if isinstance(v, str) and k not in _ASIDE)
    return _WANTS.sub(" ", " ".join([str(row.get("title") or ""), str(row.get("description") or ""), *attrs]))


def news(old: dict, new: dict) -> set[tuple[str, str]]:
    """Lo que el aviso cuenta ahora, antes no se sabía y puede cambiar su evaluación."""
    ai = old.get("ai") or {}
    known = facts(told(old)) | facts(f"{ai.get('brand') or ''} {ai.get('model') or ''} {ai.get('origin') or ''}")
    # Con la marca ya clara, otra marca suele ser lo que piden a cambio; con el código claro, otro código es un amplificador y las pastillas ya se conocen.
    skip = {"marca"} if scoring.canonical_brand(ai.get("brand")) else set()
    if ai.get("verdict") != "sin_datos" and own_code(ai):
        skip |= {"modelo", "construcción"}
    return {f for f in facts(told(new)) - known if f[0] not in skip}


def worth(old: dict, new: dict, *, settled: bool) -> bool:
    """¿Releer este aviso con la IA puede cambiar su nota? `settled`: modelo conocido y lejos de interesar."""
    ai = old.get("ai") or {}
    if not ai:
        return True
    if ai.get("dijo_no_guitarra"):  # se esperaba la descripción para saber qué es
        return len(str(new.get("description") or "")) >= 20
    fresh = news(old, new)
    return bool(fresh & _STRONG) or ("cuerdas", "7") in fresh or ("cuerdas", "8") in fresh if settled else bool(fresh)


# Entre el «no» y la «permuta» caben estas palabras: «no estoy buscando permutas», «no me interesa ningún tipo de permuta».
# Otras cambian el sentido y por eso no están: «no me cierro a permutas», «no tengo apuro en permutar», «no recibo nada más como permuta».
_BETWEEN = (r"(?:(?:se|me|estoy|ando|acept\w+|hago|hacemos|realizo|busc(?:o|a|ando)|interesan?|interesad[oa]|respondo|recibo|puedo|quiero|deseo|ofrezco|"
            r"ningun[ao]?|tipo|clase|por|para|en|a|de|la|las|el|los|hacer|recibir|aceptar)\s+){0,6}")
_NO_TRADE = re.compile(rf"\b(?:no|ni|tampoco)\s+{_BETWEEN}(?:permut\w*|cambi[oa]s?\b)(?!\s+mano a mano)|\bsin\s+(?:permut|cambios? ni permut)|\b(?:nada de|cero)\s+(?:permut|cambi[oa]s?\b)"
                       r"|\bsol[oa]\s+(?:la\s+|se\s+)?(?:venta\b|vend[oe]\b(?!\s+(?:por|xq|para|ya que)))|\bno trades?\b|\bcash only\b|\bnot interested in trades?\b")
_TRADE = re.compile(r"\bpermut|\bv ?/? ?o ?/? ?p\b|\bv/p\b|\bvop\b|\brecibo (?:guitarra|en parte|algo)|\bparte de pago\b|\bcambio por\b|\b(?:venta|vendo) (?:o|y/?o) cambio\b|\bcambio o (?:venta|vendo)\b|\bpriorizo (?:la )?venta\b")
_WANTS = re.compile(r"\bpermut\w*\s+(?:solo\s+)?por\s+([^.\n!|]{4,90})|\b(?:venta|vendo|permut\w*)\b[^.\n]{0,25}?\bbusco\s+([^.\n!|]{4,90})", re.I)


def trade(row: dict) -> bool | None:
    """Si el propio aviso dice que acepta o no permuta. None = no dice nada."""
    text = _flat(f"{row.get('title') or ''}. {row.get('description') or ''}")
    return False if _NO_TRADE.search(text) else True if _TRADE.search(text) else None


def wanted_swap(row: dict) -> str | None:
    """Lo que el aviso dice que recibiría a cambio, con sus palabras."""
    m = _WANTS.search(f"{row.get('title') or ''}. {row.get('description') or ''}")
    if not m:
        return None
    said = re.sub(r"\s+", " ", m[1] or m[2])
    if len(said) >= 88:  # quedó cortado a la mitad de una palabra
        said = said.rsplit(" ", 1)[0].rstrip(" ,;:-(") + "…"
    return (said if "(" in said else said.split(")")[0]).strip(" ,;:-")


# Si una guitarra calza contigo lo dice la vara, igual para todos sus avisos. Lo que opina de eso una lectura rápida se quita de sus textos.
_ROLE_TALK = re.compile(r"\brol(?:es)?\b|\bperfil\b|\b(?:cumplen?|calzan?|encajan?)\b|\bno (?:te )?(?:cubre|sirve|aporta|responde)\b|\bprioridad(?:es)?\b|\btus? (?:gustos?|búsquedas?|estilos?)\b"
                        r"|\b(?:lo )?que (?:tú )?buscas?\b|\bno es (?:lo tuyo|para metal|para ti)\b|\bafín\b|\baviso \d+\b|^por confirmar$", re.I)
_CLAUSE = re.compile(r"(\s*[.;:]\s+|,?\s+(?:pero|aunque)\s+|,\s+)", re.I)


def without_roles(text: str) -> str:
    """El mismo texto, sin las frases que hablan de tus roles: «Gibson USA, pero no cumple tus roles» queda en «Gibson USA.»."""
    if not _ROLE_TALK.search(text):
        return text
    bits, out, gap = _CLAUSE.split(text.strip().rstrip(".")), "", False
    for k in range(0, len(bits), 2):
        bit = bits[k].strip()
        if not bit or _ROLE_TALK.search(bit):
            gap = True
            continue
        fresh = not out or gap
        out += (". " if out and gap else bits[k - 1] if out else "") + (bit[0].upper() + bit[1:] if fresh else bit)
        gap = False
    return out + "." if out else ""


def drop_role_talk(ai: dict) -> None:
    for k in ("headline", "summary"):
        ai[k] = without_roles(str(ai.get(k) or ""))
    for k in ("pros", "cons"):
        ai[k] = [t for x in ai.get(k) or [] if (t := without_roles(str(x)).removesuffix("."))]


def _same_code(a: str, b: str) -> bool:
    """«rg5170» y «rg5170b», «rg4327» y «rgdr4327r», o «rg1570» y «prestige 1570», son el mismo modelo; «jp100» y «jp1000», no."""
    (pa, na), (pb, nb) = (re.match(r"([a-z]*)(\d*)", w).groups() for w in (a, b))
    if na != nb or not na:
        return False
    # Un número escrito sin su letra queda pegado a la palabra anterior («prestige1570», «ltd100fm»): ahí solo cuenta el número.
    loose = [not p or len(p) >= 4 or p in ("ltd", "esp", "prs", "fgn", "evh") for p in (pa, pb)]
    return any(loose) or pa[0] == pb[0] or pa.endswith(pb) or pb.endswith(pa)


def doubt(row: dict) -> str | None:
    """El modelo que anotó la IA no calza con el aviso: "otro" si el aviso trae otro código, "supuesto" si no trae ninguno."""
    ai = row.get("ai") or {}
    if ai.get("verified") or ai.get("mirada") or ai.get("verdict") not in scoring.PRICED or not (code := own_code(ai)):
        return None
    text = _WANTS.sub(" ", f"{row.get('title') or ''} {row.get('description') or ''}") + f" {row.get('notes') or ''}"
    written = {w for w in scoring._key_words(text) if scoring._is_code(w)}
    if any(_same_code(code, w) for w in written) or code in re.sub(r"[^a-z0-9]", "", _flat(row.get("title"))) and not written:
        return None
    return "otro" if codes(row.get("title") or "") else "supuesto"


def better_name(row: dict, brand: str | None, model: str | None) -> bool:
    """¿El modelo que se vio en las fotos reemplaza al anotado? Solo si faltaba, no calzaba con el aviso o era más vago."""
    ai = row.get("ai") or {}
    if not (new := scoring.build_key(brand, model)):
        return False
    old = scoring.build_key(ai.get("brand"), ai.get("model")) if ai.get("verdict") != "sin_datos" else None
    if not old or doubt(row):
        return True
    return new.split()[0] == old.split()[0] and bool(own_code({"brand": brand, "model": model})) and not own_code(ai)


# ---------------------------------------------------------------- vistazo a las fotos
LOOK_FLOOR = 58  # desde aquí conviene mirar las fotos: con buen estado y buen precio todavía puede quedar entre las mejores
DOUBT_FLOOR = 45  # si el modelo anotado no calza con el aviso, se mira desde más abajo
VAGUE_FLOOR = 45  # prioridad de un aviso sin modelo claro (scout.candidate) desde la que se busca el modelo en las fotos
LOOKS = 4  # vistazos por cada análisis a fondo que permite el tope del día: cuestan unas cincuenta veces menos
GROUP = 6  # avisos por consulta


def waiting(settings: dict) -> list[dict]:
    """Avisos que merecen un vistazo y aún no lo tienen, del más al menos prometedor."""
    from . import cola, db, scout
    tried, targets = db.deep_recent(cola.RETRY_DAYS), cola.wanted(settings)
    out = []
    for l in db.list_listings(scope="local", limit=5000):
        ai = l.get("ai") or {}
        if not ai.get("parts") or not l.get("photos") or ai.get("verified") or (ai.get("mirada") is not None and not l.get("ai_stale")):
            continue
        if l["source"] == "facebook" and not l.get("has_detail") or ai.get("mirada") is None and f"mirada:{l['id']}" in tried:
            continue  # sin abrirlo solo tiene la miniatura; o ya se intentó y sus fotos no están disponibles
        mine, base = l.get("favorite") or l.get("stage"), scoring.raw(l)
        if ai.get("verdict") == "sin_datos":
            info = scout.candidate(l, settings)
            if not mine and not (info and info["priority"] >= VAGUE_FLOOR and cola._promising(l)):
                continue
            base = min(72.0, 40 + (info or {"priority": 0})["priority"] * .3)
        elif not mine and (ai["parts"].get("descartada") or base < (DOUBT_FLOOR if doubt(l) else LOOK_FLOOR)):
            continue
        out.append((cola.importance(l, "mirar", base, targets, {})[0], l))
    return [l for _, l in sorted(out, key=lambda x: (-x[0], x[1]["id"]))]


def allowance(settings: dict) -> dict:
    """Cuántos vistazos quedan hoy. Van en proporción al tope de análisis a fondo."""
    from . import db, ranker
    deep = max(0, int(settings.get("deep_per_day") or 0))
    quota = ranker.web_quota(settings) if deep else "ok"
    used = db.looked_today()
    day = LOOKS * (math.ceil(deep / 2) if quota == "scarce" else deep)
    return {"per_day": day, "used": used, "left": 0 if quota == "none" else max(0, day - used)}


def look(log, limit: int | None = None) -> int:
    """Mira las fotos de lo que más promete, de a pocos por pasada. Con `limit` lo pidió la persona: no cuenta el tope del día."""
    from . import db, equipo, jobs, ranker, vara
    from .photos import fetch_cached
    settings = db.get_settings()
    if not (todo := waiting(settings)):
        return 0
    quota = allowance(settings)
    rows = todo[:min(quota["left"], max(2 * GROUP, math.ceil(quota["per_day"] / 3))) if limit is None else limit]
    if not rows:
        log(f"Vistazo a las fotos: {len(todo)} avisos quedan para más adelante.")
        return 0
    log(f"Vistazo a las fotos: {len(rows)} de {len(todo)} avisos, primero los que más prometen…")
    if closed := [l for l in rows if l["source"] == "facebook" and not fetch_cached(l["photos"][0])]:
        jobs.read_details(log, "facebook", closed)  # las direcciones de las fotos vencen: se abre de nuevo el aviso
        rows = [l for r in rows if (l := db.get_listing(r["id"])) and not l["hidden"] and not (l.get("attributes") or {}).get("Vendido")]
    key_of, sheets = jobs._market()[:2]
    done = [0, 0]
    jobs.progress(0, len(rows), "Mirando fotos")

    def on_result(l: dict, res: dict) -> None:
        jobs.check_cancel()
        best, kind = res.pop("portada"), res.pop("es")
        jobs._save_ai(l, res)
        photos = l["photos"]
        db.update_listing(l["id"], cover={"url": photos[(best or 1) - 1], "n": len(photos), "at": db.now(), **({"es": kind} if kind else {})})
        done[0] += 1

    def batch(group: list[dict]) -> None:
        ranker.glance(group, {l["id"]: sheets.get(key_of.get(l["id"])) for l in group}, settings, on_result)
        for l in group:
            db.log_deep(f"mirada:{l['id']}")
        done[1] += len(group)
        jobs.progress(done[1], len(rows), "Mirando fotos")

    try:
        ranker.parallel(equipo.guarded(batch, log, "Vistazo"), [rows[i:i + GROUP] for i in range(0, len(rows), GROUP)], 3)
    finally:
        if done[0]:
            jobs.recompute()
    log(f"  {done[0]} avisos con sus fotos revisadas.")
    vara.run(log)  # los modelos que recién se descubrieron en las fotos
    return done[0]
