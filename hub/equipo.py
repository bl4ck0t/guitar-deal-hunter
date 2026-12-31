"""El equipo de agentes y su orquestador.

Cada agente hace una sola cosa y entrega un informe; ninguno es la verdad absoluta. Van de lo más barato a lo más caro, y cada uno le ahorra trabajo al siguiente:
  reglas        (sin IA)             qué es guitarra, qué cuenta el aviso, si acepta permuta y cuánta plata pondrías → relevance.py, revision.py, deal.py
  portero       (solo títulos)       rescata las guitarras con un título raro que las reglas no reconocen          → portero.py
  filtro        (solo texto)         primer puntaje de todo lo nuevo                                               → ranker.rank_all
  vara          (solo nombres)       calce y nivel de cada modelo, todos con la misma escala                       → vara.py
  mejoras       (solo nombres)       qué cambiarle a cada modelo, cuánto cuesta y en qué nivel queda                    → mejoras.py
  potencial     (el aviso entero)    qué trae hoy y cómo quedaría por etapas; instrucciones en skills/potencial.md      → mejoras.py
  catálogo      (todo)               rehace todo con los modelos de siempre (light) o con un solo modelo tope (pesado)  → catalogo.py
  vistazo       (un mosaico)         todas las fotos de un aviso juntas: qué guitarra es, cómo está y su portada    → revision.look
  cola          (sin IA)             ordena por importancia y reparte los análisis a fondo por día                 → cola.py
  observador    (fotos)              en las candidatas a finalista, anota lo que se ve sin saber el modelo          → ranker.observe
  investigador  (internet)           especificaciones del modelo                                                   → ranker.research
  tasador       (internet)           precio usado de esa versión, si puede ser finalista                           → ranker.price
  evaluador     (fotos)              junta los informes y pone las partes de la nota                               → ranker.verify
  contador      (fotos)              si las fuentes no coinciden en las cuerdas, las cuenta a ciegas foto por foto → ranker.count_strings
  permutas      (conversación)       identifica las dos guitarras, las investiga, las tasa y decide                → trade.py
  orquestador   (solo texto)         lee los informes de las finalistas, manda a revisar lo que no cuadra y decide → ranker.choose

Qué modelo atiende a cada uno está en ranker.PLAN. El orden lo lleva el código (gratis y siempre igual).
Cada informe se guarda al llegar. Si un agente falla, los demás siguen sin él; si se acaba la cuota, se para y la próxima pasada retoma desde ahí.
"""
from __future__ import annotations

import re

from datetime import datetime, timedelta, timezone
from typing import Callable

from . import config, db, deal, fichas, jobs, ranker, scoring

FINAL_FLOOR = 75
FACTS = ("cuerdas", "puente", "mastil")
NO_ANSWER = "No encontró el dato."


def guarded(fn: Callable, log, who: str) -> Callable:
    """Una falla suelta no bota el trabajo de los demás. La cuota agotada o la sesión vencida sí detienen todo: insistir no sirve."""
    def run(item):
        try:
            return fn(item)
        except ranker.ClaudeError as exc:
            if ranker.hopeless(exc):
                raise
            log(f"  {who} falló ({exc}); sigo sin su informe.")
    return run


def observe(log, rows: list[dict]) -> None:
    """El observador mira a ciegas las que se van a evaluar. Su informe no mueve la nota: se equivoca cerca de 1 de cada 8 veces,
    y sirve para que el orquestador note cuando no coincide con el evaluador."""
    todo = [l for l in rows if not l.get("seen") and l.get("photos")]
    if not todo:
        return
    done_obs = [0]
    jobs.progress(0, len(todo), "Observando fotos")

    def batch(group: list[dict]) -> None:
        seen: dict[str, dict] = {}
        ranker.observe(group, db.get_settings(), lambda l, s: seen.__setitem__(l["id"], s))
        for l in group:
            db.update_listing(l["id"], seen=seen.get(l["id"], {}))
            done_obs[0] += 1
        jobs.progress(done_obs[0], len(todo), "Observando fotos")

    ranker.parallel(guarded(batch, log, "Observador"), [todo[i:i + 3] for i in range(0, len(todo), 3)], 4)


