"""El trato: cómo conseguirías cada guitarra entregando UNA de tus cosas y poniendo la menor plata posible.

Solo cuentas, sin IA. Entregas algo tuyo solo por una guitarra que vale lo mismo o más, y la diferencia la pones tú: nadie te da plata a favor. Un cambio se hace en persona: en Mercado Libre, que muestra
avisos de todo el país y no dice de dónde son, solo se propone si el aviso dice que permuta. Lo que entregas es lo que marcaste «sí» en Mi setup; el tope de efectivo se pone en Ajustes.
"""
from __future__ import annotations

import re

from . import revision, scoring

ACCEPTS, REFUSES = 8, 8  # puntos que suma decir que acepta permuta, o que resta decir que no, si diste prioridad a las permutas
OVER, OVER_MAX = 50, 40  # pasar tu tope de efectivo resta: 5 puntos por cada 10% de más. Un poco se negocia; mucho no es una opción, por buena que sea


def value(item: dict) -> int:
    """Lo que vale en una permuta: lo que pusiste tú o, si no, su tasación."""
    return int(item.get("valor_permuta") or item.get("valor_ejemplar") or item.get("valor_manual") or 0)


def short(item: dict) -> str:
    """Nombre corto para la tarjeta: «Gibson», «RGIB6», «Nano Cortex»."""
    model = str(item.get("modelo") or "")
    if item.get("tipo") == "equipo":
        return model
    if re.search(r"bar[ií]ton[ao]", model, re.I):
        return "Barítona"
    return next((w for w in model.split() if re.search(r"\d{2}|[A-Z]{3,}\d", w) and not re.fullmatch(r"(19|20)\d\d", w)), None) or str(item.get("marca") or model)


def offers(settings: dict) -> list[dict]:
    """Lo que estás dispuesto a entregar, de lo que más vale a lo que menos."""
    out = [{"id": g.get("id"), "name": f"{g.get('marca') or ''} {g.get('modelo') or ''}".strip(), "short": short(g), "value": value(g)}
           for g in settings.get("my_guitars") or [] if g.get("permuta") in (True, "si") and value(g)]
    return sorted(out, key=lambda x: -x["value"])


def limit(settings: dict) -> int:
    """Hasta qué precio llegas: tu cosa de más valor más tu tope de efectivo."""
    return int(settings.get("budget_max_clp") or 0) + max((x["value"] for x in offers(settings)), default=0)


def accepts(row: dict, ai: dict | None = None) -> bool | None:
    """¿El vendedor acepta permuta? Manda tu nota, después lo que dice el aviso y al final lo que entendió la IA. None = no lo dice."""
    ai = ai if ai is not None else row.get("ai") or {}
    refused = (ai.get("parts") or {}).get("sin_permuta")
    if row.get("source") == "permuta":
        return True
    if ai.get("before_note") and refused:
        return False
    said = revision.trade(row)
    return said if said is not None else False if refused else None


def best(price: int | None, settings: dict) -> dict | None:
    """Qué conviene entregar por ese precio: lo de más valor que no lo pase, así pones menos plata. Si todo lo tuyo vale más, no hay permuta."""
    if not price or price < scoring.FAKE_PRICE:
        return None
    pick = next((x for x in offers(settings) if x["value"] <= price), None)
    return pick and {**pick, "cash": price - pick["value"]}


