"""Actualizar el catálogo completo con un solo modelo, para que todas las guitarras queden medidas con la misma mano.

Light: cada agente con su modelo de siempre. Pesado: todos con el mejor (Opus 5.6 o Astra), pensando al máximo y sin mezclar proveedores.
El pesado hace primero las importantes (tus favoritas y las de 60 puntos o más) completas: puntaje, nivel, precios, upgrades, fotos y análisis escrito.
El resto va después de a poco, en tandas chicas con descanso entre una y otra, de la mejor a la peor, y solo desde la gama media (MIN_LEVEL):
bajo eso queda el puntaje. Una guitarra de entrada cuesta lo mismo de analizar que una buena, y no se compraría.
Al terminar queda atento: de ahí en adelante solo analiza a fondo los avisos nuevos. Lo que ya pasó por aquí lleva un sello (`fondo`) y no se repite.
Cada avance queda guardado en el aviso: si se corta la app o se acaba la cuota, sigue solo desde donde quedó. Trabaja por turnos para no frenar las búsquedas.
"""
from __future__ import annotations

import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config, db, mejoras, portero, ranker, scoring, tasacion, vara

KEY = "_catalogo"
MODES = {"light": "Catálogo light", "opus": "Catálogo pesado · Opus 5.6", "astra": "Catálogo pesado · Astra"}
TURN = 20 * 60  # después de esto deja pasar a las búsquedas que toquen y retoma
GROUP = 8
TOP = 60  # desde este puntaje es importante
MIN_LEVEL = 4  # gama mínima para el análisis a fondo: la de una Ibanez RG320 (ver la escala en vara.py)
SOME, REST = 40, 3600  # cada tanda del resto: cuántas puntúa, y cuánto descansa después
RESTING = "Terminó una tanda; las que faltan van de a poco."
WATCH = 600  # ya terminado, cada cuánto mira si llegaron avisos nuevos
MODELS = 200  # modelos por tanda, los más prometedores primero
_looked = 0.0
_tried: Counter = Counter()  # lo que no resultó en esta sesión: no se insiste para siempre


def state() -> dict:
    return {k: v for k, v in (db.get_fichas([KEY]).get(KEY) or {}).items() if k != "at"}


def _set(**data) -> None:
    db.merge_ficha(KEY, data)


def _rows() -> list[dict]:
    """Todo lo que está a la venta en Chile, de la mejor a la peor; tus favoritas primero."""
    rows = [l for l in db.list_listings(scope="local", limit=5000) if l["source"] != "permuta" and not l.get("hidden") and not (l.get("attributes") or {}).get("Vendido")
            and (l.get("kind_user") or l.get("kind")) == "guitarra"]
    return sorted(rows, key=lambda l: (not (l.get("favorite") or l.get("stage")), -(l.get("ai_score") or 0), l["id"]))


def _scored(l: dict, since: str, mode: str = "") -> bool:
    """Puntuada en esta vuelta y, en el pesado, por ese modelo: lo que el piloto puntúe entremedio con otro no cuenta."""
    ai = l.get("ai") or {}
    return _sealed(l, since) or (ai.get("at") or "") >= since and ranker.SIGNS.get(mode, "") in str(ai.get("llm") or "") or mode == "light" and bool(ai.get("verified"))


def _sealed(l: dict, since: str) -> bool:
    return bool(since) and (l.get("ai") or {}).get("fondo") == since


def _deep(l: dict, since: str, mode: str) -> bool:
    """Ya pasó por todo en esta vuelta. Que después cambie el aviso, lo revise el piloto o el texto quede atrás no la devuelve a la fila."""
    ai = l.get("ai") or {}
    return _sealed(l, since) or bool(ai.get("verified") and _scored(l, since, mode) and ai.get("analysis"))


def _seal(rows: list[dict], since: str, mode: str) -> None:
    """Deja marcadas las que ya están completas: jobs conserva el sello en cada evaluación que venga después."""
    for l in rows:
        if _deep(l, since, mode) and not _sealed(l, since):
            db.update_listing(l["id"], ai={**l["ai"], "fondo": since})


def _texted(l: dict) -> bool:
    return not (l.get("ai") or {}).get("analysis_old")


def status() -> dict:
    s = state()
    if not s.get("modo"):
        return {"modo": None}
    rows, since, mode = _rows(), s["desde"], s["modo"]
    top, goal = [l for l in rows if _important(l)], [l for l in rows if _worth(l) or _deep(l, since, mode)]
    hour = datetime.fromtimestamp(time.time() - 3600, timezone.utc).isoformat(timespec="seconds")
    return {**s, "atento": _watching(s), "ultima_hora": sum(_deep(l, since, mode) and l["ai"]["at"] >= hour for l in rows), "nombre": MODES[mode], "importantes_total": len(top), "importantes_listas": sum(_deep(l, since, mode) for l in top), "total": len(rows), "meta": len(goal), "puntuadas": sum(_scored(l, since, mode) for l in rows), "a_fondo": sum(_deep(l, since, mode) for l in rows)}


