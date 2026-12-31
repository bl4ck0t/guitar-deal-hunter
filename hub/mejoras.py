"""Qué tan buena quedaría cada guitarra con un par de mejoras, y cuánto cuestan.

Las pastillas se cambian en una tarde y son lo que más se nota; el mástil, las maderas y la construcción no. Una guitarra de gama media con buena base puede quedar
a la altura de una mucho más cara. Aquí un agente que conoce los catálogos juzga muchos modelos por consulta (unos 200 tokens cada uno) y se paga una vez:
es del MODELO tal como sale de fábrica.
Después se lee cada aviso que promete, porque lo que cuenta es lo que esa guitarra trae HOY: nunca se recomienda cambiar unas pastillas que ya son buenas.
Son dos agentes, cada uno con sus instrucciones en hub/skills: luthier.md (modelos) y potencial.md (avisos). La pantalla (`upgrade` en ranking.js) decide cuáles valen la pena.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter

from . import db, deal, fichas, ranker, scoring, vara

KEY = "_mejoras"  # vive junto a las fichas, así también viaja al celular
BATCH = 100
PER_PASS = 400
FEW = 10  # menos que esto espera a que se junten más, salvo que haya una que prometa
GOOD = 60
MIN_FIT = 5.0  # calce mínimo: no se estudia lo que no te sirve
VERSION = 2  # desde la 2 mandan las pastillas y los pocos cambios: lo estudiado antes se repite
LEVELS = (4.0, 8.0)  # de fábrica: bajo esto la base no lo merece, sobre esto ya viene lista

_NUM = r"\s*(\d+(?:[.,]\d+)?)\s*"
_LINE = re.compile(rf"^\W*(\d+)\s*\|{_NUM}\|{_NUM}\|{_NUM}\|\s*([0-3])\s*\|\s*\$?\s*([\d.]+)\s*\|\s*([123])\s*\|\s*(.+?)\s*$")


def table() -> dict[str, dict]:
    return (db.get_fichas([KEY]).get(KEY) or {}).get("modelos") or {}


def read(text: str, n: int) -> dict[int, dict]:
    """Lo que se pudo leer: {posición: {base, hoy, queda, cambios, costo, seguro, que}}. Lo que no mejora nada queda anotado sin `que`, para no volver a preguntarlo."""
    out: dict[int, dict] = {}
    for line in text.splitlines():
        if not (m := _LINE.match(line)) or int(m[1]) >= n:
            continue
        base, now, then = (float(m[k].replace(",", ".")) for k in (2, 3, 4))
        cost, what = int(m[6].replace(".", "") or 0), re.sub(r"[<>|]+", " ", m[8]).strip(" .")[:160]
        if max(base, now, then) > 10 or cost > 3_000_000:
            continue
        useful = then > now and cost >= 10_000 and not re.fullmatch(r"(?:nada|ninguna|no aplica|-)\W*", what, re.I)
        out.setdefault(int(m[1]), {"base": base, "hoy": now, "queda": min(then, base + 1), "cambios": max(1, int(m[5])), "costo": cost, "seguro": int(m[7]), **({"que": what} if useful else {})})
    return out


_CLP = r"\s*\$?\s*([\d.]+)\s*"
_AD = re.compile(rf"^\W*(\d+)\s*\|\s*([^|]+?)\s*\|\s*([AFX])\s*\|{_NUM}\|{_NUM}\|{_CLP}\|\s*([^|]+?)\s*\|{_NUM}\|{_CLP}\|{_NUM}\|{_CLP}\|\s*(.+?)\s*$", re.I)
# Una marca de primera ya puesta: aunque el agente se equivoque, nunca se recomienda cambiarla. «Duncan Designed» es la línea barata que viene de fábrica.
_GOOD = re.compile(r"duncan(?!\s+designed)|dimarzio|\bemg\b(?![\s-]*hz)|fishman|fluence|bare\s*knuckle|\bbkp\b|lundgren|tonerider|lollar|suhr|\bibz\b", re.I)
_BRIDGE = re.compile(r"floyd|puente|tr[eé]molo|bridge|evertune|sustainiac|\bbloque\b", re.I)
_NOTHING = re.compile(r"(?:nada|ninguna|ninguno|no aplica|-)\W*", re.I)
USED = 200_000  # lo que cuesta un juego de pastillas usado, dicho por el comprador
FINE = 7.5  # pastillas de esta nota para arriba no se cambian
AD_BATCH, MIN_SCORE = 25, 50


def checked() -> dict[str, dict]:
    return (db.get_fichas([KEY]).get(KEY) or {}).get("avisos") or {}


def _sign(row: dict) -> str:
    """Huella de lo que dice el aviso: si lo editan o lo corriges con una nota, se revisa de nuevo."""
    said = [row.get("title"), row.get("description"), (row.get("ai") or {}).get("confirmado"), 2]
    return hashlib.sha256(json.dumps(said, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]


def read_ads(text: str, n: int) -> dict[int, dict]:
    """Lo que trae cada guitarra y qué ponerle. Queda anotado también cuando no hay nada que cambiar (sin `que`)."""
    out: dict[int, dict] = {}
    for line in text.splitlines():
        if not (m := _AD.match(line)) or int(m[1]) >= n:
            continue
        clean = lambda x: re.sub(r"[<>|]+", " ", x).strip(" .")[:120]
        has, source, note, then = clean(m[2]), m[3].upper(), *(float(m[k].replace(",", ".")) for k in (4, 5))
        money = lambda x: int(x.replace(".", "") or 0)
        cost, what, extra = money(m[6]), clean(m[7]), clean(m[12])
        big = bool(_BRIDGE.search(extra))  # aunque el agente insista, el puente no se toca: esa etapa no se muestra
        steps = [[float(m[8].replace(",", ".")), money(m[9])], [float(m[10].replace(",", ".")), money(m[11])]]
        ok = source != "X" and note < FINE and not _GOOD.search(has) and then <= 10 and 10_000 <= cost <= 3_000_000 and not _NOTHING.fullmatch(what)
        out.setdefault(int(m[1]), {"trae": has, "fuente": source, "nota": note, **({"queda": then, "costo": cost, "que": what, "etapas": steps, "extra": "" if big or _NOTHING.fullmatch(extra) else extra} if ok else {})})
    return out


def of(row: dict, entry: dict | None, ad: dict | None, niv: float | None) -> dict | None:
    """Lo que se guarda en el aviso: qué trae hoy, qué ponerle y en qué nivel queda. Solo si ya se leyó el aviso tal como está ahora."""
    if not entry or not niv or not ad or not ad.get("que") or ad.get("h") != _sign(row):
        return None
    then = round(min(10.0, entry["base"] + 1, ad["queda"]), 1)
    less = max(0, ad["costo"] - USED)  # las pastillas se compran usadas: lo leído con precio de nuevas baja en todas las etapas
    steps, last = [], (then, ad["costo"] - less)
    for (level, cost), room in zip(ad.get("etapas") or [], (1.5, 2)):  # cada etapa incluye la anterior: ni baja el nivel ni cuesta menos
        last = round(max(last[0], min(10.0, entry["base"] + room, level)), 1), max(last[1], cost - less)
        steps.append({"queda": last[0], "costo": last[1]})
    return {"base": entry["base"], "queda": then, "costo": ad["costo"] - less, "seguro": entry["seguro"], "que": ad["que"], "trae": ad["trae"], "etapas": steps, "extra": ad.get("extra") or ""} if then > niv else None


def _level(group: list[dict]) -> float:
    p = {**group[0]["ai"]["parts"], **(group[0]["ai"].get("level") or {})}
    return p["niv"]


def pending(settings: dict) -> list[tuple[str, list[dict], dict | None]]:
    """Modelos publicados que te sirven, que te alcanzan y que nadie ha estudiado. Primero los más prometedores."""
    from . import jobs
    key_of, sheets, _, _, _, rows = jobs._market()
    known, reach = table(), deal.limit(settings)
    groups: dict[str, list[dict]] = {}
    for l in rows:
        ai = l.get("ai") or {}
        p = {**(ai.get("parts") or {}), **(ai.get("level") or {})}
        if (k := key_of.get(l["id"])) and p and not l.get("hidden") and not (l.get("attributes") or {}).get("Vendido") \
                and (p.get("cal") or 0) >= MIN_FIT and LEVELS[0] <= (p.get("niv") or 0) <= LEVELS[1] \
                and scoring.FAKE_PRICE <= (l.get("price") or 0) and (not reach or l["price"] <= reach):
            groups.setdefault(k, []).append(l)
    out = []
    for k, group in groups.items():
        entry, sheet = known.get(k), sheets.get(k)
        if entry and entry.get("v") == VERSION and str(entry.get("at") or "") >= ranker.redo_since() and (entry.get("f") or not (sheet or {}).get("ok")) or _missed.get(k, 0) > 1:
            continue
        out.append((k, group, sheet))
    return sorted(out, key=lambda x: (-max(scoring.raw(l) for l in x[1]), x[0]))


def unread(settings: dict) -> list[tuple[dict, dict, dict | None]]:
    """Avisos de modelos con buena base que podrían dar el salto y que nadie ha leído buscando sus pastillas: (aviso, modelo, ficha)."""
    from . import jobs
    key_of, sheets, _, _, _, rows = jobs._market()
    known, read_, reach, out = table(), checked(), deal.limit(settings), []
    for l in rows:
        entry, ai = known.get(key_of.get(l["id"]) or ""), l.get("ai") or {}
        if entry and entry["base"] >= 7 and ai.get("parts") and scoring.raw(l) >= MIN_SCORE and not l.get("hidden") and not (l.get("attributes") or {}).get("Vendido") \
                and scoring.FAKE_PRICE <= (l.get("price") or 0) and (not reach or l["price"] <= reach) and _level([l]) <= LEVELS[1] \
                and ((read_.get(l["id"]) or {}).get("h") != _sign(l) or str(read_[l["id"]].get("at") or "") < ranker.redo_since()) and _missed.get(l["id"], 0) < 2:
            out.append((l, entry, sheets.get(key_of[l["id"]])))
    return sorted(out, key=lambda x: (-scoring.raw(x[0]), x[0]["id"]))


def _tell(row: dict, entry: dict, sheet: dict | None) -> str:
    ai, seen = row["ai"], row.get("seen") or {}
    flat = lambda x, n: re.sub(r"[|\s]+", " ", str(x or "")).strip()[:n]
    facts = [flat(ai.get("std_name") or row["title"], 80), f"hoy {_level([row])}, base {entry['base']}", f"cuerdas {seen['cuerdas']}" if seen.get("cuerdas") else "",
             f"en las fotos: {flat(seen['pastillas'], 90)}" if seen.get("pastillas") else "", f"ficha del modelo: {flat(sheet['pastillas'], 200)}" if (sheet or {}).get("pastillas") else "",
             f"el comprador confirma: {flat(ai['confirmado'], 200)}" if ai.get("confirmado") else ""]
    return "; ".join(x for x in facts if x) + f"; AVISO: {flat(row['title'], 100)}. {flat(row.get('description'), 1500)}"


def due(settings: dict, todo: list | None = None) -> bool:
    if todo is None and (ads := unread(settings)) and (len(ads) >= 5 or scoring.raw(ads[0][0]) >= GOOD):
        return True
    todo = pending(settings) if todo is None else todo
    known = table()
    return len(todo) >= FEW or any(k not in known and max(scoring.raw(l) for l in g) >= GOOD for k, g, _ in todo)


_missed: Counter = Counter()  # modelos que la IA dejó sin responder: no se insiste con ellos en cada pasada
_saving = threading.Lock()


def run(log, limit: int = PER_PASS) -> int:
    """Estudia los modelos que falten y después lee los avisos de los que prometen."""
    n = _study(log, limit) + _read_ads(log)
    if n:
        from . import jobs
        jobs.recompute()
    return n


def _read_ads(log) -> int:
    from . import equipo, jobs
    settings, count = db.get_settings(), [0]
    if not (todo := unread(settings)):
        return 0
    log(f"Analista de potencial: leyendo qué trae hoy y hasta dónde puede llegar cada una de {len(todo)} guitarras…")
    jobs.progress(0, len(todo), "Analizando potencial")

    def batch(part: list[tuple[dict, dict, dict | None]]) -> None:
        text = f"Dólar de hoy: {round(fichas.dollar())} pesos chilenos.\n\nAVISOS\n" + "\n".join(f"{i}|{_tell(*x)}" for i, x in enumerate(part))
        res = ranker._call(text, model=settings.get("final_model") or "gemini-4-neon-high", system=ranker.skill("potencial"), timeout=480, thinking=True, task="potencial")
        got, fresh = read_ads(str(res.get("result") or ""), len(part)), {}
        for i, (l, _, _) in enumerate(part):
            if i in got:
                fresh[l["id"]] = {**got[i], "h": _sign(l), "at": db.now()}
            else:
                _missed[l["id"]] += 1
        with _saving:
            db.merge_ficha(KEY, {"avisos": {**checked(), **fresh}})
            count[0] += len(fresh)
            jobs.progress(count[0], len(todo), "Analizando potencial")

    ranker.parallel(equipo.guarded(batch, log, "Analista de potencial"), [todo[i:i + AD_BATCH] for i in range(0, len(todo), AD_BATCH)], 3)
    log(f"  {count[0]} avisos revisados.")
    return count[0]


def _study(log, limit: int) -> int:
    """Estudia los modelos que falten. Devuelve cuántos quedaron listos."""
    from . import equipo, jobs
    settings = db.get_settings()
    todo = pending(settings)
    if not due(settings, todo):
        return 0
    todo, count = todo[:limit], [0]
    log(f"Luthier: {len(todo)} modelos por estudiar, qué mejorarles y cómo quedarían…")
    jobs.progress(0, len(todo), "Buscando upgradeables")

    def batch(part: list[tuple[str, list[dict], dict | None]]) -> None:
        text = f"Dólar de hoy: {round(fichas.dollar())} pesos chilenos.\n\nMODELOS\n" + "\n".join(f"{i}|{vara.describe(g, s)}, hoy {_level(g)}" for i, (_, g, s) in enumerate(part))
        res = ranker._call(text, model=settings.get("final_model") or "gemini-4-neon-high", system=ranker.skill("luthier"), timeout=480, thinking=True, task="mejoras")
        got, by, fresh = read(str(res.get("result") or ""), len(part)), ranker.current_provider_label() or "IA", {}
        for i, (key, _, sheet) in enumerate(part):
            if i in got:
                fresh[key] = {**got[i], "v": VERSION, "por": by, "at": db.now(), **({"f": 1} if (sheet or {}).get("ok") else {})}
            else:
                _missed[key] += 1
        with _saving:
            db.merge_ficha(KEY, {"modelos": {**table(), **fresh}})
            count[0] += len(fresh)
            jobs.progress(count[0], len(todo), "Buscando upgradeables")

    ranker.parallel(equipo.guarded(batch, log, "Luthier"), [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)], 3)
    log(f"  {count[0]} modelos estudiados.")
    return count[0]