def of(row: dict, settings: dict, ai: dict | None = None) -> dict | None:
    """Resumen del trato para el puntaje y la pantalla. `falta` = lo que pasa tu tope de efectivo."""
    from . import db
    if not db.is_local_source(row.get("source")):
        return None  # una tienda de afuera no recibe permutas: su costo ya se muestra aparte
    price, says, cap = row.get("price"), accepts(row, ai), int(settings.get("budget_max_clp") or 0)
    out: dict = {"acepta": says}
    far = row.get("source") == "mercadolibre" and not says
    if far and says is None:
        out["lejos"] = True  # se cuenta solo en efectivo
    if row.get("source") == "permuta":
        asked = re.search(r"a cambio de tu (.+?)(?: y (?:te pasan|pones)\b|, sin plata)", str(row.get("description") or ""))
        words = set(re.findall(r"[a-z0-9]+", scoring._norm_ascii(asked[1]))) if asked else set()
        mine = [x for x in offers(settings) if words & set(re.findall(r"[a-z]*\d+[a-z0-9]*", scoring._norm_ascii(x["name"])))
                or words >= set(re.findall(r"[a-z0-9]+", scoring._norm_ascii(x["name"])))]
        out["ofrecida"] = True
        if not asked or mine or not offers(settings):
            return out
        out["piden"] = short({"modelo": asked[1]})  # no lo entregas: queda ver qué podrías ofrecerle tú
    if not price or price < scoring.FAKE_PRICE:
        return out
    swap = best(price, settings) if says is not False and not far else None
    if swap and (says or price > cap or settings.get("trade_first")):
        out.update(con=swap["short"], pone=swap["cash"])
    need = out.get("pone", price)
    if cap and need > cap:
        out["falta"] = need - cap
    if wants := says and revision.wanted_swap(row):
        out["pide"] = wants
    return out


def rows(deal: dict | None, price: int | None, settings: dict) -> list[list]:
    """Lo que el trato suma o resta en la nota. Pasarse de tu tope resta siempre; aceptar permuta o no, solo si les diste prioridad."""
    if not deal:
        return []
    out = []
    if not settings.get("trade_first"):
        pass
    elif deal.get("piden"):
        out.append([f"Te piden tu {deal['piden']}, que no entregas", -REFUSES])
    elif deal["acepta"] and (deal.get("ofrecida") or deal.get("con") or not price or price < scoring.FAKE_PRICE or not offers(settings)):  # si vale menos que todo lo tuyo, que permute no te sirve
        out.append(["Acepta permuta", ACCEPTS])
    elif deal["acepta"] is False:
        out.append(["No acepta permuta", -REFUSES])
    if (over := deal.get("falta")) and (cap := int(settings.get("budget_max_clp") or 0)):
        out.append([f"Pasa tu tope de efectivo por ${over:,}".replace(",", "."), -min(OVER_MAX, OVER * over / cap)])
    return out


def points(deal: dict | None, price: int | None, settings: dict) -> float:
    return sum(v for _, v in rows(deal, price, settings))


def _money(n: int) -> str:
    return f"${abs(int(n)):,}".replace(",", ".")


def told(row: dict, settings: dict) -> str:
    """El trato en palabras, para los agentes que comparan y recomiendan."""
    deal = of(row, settings) or {}
    price, cap = row.get("price"), int(settings.get("budget_max_clp") or 0)
    if deal.get("ofrecida") and not deal.get("piden"):
        return "se la ofrecen en permuta"
    says = {True: "acepta permuta", False: "no acepta permuta", None: "no dice si acepta permuta"}[deal.get("acepta")]
    if deal.get("lejos"):
        says = "es de Mercado Libre, puede estar en otra región: solo en efectivo, sin permuta"
    if deal.get("piden"):
        says = f"se la ofrecen, pero por su {deal['piden']}, que no entrega; habría que contraofertar"
    if not price or price < scoring.FAKE_PRICE:
        return f"{says}; no se sabe el precio"
    if deal.get("con"):
        cash = deal["pone"]
        how = f"entregando su {deal['con']} " + (f"pone {_money(cash)}" if cash > 0 else "queda mano a mano")
    else:
        how = f"cuesta {_money(price)} en efectivo"
    return f"{says}; {how}" + (f": pasa su tope de efectivo por {_money(deal['falta'])}" if deal.get("falta") else "" if cap else "")


def opening(row: dict, settings: dict) -> dict | None:
    """Con qué partir la conversación con el vendedor: lo que entregas y un monto con espacio para negociar."""
    deal = of(row, settings) or {}
    if not deal.get("con") or deal.get("falta", 0) > 0 and deal["acepta"] is None and deal["falta"] > .15 * row["price"]:
        return None
    item = next(x for x in offers(settings) if x["short"] == deal["con"])
    cash = int(round((deal["pone"] - .08 * row["price"]) / 10_000) * 10_000)  # parte bajo: el vendedor siempre pide algo más
    money = {"pongo": min(cash, int(settings.get("budget_max_clp") or cash))} if cash > 0 else {}
    return {"entrego": item["name"], **money, "acepta_permuta": deal["acepta"]}