def covers(log, rows: list[dict], force: bool = False, limit: int = 12) -> int:
    """El fotógrafo elige la portada de los avisos que se muestran arriba. Se elige una vez por aviso (y de nuevo si cambian sus fotos)."""
    todo = [l for l in rows if l.get("photos") and (force or (len(l["photos"]) > 1 and (l.get("cover") or {}).get("n") != len(l["photos"])))]
    if not todo:
        return 0
    log(f"Fotógrafo: eligiendo la mejor foto de {len(todo)} avisos…")
    done = [0]
    processed = [0]
    jobs.progress(0, len(todo), "Eligiendo portadas")

    def batch(group: list[dict]) -> None:
        got = ranker.pick_covers(group, db.get_settings(), limit=limit)
        for i, l in enumerate(group):
            g = got.get(i) or {}
            n = g.get("portada")
            db.update_listing(l["id"], cover={"url": l["photos"][n - 1] if n else l["photos"][0], "n": len(l["photos"]), "at": db.now(),
                                              **({"es": g["es"]} if g.get("es") else {})})
            done[0] += bool(n)
            processed[0] += 1
        jobs.progress(processed[0], len(todo), "Eligiendo portadas")

    ranker.parallel(guarded(batch, log, "Fotógrafo"), [todo[i:i + 4] for i in range(0, len(todo), 4)], 3)
    return done[0]


NAMED_THING = re.compile(r"\b(?:es (?:un|una|el|la|solo un|solo una)|son) (?:bajo|amplificador|pedal|procesador|libro|c[aá]mara|pantal[oó]n|"
                         r"cuerdas|pastilla|set de|gabinete|teclado|piano|[oó]rgano|controlador|cuerpo|m[aá]stil|servicio|"
                         r"guitalele|ukelele|ac[uú]stica|electroac[uú]stica|cl[aá]sica)|\b(?:pedal|pastilla|amplificador|cuerpo|set de cápsulas|"
                         r"controlador de guitar hero|guitarra cl[aá]sica|electroac[uú]stica|ac[uú]stica)\b[^.]{0,40}\bno (?:es|una|guitarra)\b", re.I)


def confirm_rejections(log, limit: int = 20, scope: str = "") -> int:
    """La IA dijo «no es guitarra eléctrica» solo con el título: el fotógrafo mira las fotos. Si coinciden, se descarta; si la foto
    muestra una guitarra eléctrica, sigue esperando la descripción. Así nunca se bota una guitarra solo por el título."""
    rows = [l for l in db.list_listings(scope=scope, limit=5000) if (l.get("ai") or {}).get("dijo_no_guitarra") and (l["ai"].get("verdict") == "sin_datos")
            and l.get("photos") and not (l.get("cover") or {}).get("es")][:limit]
    if rows:
        covers(log, rows, force=True, limit=4)  # para saber qué es bastan unas pocas
    rows = [db.get_listing(l["id"]) for l in rows]
    # Con una sola foto chica el modelo barato a veces ve una guitarra donde hay un bajo: si no coincide con el texto, desempata uno mejor con la foto grande.
    doubt = [l for l in rows if (l.get("cover") or {}).get("es") == "guitarra_electrica"]
    if doubt:
        log(f"Fotógrafo: {len(doubt)} donde la foto y el texto no coinciden; se miran con la foto grande…")
        for k in range(0, len(doubt), 3):
            group = doubt[k:k + 3]
            got = guarded(lambda g: ranker.pick_covers(g, db.get_settings(), model=db.get_settings().get("claude_model") or "gemini-helium-high", side=1024, limit=4), log, "Fotógrafo")(group) or {}
            for i, l in enumerate(group):
                if (got.get(i) or {}).get("es"):
                    l["cover"] = {**l["cover"], "es": got[i]["es"], "por": "evaluador"}
                    db.update_listing(l["id"], cover=l["cover"])
    n = 0
    for l in rows:
        es = (l.get("cover") or {}).get("es")
        said = NAMED_THING.search((l.get("ai") or {}).get("headline") or "")
        if (es and es != "guitarra_electrica") or (not es and said):  # sin foto que se pueda ver: vale si la IA dijo qué es
            db.update_listing(l["id"], ai={**l["ai"], "verdict": "no_es_guitarra", "confirmado_por": f"foto: {es}" if es else f"texto: {said[0]}"}, ai_score=0.0)
            n += 1
    if n:
        log(f"Fotógrafo: {n} avisos no eran guitarras eléctricas (lo confirmaron las fotos).")
    return n


