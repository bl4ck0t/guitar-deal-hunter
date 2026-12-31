"""Actualizar el catálogo completo con un solo modelo, para que todas las guitarras queden medidas con la misma mano.

Light: cada agente con su modelo de siempre. Pesado: todos con el mejor (Opus 5.6 o Astra), pensando al máximo y sin mezclar proveedores.
Primero pasa todo el catálogo por el puntaje, el nivel, los precios y los upgrades; después, de la mejor a la peor, fotos y análisis a fondo una por una.
Cada avance queda guardado en el aviso: si se corta la app o se acaba la cuota, sigue solo desde donde quedó. Trabaja por turnos para no frenar las búsquedas.
"""
from __future__ import annotations

import time
from collections import Counter
from datetime import datetime, timezone

from . import config, db, mejoras, ranker, scoring, tasacion, vara

KEY = "_catalogo"
MODES = {"light": "Catálogo light", "opus": "Catálogo pesado · Opus 5.6", "astra": "Catálogo pesado · Astra"}
BY = {"opus": "Opus 5.6", "astra": "astra"}  # cómo firma cada modelo lo que puntúa
TURN = 20 * 60  # después de esto deja pasar a las búsquedas que toquen y retoma
GROUP = 8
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
    return (ai.get("at") or "") >= since and BY.get(mode, "") in str(ai.get("llm") or "") or mode == "light" and bool(ai.get("verified"))


def _deep(l: dict, since: str, mode: str) -> bool:
    ai = l.get("ai") or {}
    return bool(ai.get("verified") and _scored(l, since, mode) and ai.get("analysis") and not ai.get("analysis_old"))


def status() -> dict:
    s = state()
    if not s.get("modo"):
        return {"modo": None}
    rows, since, mode = _rows(), s["desde"], s["modo"]
    return {**s, "nombre": MODES[s["modo"]], "total": len(rows), "puntuadas": sum(_scored(l, since, mode) for l in rows), "a_fondo": sum(_deep(l, since, mode) for l in rows)}


def begin(mode: str) -> None:
    """Parte de cero, salvo que ese mismo modo haya quedado a medias: ahí sigue."""
    s = state()
    _tried.clear()
    if s.get("modo") == mode and s.get("estado") in ("pausa", "detenido", "andando"):
        _set(estado="andando", vuelve=0, motivo="")
    else:
        _set(modo=mode, desde=db.now(), estado="andando", vuelve=0, motivo="", modelos=False)


def stop() -> None:
    if state().get("estado") in ("andando", "pausa"):
        _set(estado="detenido", motivo="Lo detuviste tú.")


def resume_due() -> bool:
    s = state()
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
                if not _step(log, mode, since, done, jobs, equipo):
                    _set(estado="listo", motivo="", termino=db.now())
                    log(f"✓ {MODES[mode]}: todo el catálogo quedó al día.")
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


def _step(log, mode: str, since: str, done: dict, jobs, equipo) -> bool:
    """El siguiente pedazo de trabajo, o False si no queda nada."""
    rows = _rows()
    left = [l for l in rows if not _scored(l, since, mode) and _tried[l["id"]] < 2]
    # 1) Puntaje. Lo ya evaluado con sus fotos no vuelve al filtro por texto: en el pesado se rehace entero en el paso 3.
    if plain := [l for l in left if not (l.get("ai") or {}).get("verified")][:160]:
        log(f"{MODES[mode]}: puntuando {len(plain)} de {len(left)} que faltan…")
        for l in plain:
            _tried[l["id"]] += 1
        done["puntuadas"] += jobs.rank_pending(log, [l["id"] for l in plain])["ranked"]
        return True
    # 2) Cada modelo: nivel, precios y upgrades.
    if not state().get("modelos"):
        for table in (vara, tasacion, mejoras):
            table._missed.clear()
        vara.run(log, 5000, force=True)
        tasacion.run(log, 5000)
        mejoras.run(log, 5000)
        _set(modelos=True)
        return True
    if mode == "light":
        return False
    # 3) Una por una: ficha, fotos y análisis escrito.
    todo = [l for l in rows if not _deep(l, since, mode) and _tried[f"fondo:{l['id']}"] < 2][:GROUP]
    if not todo:
        for table in (vara, tasacion, mejoras):  # modelos que recién se descubrieron al ver las fotos
            table.run(log, 5000)
        equipo.decide(log, "local")
        return False
    log(f"{MODES[mode]}: {sum(_deep(l, since, mode) for l in rows)} de {len(rows)} ya tienen análisis a fondo; siguen {len(todo)}…")
    for l in todo:
        _tried[f"fondo:{l['id']}"] += 1
    if look := [l for l in todo if not (l["ai"] or {}).get("verified") or not _scored(l, since, mode)]:
        jobs.verify_listings(log, look, lean=True)

    def write(l: dict) -> None:
        jobs.check_cancel()
        now = db.get_listing(l["id"]) or {}
        if (now.get("ai") or {}).get("verified") and not now.get("hidden") and not _deep(now, since, mode):
            jobs.explain_one(l["id"], force=True, lean=True)

    ranker.parallel(equipo.guarded(write, log, "Análisis"), todo, 4)
    done["a_fondo"] += sum(_deep(db.get_listing(l["id"]) or {}, since, mode) for l in todo)
    return True
