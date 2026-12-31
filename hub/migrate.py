"""Arreglos de datos que se hacen una sola vez, al abrir una versión nueva. No gastan cuota.

Trabaja con la conexión que recibe: corre mientras la base se está abriendo.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections import Counter

from . import model_cache, revision, scoring, vara


def _old_key(brand: str, model: str) -> str | None:
    """La clave como se calculaba antes, para saber a qué ficha apuntaba cada aviso."""
    flat = "".join(c for c in unicodedata.normalize("NFKD", f"{brand} {model}".lower()) if not unicodedata.combining(c))
    first, *words = re.findall(r"[a-z0-9]+", re.sub(r"(?<=[a-z])[\s-]+(?=\d{2,})", "", flat)) or [""]
    codes = sorted(w for w in words if re.search(r"\d{2,}", w) and not re.fullmatch(r"(?:19|20)\d\d", w))
    return " ".join([first, *(codes[:1] + [w for w in ("genesis",) if w in words] if codes else sorted(set(words)))]) or None


def _loads(raw, default):
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def _merged(a: dict, b: dict) -> dict:
    """Dos fichas de la misma guitarra: manda la que se pudo comprobar, después la que tiene precios, después la más nueva."""
    best, other = sorted((a, b), key=lambda f: (f.get("ok") is True, bool(f.get("precios_at")), f.get("at") or ""), reverse=True)
    return {**{k: v for k, v in other.items() if other.get("ok") is True and v is not None}, **{k: v for k, v in best.items() if v is not None}, "at": best.get("at")}


def rekey(c: sqlite3.Connection) -> dict[str, str]:
    """Pasa fichas, biblioteca de modelos, avisos y permutas a la forma actual de nombrar un modelo (scoring.build_key),
    para no volver a investigar lo que ya se investigó. Devuelve {clave antigua: clave nueva}."""
    names: dict[str, Counter] = {}
    rows = [(r["id"], ai) for r in c.execute("SELECT id, ai FROM listings WHERE ai IS NOT NULL").fetchall() if isinstance(ai := _loads(r["ai"], None), dict)]
    models = [dict(r) for r in c.execute("SELECT * FROM models").fetchall()]
    for brand, model, key in [*((ai.get("brand"), ai.get("model"), ai.get("key")) for _, ai in rows), *((m["brand"], m["model"], m["key"]) for m in models)]:
        if brand and model and (new := scoring.build_key(brand, model)):
            for old in {key, _old_key(str(brand), str(model))} - {None}:
                names.setdefault(old, Counter())[new] += 1

    def renamed(old: str, sheet: dict | None = None) -> str:
        if " @" in old:  # la versión de otro país conserva su apellido
            base, _, version = old.partition(" @")
            return f"{renamed(base)} @{version}"
        first, _, rest = old.partition(" ")
        own = None
        if (sheet or {}).get("ok") and sheet.get("nombre"):
            maker = scoring.canonical_brand(None, str(sheet["nombre"])) or first
            own = scoring.build_key(maker, str(sheet["nombre"]))
        if not (found := names.get(old)):
            return scoring.build_key(first, rest) or old
        usual = found.most_common(1)[0][0]
        # Si una clave antigua juntaba dos guitarras distintas, la ficha se queda con la que describe.
        return own if own and (own in found or own.split(" ")[0] != usual.split(" ")[0]) else usual

    moved: dict[str, str] = {}
    sheets: dict[str, dict] = {}
    for r in c.execute("SELECT key, data, at FROM fichas").fetchall():
        data = {**_loads(r["data"], {}), "at": r["at"]}
        new = r["key"] if r["key"].startswith("_") else renamed(r["key"], data)
        moved[r["key"]] = new
        sheets[new] = _merged(sheets[new], data) if new in sheets else data
    c.execute("DELETE FROM fichas")
    c.executemany("INSERT INTO fichas(key, data, at) VALUES (?,?,?)",
                  [(k, json.dumps({x: v for x, v in f.items() if x != "at"}, ensure_ascii=False), f["at"]) for k, f in sheets.items()])

    # La biblioteca se rehace sola con los avisos: solo hay que conservar tus preferencias y el contador.
    kept: dict[str, dict] = {}
    for m in models:
        new = moved.get(m["key"]) or renamed(m["key"])
        moved.setdefault(m["key"], new)
        cur = kept.get(new)
        likes = abs(m.get("user_nota") or 0) > 0 or m.get("user_discard")
        base = m if cur is None or (m.get("verified") or 0, m.get("sample_count") or 0) > (cur.get("verified") or 0, cur.get("sample_count") or 0) else cur
        prefs = m if likes or cur is None else cur
        kept[new] = {**base, "key": new, "hits": (m.get("hits") or 0) + ((cur or {}).get("hits") or 0),
                     **{k: prefs.get(k) for k in ("user_nota", "user_reason", "user_discard")}}
    c.execute("DELETE FROM models")
    for m in kept.values():
        c.execute(f"INSERT INTO models({','.join(m)}) VALUES ({','.join(':' + k for k in m)})", m)

    if judged := (sheets.get(vara.KEY) or {}).get("modelos"):  # lo que ya juzgó la vara vale también con el nombre nuevo: no se paga de nuevo
        data = {**sheets[vara.KEY], "modelos": {**{moved.get(k, k): v for k, v in judged.items()}, **judged}}
        c.execute("UPDATE fichas SET data=? WHERE key=?", (json.dumps({x: v for x, v in data.items() if x != "at"}, ensure_ascii=False), vara.KEY))

    for lid, ai in rows:
        if ai.get("key") and moved.get(ai["key"], ai["key"]) != ai["key"]:
            c.execute("UPDATE listings SET ai=? WHERE id=?", (json.dumps({**ai, "key": moved[ai["key"]]}, ensure_ascii=False), lid))
    for r in c.execute("SELECT id, note_thread FROM listings WHERE note_thread LIKE '%\"model:%'").fetchall():
        thread = _loads(r["note_thread"], [])
        for e in thread:
            if isinstance(e, dict) and str(e.get("auto_from") or "").startswith("model:"):
                e["auto_from"] = "model:" + moved.get(e["auto_from"][6:], e["auto_from"][6:])
        c.execute("UPDATE listings SET note_thread=? WHERE id=?", (json.dumps(thread, ensure_ascii=False), r["id"]))
    for r in c.execute("SELECT id, data FROM trades").fetchall():
        data = _loads(r["data"], {})
        for card in (data.get("cards") or {}).values():
            if isinstance(card, dict) and card.get("key"):
                card["key"] = moved.get(card["key"]) or renamed(card["key"])
        c.execute("UPDATE trades SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), r["id"]))
    if own := c.execute("SELECT value FROM settings WHERE key='my_guitars'").fetchone():
        guitars = _loads(own["value"], None)
        for g in guitars or []:
            if isinstance(g, dict) and g.get("key"):
                g["key"] = moved.get(g["key"], g["key"])
        c.execute("UPDATE settings SET value=? WHERE key='my_guitars'", (json.dumps(guitars),))
    return moved


def unnamed(c: sqlite3.Connection) -> None:
    """«null», «por confirmar» o «desconocido» guardados como marca, modelo o país: se borran, porque no son un nombre."""
    for r in c.execute("SELECT id, ai FROM listings WHERE ai IS NOT NULL").fetchall():
        ai = _loads(r["ai"], None)
        if isinstance(ai, dict) and (bad := [k for k in ("brand", "model", "origin") if ai.get(k) and not scoring.named(ai[k])]):
            gone = [*bad, *(["key"] if ai.get("key") and bad != ["origin"] else [])]
            c.execute("UPDATE listings SET ai=? WHERE id=?", (json.dumps({**ai, **dict.fromkeys(gone)}, ensure_ascii=False), r["id"]))


# La IA describió otra cosa, o dijo que no era eléctrica, y aun así la puntuó como guitarra. Ahora responde aparte qué se vende.
_NOT_ELECTRIC = re.compile(r"\bno (?:es )?(?:una )?(?:guitarra )?el[eé]ctrica\b|(?<!semi)(?<!semi-)(?<!semi )ac[uú]stica\b|\bmandolina\b|\bbajo de \d\b|\bes (?:un )?(?:amplificador|bajo)\b|\bamplificador (?:combo|solo)\b", re.I)


def tidy(c: sqlite3.Connection) -> int:
    """Avisos puntuados copiando textos de otro del mismo modelo, o anotados con un modelo que no calza: se limpian o se releen una vez."""
    n = 0
    models = {r["key"]: dict(r) for r in c.execute("SELECT key, brand, std_name, model, base_clp FROM models").fetchall()}
    sheets = {r["key"]: _loads(r["data"], {}) for r in c.execute("SELECT key, data FROM fichas").fetchall()}
    for r in c.execute("SELECT id, source, title, description, notes, price, seen, ai, ai_stale FROM listings WHERE ai IS NOT NULL").fetchall():
        ai = _loads(r["ai"], None)
        if not isinstance(ai, dict):
            continue
        if not ai.get("verified"):  # el rol lo pone ahora la vara
            was = json.dumps(ai)
            revision.drop_role_talk(ai)
            if json.dumps(ai) != was:
                c.execute("UPDATE listings SET ai=? WHERE id=?", (json.dumps(ai, ensure_ascii=False), r["id"]))
        row = {**dict(r), "ai": ai}
        other = bool(_NOT_ELECTRIC.search(str(ai.get("headline") or "")))
        if ai.get("dijo_no_guitarra") and ai.get("model") and not other:  # antes «no es guitarra» también se usaba para decir que no calzaba
            ai.pop("dijo_no_guitarra")
            c.execute("UPDATE listings SET ai=? WHERE id=?", (json.dumps(ai, ensure_ascii=False), r["id"]))
        wrong = revision.doubt(row) is not None or other and not (ai.get("verified") or ai.get("mirada")) and ai.get("verdict") != "no_es_guitarra"
        if ai.get("from_cache"):
            entry = models.get(scoring.model_key(ai) or "") or {}
            name = str(ai.get("std_name") or entry.get("std_name") or f"{ai.get('brand') or ''} {ai.get('model') or ''}")
            wrong |= not model_cache.is_model({**dict(r), "description": None}, {"std_name": name, "model": ai.get("model"), "base_clp": entry.get("base_clp") or (ai.get("parts") or {}).get("base")})
            c.execute("UPDATE listings SET ai=? WHERE id=?", (json.dumps({**ai, **model_cache.known_text(name)}, ensure_ascii=False), r["id"]))
        seen, made = _loads(r["seen"], None) or {}, sheets.get(scoring.model_key(ai) or "") or {}
        if seen.get("cuerdas") and not seen.get("por_ti") and made.get("ok") and made.get("cuerdas") not in (None, seen["cuerdas"]):  # un conteo que contradice a la ficha del modelo
            left = {**ai, **({"seen": {k: v for k, v in ai["seen"].items() if k != "cuerdas"}} if isinstance(ai.get("seen"), dict) else {})}
            c.execute("UPDATE listings SET seen=?, ai=? WHERE id=?", (json.dumps({k: v for k, v in seen.items() if k != "cuerdas"}, ensure_ascii=False), json.dumps(left, ensure_ascii=False), r["id"]))
        if wrong and not r["ai_stale"]:
            c.execute("UPDATE listings SET ai_stale=1 WHERE id=?", (r["id"],))
            n += 1
    return n


def run(c: sqlite3.Connection) -> None:
    unnamed(c)
    rekey(c)
    tidy(c)
    # El formulario de Ajustes dejó guardado el antiguo valor de fábrica: con lotes más grandes se repite menos el perfil.
    c.execute("DELETE FROM settings WHERE key='batch_size' AND value='12'")