def covers_top(log, limit: int = 16, scope: str = "") -> int:
    """Portadas de lo que ves primero: lo que te sirve (60+), tus favoritos y lo que te ofrecen en permuta, en el orden de la lista."""
    rows = [l for l in db.list_listings(scope=scope, limit=5000) if (l.get("ai_score") or 0) >= 60 or l.get("favorite") or l["source"] == "permuta"]
    rows.sort(key=lambda l: -(l.get("ai_score") or 0))
    return covers(log, rows[:limit])


STRINGS_SAID = re.compile(r"\b([6-9])\s*(?:cuerdas|strings?)\b", re.I)


def claims(listing: dict, ficha: dict | None) -> set[int]:
    """Cuántas cuerdas dice cada fuente: título y descripción, ficha, observador y evaluador."""
    said = {int(n) for n in STRINGS_SAID.findall(f"{listing.get('title')} {(listing.get('description') or '')[:300]}")}
    seen = [(listing.get("seen") or {}).get("cuerdas"), ((listing.get("ai") or {}).get("seen") or {}).get("cuerdas"), (ficha or {}).get("cuerdas") if (ficha or {}).get("ok") else None]
    return said | {n for n in seen if isinstance(n, int) and not isinstance(n, bool)}


def recount(listing: dict, settings: dict) -> int | None:
    """Cuenta a ciegas y lo deja anotado como definitivo. Si las fotos no coinciden entre sí, queda «por confirmar»."""
    n = ranker.count_strings(listing, settings)
    seen = {k: v for k, v in (listing.get("seen") or {}).items() if k != "cuerdas"}
    db.update_listing(listing["id"], seen={**seen, **({"cuerdas": n} if n else {}), "revisado": 1})
    return n


def settle_strings(log, rows: list[dict], sheets: dict[str, dict | None]) -> list[str]:
    """Donde las fuentes no coinciden en las cuerdas, se cuentan aparte. Devuelve los avisos que hay que evaluar de nuevo."""
    todo = [l for l in rows if l and l.get("ai") and not (l.get("seen") or {}).get("revisado") and len(claims(l, sheets.get(l["id"]))) > 1]
    again: list[str] = []

    done_cnt = [0]

    def one(l: dict) -> None:
        before = ((l.get("ai") or {}).get("seen") or {}).get("cuerdas")
        n = recount(l, db.get_settings())
        log(f"  Contador: «{l['title'][:40]}» " + (f"tiene {n} cuerdas." if n else "no se pudo contar con certeza; queda por confirmar."))
        if n != before:
            again.append(l["id"])
        done_cnt[0] += 1
        jobs.progress(done_cnt[0], len(todo), "Contando cuerdas")

    if todo:
        jobs.progress(0, len(todo), "Contando cuerdas")
        log(f"Contador: {len(todo)} avisos donde no coincide el número de cuerdas…")
        ranker.parallel(guarded(one, log, "Contador"), todo, 3)
    return again


def drop_lone_counts(ids: list[str]) -> None:
    """Se contaron las cuerdas y aun así el evaluador la reconoce como un modelo que se fabrica con otro número: ese conteo no basta y queda «por confirmar»."""
    for lid in ids:
        l = db.get_listing(lid) or {}
        ai, seen = l.get("ai") or {}, l.get("seen") or {}
        made = (db.get_fichas([key]).get(key) if (key := scoring.build_key(ai.get("brand"), ai.get("model"))) else None) or {}
        if not seen.get("por_ti") and seen.get("cuerdas") and made.get("ok") and made.get("cuerdas") not in (None, seen["cuerdas"]):
            db.update_listing(lid, seen={k: v for k, v in seen.items() if k != "cuerdas"}, ai={**ai, "seen": {k: v for k, v in (ai.get("seen") or {}).items() if k != "cuerdas"}})