def begin(mode: str) -> None:
    """Parte de cero, salvo que ese mismo modo haya quedado a medias: ahí sigue."""
    s = state()
    _tried.clear()
    if s.get("modo") == mode and s.get("estado") in ("pausa", "detenido", "andando"):
        _set(estado="andando", vuelve=0, motivo="")
    else:
        _set(modo=mode, desde=db.now(), estado="andando", vuelve=0, motivo="", modelos=False, importantes=False, termino="")


def stop() -> None:
    s = state()
    if s.get("estado") in ("andando", "pausa") or _watching(s):
        _set(estado="detenido", motivo="Lo detuviste tú.")


def pace(nonstop: bool) -> None:
    """De corrido, o con una hora de descanso entre tandas. Vale al tiro, también a mitad de una tanda; la pausa por cuota se respeta igual."""
    resting = state().get("motivo") == RESTING
    _set(corrido=nonstop, **({"vuelve": 0} if nonstop and resting else {}))


def _watching(s: dict) -> bool:
    """Ya terminó el pesado: queda atento a los avisos nuevos."""
    return bool(s.get("termino")) and s.get("modo") in ranker.HEAVY


def _new(s: dict) -> list[dict]:
    """Avisos llegados después de terminar y que aún no se analizan a fondo."""
    return [l for l in _rows() if l["first_seen"] >= s["termino"] and _tried[f"fondo:{l['id']}"] < 2 and _worth(l) and not _deep(l, s["desde"], s["modo"])]


def resume_due() -> bool:
    global _looked
    s = state()
    if s.get("estado") == "listo" and _watching(s) and time.time() - _looked >= WATCH:
        _looked = time.time()
        return bool(_new(s))
    return s.get("estado") in ("andando", "pausa") and time.time() >= (s.get("vuelve") or 0)


def _pause(why: str, until: float) -> None:
    _set(estado="pausa", motivo=why, vuelve=int(until))


def _quota(mode: str) -> tuple[str, float] | None:
    """Por qué hay que esperar y hasta cuándo. De la cuota semanal de Claude se deja un resto: es la misma con que trabajas."""
    if mode == "opus":
        for kind, w in ranker.claude_quota().items():
            week = "day" in kind
            if w.get("status") == "rejected" or week and w.get("status") == "allowed_warning":
                return ("Queda poca cuota semanal de Claude y te la dejo para ti." if week else "Se acabó la cuota de Claude de este rato."), float(w["resetsAt"]) + 60
        return None
    if mode == "astra" and not ranker.codex_available():
        return "Se acabó la cuota de ChatGPT de este rato.", time.time() + 1800
    return None


def run(log) -> dict:
    """Un turno de trabajo. Devuelve cuánto avanzó; lo que falte lo retoma el piloto."""
    from . import equipo, jobs
    s = state()
    mode, since, t0, done = s["modo"], s["desde"], time.monotonic(), {"puntuadas": 0, "a_fondo": 0}
    _set(estado="andando", vuelve=0, motivo="")
    slips = 0
    if mode != "light":
        _seal(_rows(), since, mode)
    with ranker.heavy(None if mode == "light" else mode, since):
        while True:
            jobs.check_cancel()
            if wait := _quota(mode):
                _pause(*wait)
                log(f"⚠ {wait[0]} Sigo solo a las {datetime.fromtimestamp(wait[1]):%H:%M del %d-%m}. Lo avanzado quedó guardado.")
                return done
            if time.monotonic() - t0 > TURN:
                log("Turno terminado: dejo pasar a las búsquedas y retomo.")
                return done
            try:
                went = _step(log, mode, since, done, jobs, equipo)
                if went == "descansa" and not state().get("corrido"):
                    _pause(RESTING, time.time() + REST)
                    log("Tanda lista. Descanso una hora y sigo.")
                    return done
                if not went:
                    _set(estado="listo", motivo="", termino=s.get("termino") or db.now())
                    log(f"✓ {MODES[mode]}: " + ("avisos nuevos analizados." if s.get("termino") else "todo el catálogo quedó al día."))
                    return done
                slips = 0
            except ranker.ClaudeError as exc:
                jobs.check_cancel()
                if _quota(mode):
                    continue
                slips += 1
                if slips >= 3:
                    _pause("La IA no está respondiendo.", time.time() + 900)
                    log(f"⚠ La IA no está respondiendo ({exc}). Reintento en 15 minutos.")
                    return done
                time.sleep(65)


def _important(l: dict) -> bool:
    return bool(l.get("favorite") or l.get("stage")) or (l.get("ai_score") or 0) >= TOP


def _level(l: dict) -> float | None:
    ai = l.get("ai") or {}
    return (ai.get("level") or {}).get("niv", (ai.get("parts") or {}).get("niv"))


def _worth(l: dict) -> bool:
    """¿Merece el análisis a fondo? Las importantes y las de gama media para arriba. Sin nivel aún no se descarta: primero se puntúa."""
    return _important(l) or (n := _level(l)) is None or n >= MIN_LEVEL


