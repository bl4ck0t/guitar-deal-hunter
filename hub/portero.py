"""El portero: qué hacer con los avisos que el filtro por palabras no reconoce.

relevance.py es gratis y resuelve casi todo, pero no entiende un nombre mal escrito («Nick Jhonston zurdo»), un modelo sin marca
(«Viper 100pm») ni un título que no dice nada («Vendo o permuto»). Todo eso quedaba en «Descartados» sin que nadie lo mirara.
Lo que el título no permite saber se abre (gratis) y se decide con su descripción; al portero solo se le pregunta, una vez por aviso y muchos
juntos, lo que de verdad necesita criterio. Lo que no es queda en «Descartados»: siempre se puede recuperar a mano.
"""
from __future__ import annotations

from collections import Counter
from typing import Callable, Iterable

from . import db, ranker, relevance

LOT = 50       # avisos por consulta: cada uno cuesta unos 25 tokens; con listas más largas se saltaba guitarras
LOTS = 5       # consultas por pasada
OPEN = 10      # avisos que se abren por pasada para leer su descripción
MEMORY = "_portero"  # números de avisos de Instrumentos que no eran guitarras: ni se guardan ni se preguntan de nuevo
_failed: Counter = Counter()


def _next(l: dict) -> str | None:
    """Qué toca hacer con este aviso: "preguntar" al portero, "abrir" para leerlo, o nada."""
    step = relevance.doubtful(l["title"], l.get("price"), l.get("kind") or relevance.classify(l["title"], l.get("description")))
    if not step or l.get("description"):
        return step and "preguntar"
    if l.get("gate") == "abrir" or step == "abrir" and l["source"] == "facebook":
        return "abrir"
    return "preguntar"  # Mercado Libre no se puede abrir solo: se decide con el título


def waiting() -> list[dict]:
    return [l for l in db.unsorted() if _next(l) == "preguntar"]


def to_open(limit: int = OPEN) -> list[dict]:
    return [l for l in db.unsorted() if l["source"] == "facebook" and not l.get("has_detail") and _next(l) == "abrir"][:limit]


def run(log: Callable[[str], None], cards: Iterable[dict] = ()) -> int:
    """Decide los avisos guardados que estén en duda y los recién vistos en Instrumentos (`cards`). Devuelve cuántas guitarras aparecieron."""
    turned = (db.get_fichas([MEMORY]).get(MEMORY) or {}).get("no") or []
    gone, news = set(turned), []
    for c in cards:
        if c["external_id"] in gone or not (step := _next(c)):
            continue
        gone.add(c["external_id"])
        if step == "abrir":
            db.upsert_listing(c)  # queda esperando a que se lea su descripción
        else:
            news.append(c)
    todo = [x for x in [*waiting(), *news] if _failed[x["external_id"]] < 2][:LOT * LOTS]
    if not todo:
        return 0
    log(f"Portero: {len(todo)} avisos con título dudoso…")
    settings, found, opening, rejected = db.get_settings(), 0, 0, []
    for k in range(0, len(todo), LOT):
        lot = todo[k:k + LOT]
        try:
            said = ranker.gate(lot, settings)
        except ranker.ClaudeError:
            _failed.update(x["external_id"] for x in lot)
            raise
        for x, word in zip(lot, said):
            if word is None:
                _failed[x["external_id"]] += 1
                continue
            if word == "abrir" and x.get("description"):
                word = "no"  # ya se leyó su descripción y sigue sin parecer una guitarra
            if "id" not in x:  # recién visto en Instrumentos: solo se guarda si interesa
                if word == "no":
                    rejected.append(x["external_id"])
                    continue
                x = db.upsert_listing(x)[0]
            db.set_gate(x["id"], word)
            found += word in ("si", "hardware")
            opening += word == "abrir"
    if rejected:
        db.save_ficha(MEMORY, {"no": [*turned, *rejected][-600:]})
    log(f"  {found} eran guitarras eléctricas" + (f"; {opening} se abrirán para ver qué son." if opening else "."))
    return found


def clean(log: Callable[[str], None], limit: int = LOT * LOTS) -> int:
    """Confirma, una vez por aviso, que lo guardado sea una guitarra eléctrica o hardware. Lo demás (clases, cuerdas, juguetes…) sale de las listas.
    Ante la duda se queda. Devuelve cuántos salieron."""
    todo = [x for x in db.unchecked() if _failed[x["id"]] < 2][:limit]
    if not todo:
        return 0
    log(f"Portero: confirmando que {len(todo)} avisos sean guitarras, Floyds o pastillas…")
    settings, count = db.get_settings(), Counter()

    def one(lot: list[dict]) -> None:
        try:
            said = ranker.gate(lot, settings)
        except ranker.ClaudeError:
            _failed.update(x["id"] for x in lot)
            raise
        for x, word in zip(lot, said):
            if word is None:
                _failed[x["id"]] += 1
                continue
            db.set_gate(x["id"], "duda" if word == "abrir" else word)
            count[word] += 1

    ranker.parallel(one, [todo[k:k + LOT] for k in range(0, len(todo), LOT)], 4)
    log(f"  {count['no']} no eran guitarras y salieron de las listas; {count['hardware']} son hardware.")
    return count["no"]