def _attend(order: dict, listing: dict, settings: dict) -> dict:
    """Un agente atiende un pedido del orquestador. Devuelve su respuesta y qué cambió."""
    agent, question = order["agente"], order["pregunta"]
    out = {"agente": agent, "pregunta": question, "respuesta": NO_ANSWER}
    if agent == "fotos" and re.search(r"cuerda|clavija", question, re.I):
        n = recount(listing, settings)
        out.update(respuesta=f"Contadas a ciegas, foto por foto: {n} cuerdas." if n else "Las fotos no coinciden entre sí: queda por confirmar con el vendedor.",
                   seen={"cuerdas": n} if n else {})
        return out
    if agent == "fotos":
        got = ranker.look(listing, question, settings)
        out["respuesta"] = got["respuesta"] or out["respuesta"]
        if got["seguro"] and got["ve"]:
            out["seen"] = got["ve"]
        return out
    key = scoring.model_key(listing["ai"])
    if not key:
        return out
    titles = [listing["title"][:90]]
    if agent == "modelo":
        got = ranker.research([{"m": 0, "marca": listing["ai"]["brand"], "modelo": listing["ai"]["model"], "titulos": titles, "pregunta": question, **fichas.confirmed(listing["ai"])}], settings).get(0)
        if got and got["ok"]:
            db.merge_ficha(key, got)
            out.update(respuesta=got.get("respuesta") or got.get("ojo") or "Ficha del modelo actualizada.", ficha=True)
    elif (ficha := jobs.ficha_of(listing["ai"]) or {}).get("ok"):
        got = fichas.reprice(key, ficha, titles, settings, question=question)
        out["respuesta"] = f"{got['usd_n']} precios comprobados afuera, al centro US${got['usd_mid']}." if got["usd"] else "No halló precios comprobados de esa versión."
        out["ficha"] = bool(got["usd"])
    return out


def _resolve(log, orders: list[dict], final: list[dict], settings: dict) -> bool:
    """Reparte los pedidos, guarda las respuestas y rehace la nota donde cambió un dato de base. False si nadie averiguó nada nuevo."""
    by_id = {l["id"]: l for l in final}
    for o in orders:
        log(f"  Pide revisar «{by_id[o['id']]['title'][:45]}» ({o['agente']}): {o['pregunta']}")
    answers: list[tuple[str, dict]] = []
    done_rev = [0]
    jobs.progress(0, len(orders), "Resolviendo dudas")

    def run_order(o: dict) -> None:
        answers.append((o["id"], _attend(o, by_id[o["id"]], settings)))
        done_rev[0] += 1
        jobs.progress(done_rev[0], len(orders), "Resolviendo dudas")

    ranker.parallel(guarded(run_order, log, "Revisión"), orders, 4)
    again: dict[str, None] = {}
    for lid, a in answers:
        l = db.get_listing(lid)
        log(f"  «{l['title'][:45]}»: {a['respuesta']}")
        notes = [r for r in l["ai"].get("revisiones") or [] if r["pregunta"] != a["pregunta"]] + [{k: a[k] for k in ("agente", "pregunta", "respuesta")}]
        db.update_listing(lid, ai={**l["ai"], "revisiones": notes[-4:]})
        facts = a.get("seen") or {}
        if facts:
            db.update_listing(lid, seen={**(l.get("seen") or {}), **facts, "revisado": 1})
        if a.get("ficha") or any(facts.get(k) and facts[k] != (l["ai"].get("seen") or {}).get(k) for k in FACTS):
            again[lid] = None
    if again:
        jobs.verify_listings(log, [db.get_listing(i) for i in again])
    return any(a["respuesta"] != NO_ANSWER for _, a in answers)