@contextmanager
def _unless_quota(mode: str, keys: list[str]):
    """Si se cortó porque se acabó la cuota, no cuenta como intento: esas guitarras no tienen la culpa."""
    try:
        yield
    except ranker.ClaudeError:
        if _quota(mode):
            _tried.subtract(keys)
        raise


def _score(log, rows: list[dict], size: int, mode: str, since: str, done: dict, jobs) -> bool:
    """Lo ya evaluado con sus fotos no vuelve al filtro por texto: en el pesado se rehace entero al analizarlo a fondo.
    Tampoco lo que ya se sabe que va a fondo: ahí recibe su puntaje, y hacerlo antes por texto era pagarlo dos veces."""
    left = [l for l in rows if not _scored(l, since, mode) and _tried[l["id"]] < 2 and not (l.get("ai") or {}).get("verified")
            and (mode == "light" or _level(l) is None or not _worth(l))]
    if not (part := left[:size]):
        return False
    log(f"{MODES[mode]}: puntuando {len(part)} de {len(left)} que faltan…")
    for l in part:
        _tried[l["id"]] += 1
    with _unless_quota(mode, [l["id"] for l in part]):
        done["puntuadas"] += jobs.rank_pending(log, [l["id"] for l in part])["ranked"]
    return True


def _models(log, limit: int) -> int:
    """Nivel, precios y upgrades de los modelos que falten, los más prometedores primero."""
    return vara.run(log, limit, force=True) + tasacion.run(log, limit) + mejoras.run(log, limit)


def _study(log, rows: list[dict], mode: str, since: str, done: dict, jobs, equipo, final: bool = False) -> bool:
    """Ficha, fotos y análisis escrito de las siguientes. Los textos que quedaron atrás por un cambio de precio se reescriben una sola vez, al final:
    hacerlo sobre la marcha los escribía de nuevo cada vez que se movía un precio."""
    rows = [l for l in rows if _worth(l) or _deep(l, since, mode)]
    left = [l for l in rows if _tried[f"fondo:{l['id']}"] < 2]
    todo = [l for l in left if not _deep(l, since, mode)][:GROUP]
    if not todo and final:
        todo = [l for l in left if not _texted(l)][:GROUP]
    if not todo:
        return False
    log(f"{MODES[mode]}: {sum(_deep(l, since, mode) for l in rows)} de {len(rows)} ya tienen análisis a fondo; siguen {len(todo)}…")
    for l in todo:
        _tried[f"fondo:{l['id']}"] += 1
    look = [l for l in todo if not (l["ai"] or {}).get("verified") or not _scored(l, since, mode)]

    def write(l: dict) -> None:
        jobs.check_cancel()
        now = db.get_listing(l["id"]) or {}
        if (now.get("ai") or {}).get("verified") and not now.get("hidden") and not (_deep(now, since, mode) and _texted(now)):
            jobs.explain_one(l["id"], force=True, lean=True)

    with _unless_quota(mode, [f"fondo:{l['id']}" for l in todo]):
        if look:
            jobs.verify_listings(log, look, lean=True)
        ranker.parallel(equipo.guarded(write, log, "Análisis"), todo, 4)
    fresh = [l for l in (db.get_listing(l["id"]) for l in todo) if l]
    _seal([l for l in fresh if _texted(l)], since, mode)
    done["a_fondo"] += sum(_deep(l, since, mode) for l in fresh)
    return True


def _step(log, mode: str, since: str, done: dict, jobs, equipo) -> str:
    """El siguiente pedazo: "sigue", "descansa" (terminó una tanda del resto) o "" si no queda nada."""
    portero.clean(log, 5000)  # primero, que no quede nada que no sea guitarra: así no gasta en lo que sobra
    rows = _rows()
    if mode == "light":
        if _score(log, rows, 160, mode, since, done, jobs):
            return "sigue"
        _models(log, 5000)
        return ""
    if _watching(state()):  # el nivel y el precio de los modelos nuevos los pone el piloto
        rows = _new(state())
        scored = _score(log, rows, SOME, mode, since, done, jobs)
        return "descansa" if _study(log, _new(state()), mode, since, done, jobs, equipo) or scored else ""
    top = [l for l in rows if _important(l)]
    if _score(log, top, 160, mode, since, done, jobs):
        return "sigue"
    if not state().get("modelos"):
        for table in (vara, tasacion, mejoras):
            table._missed.clear()
        _models(log, MODELS)
        _set(modelos=True)
        return "sigue"
    if _study(log, top, mode, since, done, jobs, equipo):
        return "sigue"
    if not state().get("importantes"):
        _models(log, MODELS)  # modelos que recién se descubrieron al ver las fotos
        equipo.decide(log, "local")
        _set(importantes=True)
        log("✓ Las importantes quedaron completas. El resto va de a poco.")
        return "descansa"
    worked = _score(log, rows, SOME, mode, since, done, jobs)
    worked = bool(_models(log, MODELS)) or worked
    return "descansa" if _study(log, _rows(), mode, since, done, jobs, equipo, final=True) or worked else ""