def _decide_scope(log, scope: str) -> int:
    """El orquestador compara a las finalistas de un solo mercado (local o internacional) sin mezclarlos."""
    settings = db.get_settings()
    final = db.finalists(scope=scope)
    if not final or not settings.get("final_model"):
        return 0
    scope_tag = "Local" if scope == "local" else "Internacional" if scope == "international" else ""
    prefix = f"Orquestador ({scope_tag})" if scope_tag else "Orquestador"
    name = settings["final_model"].replace("-", " ").title()

    def choose(last: bool) -> tuple[dict, list[dict]]:
        return ranker.choose(final, settings, {l["id"]: jobs.ficha_of(l["ai"]) for l in final}, last)

    jobs.progress(1, 4, f"Comparando finalistas {scope_tag}".strip())
    log(f"{prefix}: comparando los informes de {len(final)} finalistas…")
    got, orders = choose(last=False)
    name = ranker.current_provider_label() or name
    if orders:
        jobs.progress(2, 4, f"Revisando {len(orders)} dudas")
        if _resolve(log, orders, final, settings):
            final = db.finalists(scope=scope)
            jobs.progress(3, 4, f"Decisión final {scope_tag}".strip())
            log(f"{prefix} ({name}): decidiendo con las respuestas…")
            got, _ = choose(last=True)
            name = ranker.current_provider_label() or name
        else:
            log(f"{prefix}: sin datos nuevos; vale la primera decisión.")
    jobs.progress(4, 4, "Guardando decisiones")
    for l in final:
        now = (db.get_listing(l["id"]) or {}).get("ai") or {}
        if (d := got.get(l["id"])) and now.get("at") == l["ai"].get("at"):  # si entremedio se volvió a puntuar, esta decisión ya no corresponde
            if now.get("decision") != d["decision"]:
                jobs._outdate(now)  # el texto defendía otra conclusión
            db.update_listing(l["id"], ai={**now, **d, "decided_price": l.get("price"), "decided_raw": now.get("raw"),
                                          "decided_deal": deal.points(now.get("trato"), l.get("price"), settings), "decided_by": name, "decided_at": db.now()})
    jobs.recompute()  # la decisión entra en el puntaje: el orden de la lista cambia al tiro
    log(f"{prefix} ({name}): {sum(d['decision'] == 'ver' for d in got.values())} para ver, de {len(got)}.")
    return len(got)


def decide(log, scope: str = "") -> int:
    """Decide finalistas manteniendo siempre separados Local e Internacional."""
    if scope in ("local", "international"):
        if scope == "international" and not config.INTERNATIONAL_ENABLED:
            return 0
        return _decide_scope(log, scope)
    if not config.INTERNATIONAL_ENABLED:
        return _decide_scope(log, "local")
    return _decide_scope(log, "local") + _decide_scope(log, "international")


def price_top(log, limit: int = 4, scope: str = "") -> int:
    """Comprueba el precio de las finalistas que aún dependen de un rango sin verificar. De a pocas, para repartir el gasto."""
    todo = [l for l in db.finalists(scope=scope) if (f := jobs.ficha_of(l["ai"])) and f.get("ok") and not fichas.priced(f)]
    todo = sorted(todo, key=lambda l: not _arrived(l))[:limit]  # primero las recién llegadas: son las que se venden rápido
    if todo:
        fichas.ensure(todo, db.get_settings(), log, only_prices=True)
        jobs.recompute()
    return len(todo)


def _arrived(l: dict) -> bool:
    """Finalista sin decisión que apareció hace menos de dos días, o cuya decisión caducó porque cambió su precio o el presupuesto."""
    if l["ai"].get("decision") or scoring.raw(l) < FINAL_FLOOR:
        return False
    return bool(l["ai"].get("decided_at")) or datetime.now(timezone.utc) - datetime.fromisoformat(l["first_seen"]) < timedelta(hours=48)


def _undecided_scope(auto: bool, scope: str) -> bool:
    final = db.finalists(scope=scope) if db.get_settings().get("final_model") else []
    if auto and (last := max((l["ai"].get("decided_at") or "" for l in final), default="")):
        if datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(hours=3 if any(map(_arrived, final)) else 22):
            return False
    return any(not l["ai"].get("decision") and (scoring.raw(l) >= FINAL_FLOOR or l["favorite"]) for l in final)


def undecided(auto: bool = False, scope: str = "") -> bool:
    """¿Hay una finalista sin comparar? Con las mismas de siempre no se gasta nada. En automático, una vez al día; si llegó una nueva, a las 3 horas."""
    if scope in ("local", "international"):
        if scope == "international" and not config.INTERNATIONAL_ENABLED:
            return False
        return _undecided_scope(auto, scope)
    if not config.INTERNATIONAL_ENABLED:
        return _undecided_scope(auto, "local")
    return _undecided_scope(auto, "local") or _undecided_scope(auto, "international")


def decide_top(log, auto: bool = False, scope: str = "") -> int:
    if scope in ("local", "international"):
        if scope == "international" and not config.INTERNATIONAL_ENABLED:
            return 0
        return _decide_scope(log, scope) if _undecided_scope(auto, scope) else 0
    total = 0
    scopes = ("local", "international") if config.INTERNATIONAL_ENABLED else ("local",)
    for sc in scopes:
        if _undecided_scope(auto, sc):
            total += _decide_scope(log, sc)
    return total
