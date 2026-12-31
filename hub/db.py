"""Persistencia en SQLite (stdlib). Un único archivo: hub-data/hub.db."""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from . import cloud_store, config, revision
from .config import DATA_DIR, DB_PATH, DEFAULT_SEARCHES, DEFAULT_SETTINGS
from .photos import best
from .relevance import GUITAR, HARDWARE, OTHER, classify

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA_REV = "2026-12-31-v8"
PHONE_TRADES = 100_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    id            TEXT PRIMARY KEY,           -- "<source>:<external_id>"
    source        TEXT NOT NULL,              -- facebook | mercadolibre
    external_id   TEXT NOT NULL,
    url           TEXT NOT NULL,
    title         TEXT NOT NULL,
    price         INTEGER,
    currency      TEXT DEFAULT 'CLP',
    location      TEXT,
    description   TEXT,
    photos        TEXT DEFAULT '[]',          -- JSON list[str]
    attributes    TEXT DEFAULT '{}',          -- JSON dict (estado, marca, modelo...)
    seller        TEXT,
    posted_at     TEXT,
    queries       TEXT DEFAULT '[]',          -- búsquedas que lo encontraron
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    price_history TEXT DEFAULT '[]',          -- JSON [{at, price}]
    has_detail    INTEGER DEFAULT 0,
    favorite      INTEGER DEFAULT 0,
    hidden        INTEGER DEFAULT 0,
    notes         TEXT DEFAULT '',
    note_thread   TEXT DEFAULT '[]',          -- JSON [{id, role, text, at, ...}] foro de notas y respuestas IA
    ai            TEXT,                       -- JSON con el análisis de Claude
    ai_score      REAL,
    ai_stale      INTEGER DEFAULT 1,          -- 1 = falta (re)analizar
    ranked_at     TEXT
);
CREATE INDEX IF NOT EXISTS ix_listings_score ON listings(ai_score DESC);
CREATE INDEX IF NOT EXISTS ix_listings_seen ON listings(first_seen DESC);

CREATE TABLE IF NOT EXISTS fichas (
    key  TEXT PRIMARY KEY,                    -- modelo (scoring.model_key)
    data TEXT NOT NULL,                       -- JSON con especificaciones, precios y fuentes
    at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS searches (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    query      TEXT NOT NULL,
    sources    TEXT NOT NULL DEFAULT '["facebook","mercadolibre"]',
    min_price  INTEGER,                    -- en desuso: se guarda todo y el precio se filtra en pantalla
    max_price  INTEGER,                    -- en desuso
    enabled    INTEGER DEFAULT 1,
    last_run   TEXT,
    last_result TEXT
);

CREATE TABLE IF NOT EXISTS sync_seen (
    id   TEXT PRIMARY KEY,                    -- aviso recibido del PC
    hash TEXT NOT NULL                        -- huella de lo recibido: el PC solo vuelve a subir lo que cambió
);
CREATE TABLE IF NOT EXISTS marks (             -- cuándo cambiaste cada cosa y qué borraste: al sincronizar gana lo más nuevo (cambios.py)
    key  TEXT PRIMARY KEY,
    at   TEXT NOT NULL,
    gone INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ai_usage (          -- consultas y tokens por día y agente
    day TEXT, task TEXT, provider TEXT, calls INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
    PRIMARY KEY (day, task, provider)
);
CREATE TABLE IF NOT EXISTS deep_log (          -- análisis a fondo hechos por el piloto automático
    id TEXT, day TEXT, at TEXT
);
CREATE TABLE IF NOT EXISTS radar_history (
    tag     TEXT PRIMARY KEY,                 -- versión del listado que ya tiene algún celular
    digests BLOB NOT NULL,                    -- huellas de 8 bytes por aviso, para enviar solo lo que cambió
    at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    data TEXT NOT NULL,                       -- JSON: conversación, cartas y resolución
    at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS models (
    key          TEXT PRIMARY KEY,
    std_name     TEXT NOT NULL,
    brand        TEXT,
    model        TEXT,
    origin       TEXT,
    cal          REAL,
    niv          REAL,
    base_clp     INTEGER,
    tope         REAL,
    headline     TEXT,
    pros         TEXT DEFAULT '[]',
    cons         TEXT DEFAULT '[]',
    user_nota    REAL DEFAULT 0,
    user_reason  TEXT DEFAULT '',
    user_discard INTEGER DEFAULT 0,
    sample_count INTEGER DEFAULT 0,
    verified     INTEGER DEFAULT 0,
    hits         INTEGER DEFAULT 0,
    profile_hash TEXT,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS photo_blobs (
    key        TEXT PRIMARY KEY,
    ctype      TEXT NOT NULL,
    data       BLOB NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_models_std ON models(std_name);
CREATE INDEX IF NOT EXISTS ix_listings_source_seen ON listings(source, last_seen);
CREATE INDEX IF NOT EXISTS ix_listings_stale ON listings(ai_stale, hidden);

"""

# ¿Es una guitarra eléctrica? Manda lo que marcó el usuario; luego Claude; luego el filtro local.
IS_GUITAR = """COALESCE(kind_user, CASE WHEN json_extract(ai, '$.verdict')='no_es_guitarra'
               THEN 'otro' ELSE kind END)='guitarra'"""

IS_HARDWARE = "COALESCE(kind_user, kind)='hardware'"  # Floyds y pastillas: van en su pestaña, sin nota

LOCAL_SOURCES = ("facebook", "mercadolibre", "permuta")
IS_LOCAL = "source IN ('facebook','mercadolibre','permuta')"
IS_INTERNATIONAL = "source NOT IN ('facebook','mercadolibre','permuta')"


def is_local_source(source: str | None) -> bool:
    return (source or "") in LOCAL_SOURCES


def _scope_sql(scope: str | None) -> str | None:
    if scope == "local":
        return IS_LOCAL
    if scope in ("international", "import"):
        return IS_INTERNATIONAL
    return None


NOT_SOLD = "json_extract(attributes, '$.Vendido') IS NULL"
DROPPED = "source<>'permuta' AND price >= 10000 AND COALESCE(json_extract(ai, '$.verdict'), '') <> 'sospechosa' AND json_array_length(price_history)>1 AND json_extract(price_history, '$[#-2].price') >= 10000 AND price < json_extract(price_history, '$[#-2].price')"

JSON_FIELDS = ("photos", "attributes", "queries", "price_history", "ai", "seen", "cover", "note_thread")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_revision = 0
_boot_tag = secrets.token_hex(4)


def bump_revision() -> None:
    global _revision
    _revision += 1


def data_revision() -> str:
    """Identificador O(1) del estado de la BD para ETag / 304 Not Modified sin consultas extra."""
    c = conn()
    return f"{_boot_tag}-{id(c) & 0xFFFF:x}-{_revision}-{c.total_changes}"


def radar_digests(tag: str) -> bytes | None:
    with _lock:
        row = conn().execute("SELECT digests FROM radar_history WHERE tag=?", (tag,)).fetchone()
    return bytes(row[0]) if row else None


def save_radar_digests(tag: str, digests: bytes, revision: str, keep: int = 16) -> str | None:
    """Guarda las huellas sin contar como cambio de datos. Devuelve la revisión vigente, o None si algo cambió entremedio."""
    with _lock:
        c = conn()
        same = data_revision() == revision
        c.execute("INSERT OR REPLACE INTO radar_history VALUES(?,?,?)", (tag, digests, now()))
        c.execute("DELETE FROM radar_history WHERE rowid NOT IN (SELECT rowid FROM radar_history ORDER BY rowid DESC LIMIT ?)", (keep,))
        c.commit()
        cloud_store.schedule_save()
        return data_revision() if same else None


def _commit(c: sqlite3.Connection | None = None) -> None:
    (c or conn()).commit()
    bump_revision()
    cloud_store.schedule_save()


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        with _lock:
            if _conn is None:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                if not DB_PATH.exists() or cloud_store.enabled():
                    cloud_store.restore_if_configured(DB_PATH)
                c = sqlite3.connect(DB_PATH, check_same_thread=False)
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA journal_mode=WAL")
                c.executescript(SCHEMA)
                _migrate(c)
                if not c.execute("SELECT 1 FROM searches LIMIT 1").fetchone():
                    for s in DEFAULT_SEARCHES:
                        c.execute(
                            "INSERT INTO searches(query, sources) VALUES (?,?)",
                            (s["query"], json.dumps(s["sources"])),
                        )
                c.commit()
                _conn = c
    return _conn


def _migrate(c: sqlite3.Connection) -> None:
    cols = {r["name"] for r in c.execute("PRAGMA table_info(listings)")}
    for col in ("kind", "kind_user", "stage", "seen", "cover", "note_thread", "gate", "hidden_why"):  # hidden_why: por qué lo descartaste; cover: portada (JSON); seen: observador (JSON); note_thread: foro de notas (JSON); gate: portero
        if col not in cols:
            default = " DEFAULT '[]'" if col == "note_thread" else ""
            c.execute(f"ALTER TABLE listings ADD COLUMN {col} TEXT{default}")
    # Migra notas planas existentes al formato de hilo del foro sin perder nada.
    legacy = c.execute(
        "SELECT id, notes, ranked_at, first_seen FROM listings "
        "WHERE TRIM(COALESCE(notes, '')) != '' AND (note_thread IS NULL OR note_thread = '' OR note_thread = '[]')"
    ).fetchall()
    if legacy:
        c.executemany(
            "UPDATE listings SET note_thread=? WHERE id=?",
            [
                (
                    json.dumps(
                        [{
                            "id": f"n_{secrets.token_hex(4)}",
                            "role": "user",
                            "text": str(r["notes"]).strip(),
                            "at": r["ranked_at"] or r["first_seen"] or now(),
                        }],
                        ensure_ascii=False,
                    ),
                    r["id"],
                )
                for r in legacy
            ],
        )
        c.commit()
    rev_row = c.execute("SELECT value FROM settings WHERE key='_schema_rev'").fetchone()
    if rev_row and rev_row["value"] == json.dumps(SCHEMA_REV):
        return
    # Se recalcula al cambiar versión de reglas/migración para no reescribir miles de filas en cada inicio.
    # Cuando el portero solo distinguía guitarras, a un Floyd o unas pastillas les decía que no: que las mire de nuevo.
    c.executemany("UPDATE listings SET gate=NULL WHERE id=?",
                  [(r["id"],) for r in c.execute("SELECT id, title, description FROM listings WHERE gate='no'").fetchall() if classify(r["title"], r["description"]) == HARDWARE])
    c.executemany("UPDATE listings SET kind=? WHERE id=?",
                  [(kind_of(r["title"], r["description"], r["gate"]), r["id"])
                   for r in c.execute("SELECT id, title, description, gate FROM listings").fetchall()])
    for r in c.execute("SELECT id, photos, has_detail, ai FROM listings").fetchall():
        old = json.loads(r["photos"] or "[]")
        new = best(old)
        if new != old:
            c.execute("UPDATE listings SET photos=? WHERE id=?", (json.dumps(new), r["id"]))
        # Lo «verificado» mirando solo miniaturas no vale: se verifica de nuevo con las fotos grandes.
        ai = json.loads(r["ai"]) if r["ai"] else {}
        if ai.get("verified") and "seen" not in ai and (not r["has_detail"] or new != old or len(old) < 2):
            for k in ("verified", "analysis", "n_photos"):
                ai.pop(k, None)
            c.execute("UPDATE listings SET ai=? WHERE id=?", (json.dumps(ai, ensure_ascii=False), r["id"]))
    # Reverb es mundial: avisos antiguos sin país guardado no deben decir «EE. UU.» por defecto.
    c.execute(
        "UPDATE listings SET location='Reverb · Internacional' "
        "WHERE source='reverb' AND location='Reverb · EE. UU.' "
        "AND json_extract(attributes, '$.\"País vendedor\"') IS NULL"
    )
    from . import migrate
    migrate.run(c)
    c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('_schema_rev', ?)", (json.dumps(SCHEMA_REV),))


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for f in JSON_FIELDS:
        if f in d and isinstance(d[f], str):
            try:
                d[f] = json.loads(d[f])
            except json.JSONDecodeError:
                d[f] = None
    for f in ("favorite", "hidden", "has_detail", "ai_stale", "enabled"):
        if f in d and d[f] is not None:
            d[f] = bool(d[f])
    cover = (d.get("cover") or {}).get("url") if isinstance(d.get("cover"), dict) else None
    if cover and isinstance(d.get("photos"), list) and cover in d["photos"]:  # la portada que eligió el fotógrafo va primero en todas partes
        d["photos"] = [cover] + [u for u in d["photos"] if u != cover]
    if "sources" in d and isinstance(d["sources"], str):
        d["sources"] = json.loads(d["sources"])
    if "last_result" in d and isinstance(d["last_result"], str):
        d["last_result"] = json.loads(d["last_result"])
    if "note_thread" in d:
        d["note_thread"] = get_note_thread(d)
    if "title" in d and "source" in d:
        from . import scoring

        d["brand"] = scoring.canonical_brand((d.get("ai") or {}).get("brand"), d.get("title") or "")
    return d


# ---------------------------------------------------------------- settings
def get_settings() -> dict[str, Any]:
    from .config import LEGACY_MODEL_MAP
    with _lock:
        rows = conn().execute("SELECT key, value FROM settings").fetchall()
    out = dict(DEFAULT_SETTINGS)
    out.update({r["key"]: json.loads(r["value"]) for r in rows if r["key"] in DEFAULT_SETTINGS})
    # Migrar en memoria los nombres antiguos (haiku/sonnet/opus) hacia modelos Google Antigravity CLI.
    for key in ("quick_model", "observer_model", "research_model", "price_model", "claude_model", "final_model"):
        val = out.get(key)
        if isinstance(val, str) and val in LEGACY_MODEL_MAP:
            out[key] = LEGACY_MODEL_MAP[val]
    if out.get("llm_provider") not in ("google", "google_hybrid", "smart"):
        out["llm_provider"] = "google_hybrid"
    for flag in ("chatgpt_enabled", "claude_enabled", "cloud_ai_bridge", "mobile_refresh_enabled"):
        out[flag] = out.get(flag) is True
    from . import deal
    if deal.offers(out):  # una cosa por trato: la de más valor más tu tope de efectivo
        out["trade_max_clp"] = deal.limit(out)
        out["trade_auto"] = True
    return out


def update_settings(values: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        c = conn()
        for k, v in values.items():
            if k in DEFAULT_SETTINGS:
                c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (k, json.dumps(v)))
        _commit(c)
    return get_settings()


# ---------------------------------------------------------------- lo que cambiaste tú (ver cambios.py)
def mark(*keys: str, gone: bool = False) -> None:
    if keys:
        at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        with _lock:
            c = conn()
            c.executemany("INSERT OR REPLACE INTO marks(key, at, gone) VALUES (?,?,?)", [(k, at, int(gone)) for k in keys])
            _commit(c)


def marks() -> dict[str, list]:
    with _lock:
        return {r["key"]: [r["at"], r["gone"]] for r in conn().execute("SELECT key, at, gone FROM marks")}


def adopt_marks(theirs: dict[str, list]) -> None:
    """Después de aplicar los cambios del otro lado, se anotan sus horas para no volver a aplicarlos."""
    with _lock:
        c = conn()
        c.executemany("INSERT INTO marks(key, at, gone) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET at=excluded.at, gone=excluded.gone WHERE excluded.at>marks.at",
                      [(str(k), str(v[0]), int(bool(v[1]))) for k, v in theirs.items()])
        _commit(c)


# ---------------------------------------------------------------- searches
def list_searches() -> list[dict]:
    with _lock:
        return [_row(r) for r in conn().execute("SELECT * FROM searches ORDER BY id")]


def get_search(sid: int) -> dict | None:
    with _lock:
        return _row(conn().execute("SELECT * FROM searches WHERE id=?", (sid,)).fetchone())


def save_search(data: dict, sid: int | None = None) -> dict:
    fields = dict(
        query=data["query"].strip(),
        sources=json.dumps(data.get("sources") or ["facebook", "mercadolibre"]),
        enabled=1 if data.get("enabled", True) else 0,
    )
    with _lock:
        c = conn()
        if sid is None:
            cur = c.execute(
                "INSERT INTO searches(query, sources, enabled) VALUES (:query,:sources,:enabled)",
                fields,
            )
            sid = cur.lastrowid
        else:
            c.execute(
                # last_run vuelve a NULL si cambió lo que se busca: la próxima pasada será a fondo
                "UPDATE searches SET last_run=CASE WHEN query=:query THEN last_run END, query=:query, sources=:sources, "
                "enabled=:enabled WHERE id=:id",
                {**fields, "id": sid},
            )
        _commit(c)
    return get_search(sid)


def delete_search(sid: int) -> None:
    with _lock:
        c = conn()
        c.execute("DELETE FROM searches WHERE id=?", (sid,))
        _commit(c)


def mark_search_run(sid: int, result: dict) -> None:
    with _lock:
        c = conn()
        c.execute("UPDATE searches SET last_run=?, last_result=? WHERE id=?", (now(), json.dumps(result, ensure_ascii=False), sid))
        _commit(c)


# ---------------------------------------------------------------- fichas
def get_fichas(keys: list[str] | None = None) -> dict[str, dict]:
    with _lock:
        rows = conn().execute("SELECT key, data, at FROM fichas").fetchall()
    return {r["key"]: {**json.loads(r["data"]), "at": r["at"]} for r in rows if keys is None or r["key"] in keys}


def save_ficha(key: str, data: dict) -> None:
    with _lock:
        c = conn()
        c.execute("INSERT OR REPLACE INTO fichas(key, data, at) VALUES (?,?,?)", (key, json.dumps(data, ensure_ascii=False), now()))
        _commit(c)


def merge_ficha(key: str, data: dict) -> None:
    """Especificaciones y precios los traen agentes distintos: cada uno actualiza su parte."""
    with _lock:
        save_ficha(key, {**{k: v for k, v in get_fichas([key]).get(key, {}).items() if k != "at"}, **data})


# ---------------------------------------------------------------- permutas
def get_trade(tid: int | None) -> dict | None:
    with _lock:
        r = conn().execute("SELECT data FROM trades WHERE id=?", (tid,)).fetchone()
    return json.loads(r["data"]) if r else None


def _next_trade(c: sqlite3.Connection) -> int:
    """Los números del celular parten en 100.000 para no chocar con los del PC. El de una permuta borrada no se repite."""
    low, high = (PHONE_TRADES, 10 ** 9) if config.IS_CLOUD else (0, PHONE_TRADES)
    used = c.execute("SELECT id FROM trades UNION SELECT CAST(substr(key, 3) AS INTEGER) FROM marks WHERE key LIKE 't:%' "
                     "UNION SELECT CAST(external_id AS INTEGER) FROM listings WHERE source='permuta'").fetchall()
    return max((r[0] for r in used if low <= r[0] < high), default=low) + 1


def put_trade(tid: int, data: dict, at: str | None = None) -> None:
    """Guarda una permuta que viene del otro lado, con su mismo número."""
    with _lock:
        c = conn()
        c.execute("INSERT OR REPLACE INTO trades(id, data, at) VALUES (?,?,?)", (int(tid), json.dumps(data, ensure_ascii=False), at or now()))
        _commit(c)


def save_trade(tid: int | None, data: dict) -> int:
    with _lock:
        c = conn()
        body = json.dumps({k: v for k, v in data.items() if k != "id"}, ensure_ascii=False)
        if tid is None:
            tid = _next_trade(c)
            c.execute("INSERT INTO trades(id, data, at) VALUES (?,?,?)", (tid, body, now()))
        else:
            c.execute("UPDATE trades SET data=?, at=? WHERE id=?", (body, now(), tid))
        _commit(c)
    return tid


def list_trades() -> list[dict]:
    with _lock:
        rows = conn().execute("SELECT id, data, at FROM trades ORDER BY at DESC").fetchall()
    return [{"id": r["id"], "at": r["at"], **{k: v for k, v in json.loads(r["data"]).items() if k in ("title", "status")}} for r in rows]


def delete_trade(tid: int) -> None:
    with _lock:
        c = conn()
        c.execute("DELETE FROM trades WHERE id=?", (tid,))
        _commit(c)


# ---------------------------------------------------------------- listings
def get_listing(lid: str) -> dict | None:
    with _lock:
        return _row(conn().execute("SELECT * FROM listings WHERE id=?", (lid,)).fetchone())


def upsert_listing(item: dict, query: str | None = None) -> tuple[dict, bool]:
    """Inserta o fusiona un aviso. Devuelve (aviso, es_nuevo).

    Los campos vacíos del dato entrante no pisan lo que ya sabemos; un cambio de
    precio queda en el historial y marca el análisis como desactualizado.
    """
    lid = f"{item['source']}:{item['external_id']}"
    ts = now()
    with _lock:
        c = conn()
        old = get_listing(lid)
        if item.get("_gone"):
            if old is None:
                return None, False
            merged = {**(old.get("attributes") or {}), **(item.get("attributes") or {"Vendido": "sí"})}
            c.execute("UPDATE listings SET attributes=?, last_seen=? WHERE id=?",
                      (json.dumps(merged, ensure_ascii=False), ts, lid))
            _commit(c)
            return get_listing(lid), False
        if old is None:
            price = item.get("price")
            row = dict(
                id=lid, source=item["source"], external_id=str(item["external_id"]), url=item["url"],
                title=item.get("title") or "(sin título)", price=price, currency=item.get("currency") or "CLP",
                location=item.get("location"), description=item.get("description"),
                photos=json.dumps(_clean_photos(item.get("photos"))), attributes=json.dumps(item.get("attributes") or {}, ensure_ascii=False),
                seller=item.get("seller"), posted_at=item.get("posted_at"),
                queries=json.dumps([query] if query else [], ensure_ascii=False),
                first_seen=ts, last_seen=ts,
                price_history=json.dumps([{"at": ts, "price": price}] if price else []),
                has_detail=1 if item.get("has_detail") else 0,
                kind=classify(item.get("title"), item.get("description")),
            )
            c.execute(f"INSERT INTO listings({','.join(row)}) VALUES ({','.join(':' + k for k in row)})", row)
            _commit(c)
            return get_listing(lid), True

        upd: dict[str, Any] = {"last_seen": ts}
        told = new_photos = False
        for f in ("url", "title", "location", "description", "seller", "posted_at", "currency"):
            v = item.get(f)
            if v and v != old.get(f):
                # el título de una tarjeta de búsqueda puede venir truncado: preferimos el más largo
                if f == "title" and old.get("title") and len(v) < len(old["title"]) and not item.get("has_detail"):
                    continue
                upd[f] = v
                told |= f in ("title", "description") and not _same_text(v, old.get(f))
        photos = _clean_photos(item.get("photos"))
        old_photos = old.get("photos") or []
        # Al abrir el aviso llegan las fotos grandes: reemplazan a la miniatura de la búsqueda aunque sea una sola.
        if photos and (len(photos) > len(old_photos) or item.get("has_detail")):
            upd["photos"] = json.dumps(photos)
            # Compara rutas base sin query (?oh=&oe= de Facebook CDN) para no marcar ai_stale cuando solo rotan tokens.
            old_bases = {u.split("?", 1)[0] for u in old_photos}
            new_bases = {u.split("?", 1)[0] for u in photos}
            new_photos = new_bases != old_bases
            # Si la portada elegida era la misma foto con token antiguo, actualiza su URL sin perder la portada.
            cov = old.get("cover")
            if isinstance(cov, dict) and cov.get("url"):
                cov_base = str(cov["url"]).split("?", 1)[0]
                fresh_cov = next((u for u in photos if u.split("?", 1)[0] == cov_base), None)
                if fresh_cov and fresh_cov != cov["url"]:
                    upd["cover"] = json.dumps({**cov, "url": fresh_cov}, ensure_ascii=False)
        if item.get("attributes"):
            old_attrs = old.get("attributes") or {}
            merged = {**old_attrs, **item["attributes"]}
            upd["attributes"] = json.dumps(merged, ensure_ascii=False)
            told |= merged != old_attrs
        if item.get("has_detail") and not old.get("has_detail"):
            upd["has_detail"] = 1
        price = item.get("price")
        if price and price != old.get("price"):
            hist = (old.get("price_history") or []) + [{"at": ts, "price": price}]
            upd["price"] = price
            upd["price_history"] = json.dumps(hist[-30:])
            if not (old.get("ai") or {}).get("parts"):  # con las partes ya evaluadas, jobs.recompute() ajusta la nota sin cuota
                upd["ai_stale"] = 1
        # Releerlo gasta cuota: solo si cuenta algo que puede cambiar su nota, o si cambiaron las fotos con que se evaluó.
        ai = old.get("ai") or {}
        now_row = {**old, **{k: upd[k] for k in ("title", "description") if k in upd}, "attributes": {**(old.get("attributes") or {}), **(item.get("attributes") or {})}}
        if (told and revision.worth(old, now_row, settled=_settled(old))) or (new_photos and (ai.get("verified") or ai.get("mirada")) and not _settled(old)):
            upd["ai_stale"] = 1
        if query and query not in (old.get("queries") or []):
            upd["queries"] = json.dumps((old.get("queries") or []) + [query], ensure_ascii=False)
        upd["kind"] = kind_of(upd.get("title", old["title"]), upd.get("description", old.get("description")), old.get("gate"))
        sets = ", ".join(f"{k}=:{k}" for k in upd)
        c.execute(f"UPDATE listings SET {sets} WHERE id=:id", {**upd, "id": lid})
        _commit(c)
        return get_listing(lid), False


def kind_of(title: str | None, description: str | None, gate: str | None) -> str:
    """Qué es el aviso: si el portero ya lo dijo, no importa lo que parezca por el título."""
    if gate in ("si", "hardware"):
        return GUITAR if gate == "si" else HARDWARE
    kind = classify(title, description)
    return OTHER if gate == "no" and kind in (GUITAR, HARDWARE) else kind


def unsorted() -> list[dict]:
    """Avisos vigentes que no se reconocieron como guitarra y que el portero no ha resuelto. Los más nuevos primero."""
    with _lock:
        return [_row(r) for r in conn().execute(
            f"SELECT * FROM listings WHERE kind<>'{GUITAR}' AND kind_user IS NULL AND hidden=0 AND (gate IS NULL OR gate='abrir') "
            f"AND source<>'permuta' AND {IS_LOCAL} AND {NOT_SOLD} ORDER BY first_seen DESC")]


def unchecked() -> list[dict]:
    """Lo que se muestra solo porque su título lo parece: nadie ha confirmado que sea una guitarra o hardware. Lo tuyo y lo ya visto en fotos no se toca."""
    with _lock:
        return [_row(r) for r in conn().execute(
            f"SELECT * FROM listings WHERE ({IS_GUITAR} OR {IS_HARDWARE}) AND kind_user IS NULL AND gate IS NULL AND hidden=0 AND favorite=0 AND stage IS NULL "
            f"AND source IN ('facebook','mercadolibre') AND {NOT_SOLD} AND COALESCE(json_extract(ai,'$.verified'),0)=0 AND COALESCE(json_extract(ai,'$.mirada'),0)=0 "
            f"ORDER BY ai_score DESC, first_seen DESC")]


def set_gate(lid: str, word: str) -> None:
    with _lock:
        c = conn()
        row = c.execute("SELECT title, description FROM listings WHERE id=?", (lid,)).fetchone()
        c.execute("UPDATE listings SET gate=?, kind=? WHERE id=?", (word, kind_of(row["title"], row["description"], word), lid))
        _commit(c)


def _clean_photos(photos: Iterable[str] | None) -> list[str]:
    return best(photos)


def known_external_ids(source: str) -> set[str]:
    with _lock:
        return {r[0] for r in conn().execute("SELECT external_id FROM listings WHERE source=?", (source,))}


def _settled(row: dict) -> bool:
    """Modelo ya identificado y lejos de interesar: más texto o fotos no cambian la decisión ni justifican cuota."""
    ai = row.get("ai") or {}
    floor = 60 if ai.get("verified") else 52 if ai.get("mirada") else 45  # con ficha y fotos ya revisadas hay menos que descubrir
    return bool(ai.get("model") and ai.get("verdict") != "sin_datos" and row.get("ai_score") is not None and float(ai.get("raw") or row["ai_score"]) < floor
                and not row.get("favorite") and not row.get("stage"))


def _same_text(a: str | None, b: str | None) -> bool:
    return re.sub(r"\W+", " ", a or "").strip().lower() == re.sub(r"\W+", " ", b or "").strip().lower()


def find_by_path(source: str, path: str) -> dict | None:
    """Aviso cuya dirección tiene esa ruta, sin contar lo que sigue a ? o #."""
    with _lock:
        return _row(conn().execute(
            "SELECT * FROM listings WHERE source=? AND (url LIKE '%' || ? OR instr(url, ? || '?') OR instr(url, ? || '#')) ORDER BY last_seen DESC LIMIT 1",
            (source, path, path, path)).fetchone())


def update_listing(lid: str, **fields: Any) -> dict | None:
    allowed = {"favorite", "hidden", "hidden_why", "notes", "note_thread", "ai", "ai_score", "ai_stale", "ranked_at", "kind_user", "stage", "seen", "cover"}
    upd = {k: v for k, v in fields.items() if k in allowed}
    if not upd:
        return get_listing(lid)
    for k in ("ai", "seen", "cover", "note_thread"):
        if k in upd and not isinstance(upd[k], str):
            upd[k] = json.dumps(upd[k], ensure_ascii=False)
    for k in ("favorite", "hidden", "ai_stale"):
        if k in upd:
            upd[k] = 1 if upd[k] else 0
    with _lock:
        conn().execute(f"UPDATE listings SET {', '.join(f'{k}=:{k}' for k in upd)} WHERE id=:id", {**upd, "id": lid})
        _commit()
    return get_listing(lid)


def get_note_thread(row: dict | None) -> list[dict]:
    """Devuelve el hilo de notas del aviso, normalizado y compatible con notas planas anteriores."""
    if not row:
        return []
    raw = row.get("note_thread")
    thread = [e for e in raw if isinstance(e, dict) and str(e.get("text") or "").strip()] if isinstance(raw, list) else []
    if not thread and (legacy := str(row.get("notes") or "").strip()):
        thread = [{
            "id": f"n_legacy",
            "role": "user",
            "text": legacy,
            "at": row.get("ranked_at") or row.get("first_seen") or now(),
        }]
    return thread


def sync_notes_text(thread: list[dict]) -> str:
    """Resumen en texto plano de los mensajes del usuario para prompts existentes (verify, explain, choose, ask)."""
    return "\n".join(str(e.get("text") or "").strip() for e in thread if e.get("role") == "user" and str(e.get("text") or "").strip())


def listings_with_notes(note_ids: list[str]) -> list[str]:
    """Avisos que tienen alguno de estos mensajes en su hilo."""
    with _lock:
        rows = conn().execute("SELECT id, note_thread FROM listings WHERE note_thread LIKE '%\"id\"%'").fetchall()
    return [r["id"] for r in rows if any(f'"{n}"' in r["note_thread"] for n in note_ids)]


def add_note_entry(lid: str, role: str, text: str, **meta: Any) -> tuple[dict | None, dict]:
    """Agrega un mensaje (usuario o respuesta breve del LLM) al foro de notas del aviso."""
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("La nota no puede estar vacía.")
    with _lock:
        row = get_listing(lid)
        if not row:
            return None, {}
        thread = list(get_note_thread(row))
        entry = {
            "id": f"n_{secrets.token_hex(4)}",
            "role": "assistant" if role == "assistant" else "user",
            "text": clean[:1200],
            "at": now(),
            **{k: v for k, v in meta.items() if v is not None},
        }
        thread.append(entry)
        thread = thread[-40:]
        notes_text = sync_notes_text(thread)
        conn().execute(
            "UPDATE listings SET note_thread=?, notes=? WHERE id=?",
            (json.dumps(thread, ensure_ascii=False), notes_text, lid),
        )
        _commit()
        return get_listing(lid), entry


def delete_note_entry(lid: str, note_id: str) -> dict | None:
    """Elimina un mensaje del foro de notas (y su respuesta IA vinculada, si era del usuario)."""
    with _lock:
        row = get_listing(lid)
        if not row:
            return None
        old = get_note_thread(row)
        thread = [e for e in old if e.get("id") != note_id and e.get("reply_to") != note_id]
        mark(*(f"n:{e['id']}" for e in old if e.get("id") and e not in thread), gone=True)
        notes_text = sync_notes_text(thread)
        conn().execute(
            "UPDATE listings SET note_thread=?, notes=? WHERE id=?",
            (json.dumps(thread, ensure_ascii=False), notes_text, lid),
        )
        _commit()
        return get_listing(lid)


def upsert_auto_note(lid: str, source_lid: str, text: str, **meta: Any) -> dict | None:
    """Agrega o actualiza una nota propagada automáticamente desde otro aviso del mismo modelo."""
    clean = str(text or "").strip()
    if not clean:
        return get_listing(lid)
    with _lock:
        row = get_listing(lid)
        if not row:
            return None
        thread = [e for e in get_note_thread(row) if e.get("auto_from") != source_lid]
        thread.append({
            "id": f"n_{secrets.token_hex(4)}",
            "role": "assistant",
            "auto_from": source_lid,
            "text": clean[:1200],
            "at": now(),
            **{k: v for k, v in meta.items() if v is not None},
        })
        thread = thread[-40:]
        c = conn()
        c.execute(
            "UPDATE listings SET note_thread=? WHERE id=?",
            (json.dumps(thread, ensure_ascii=False), lid),
        )
        _commit(c)
        return get_listing(lid)


def remove_auto_notes_from(source_lid: str, *, exclude_ids: set[str] | None = None) -> list[str]:
    """Elimina notas propagadas desde `source_lid` en otros avisos y devuelve sus IDs para restaurar puntaje."""
    exclude = exclude_ids or set()
    affected: list[str] = []
    with _lock:
        c = conn()
        rows = c.execute(
            "SELECT id, note_thread FROM listings WHERE note_thread LIKE ?",
            (f"%{source_lid}%",),
        ).fetchall()
        for r in rows:
            lid = r["id"]
            if lid in exclude:
                continue
            try:
                thread = json.loads(r["note_thread"] or "[]")
            except json.JSONDecodeError:
                continue
            if not isinstance(thread, list):
                continue
            kept = [e for e in thread if not (isinstance(e, dict) and e.get("auto_from") == source_lid)]
            if len(kept) != len(thread):
                c.execute(
                    "UPDATE listings SET note_thread=? WHERE id=?",
                    (json.dumps(kept, ensure_ascii=False), lid),
                )
                mark(*(f"n:{e['id']}" for e in thread if isinstance(e, dict) and e.get("id") and e not in kept), gone=True)
                affected.append(lid)
        if affected:
            _commit(c)
    return affected


def bulk_update_ai(updates: list[tuple[str, dict, float | None]]) -> int:
    """Actualiza en una sola transacción los análisis recalculados (evita cientos de commits/fsync en OneDrive)."""
    if not updates:
        return 0
    with _lock:
        c = conn()
        with_score = [(json.dumps(ai, ensure_ascii=False), float(sc), lid) for lid, ai, sc in updates if sc is not None]
        only_ai = [(json.dumps(ai, ensure_ascii=False), lid) for lid, ai, sc in updates if sc is None]
        if with_score:
            c.executemany("UPDATE listings SET ai=?, ai_score=? WHERE id=?", with_score)
        if only_ai:
            c.executemany("UPDATE listings SET ai=? WHERE id=?", only_ai)
        _commit(c)
    return len(updates)


# ---------------------------------------------------------------- caché de miniaturas en BD (para modo nube)
def existing_photo_blob_keys() -> set[str]:
    with _lock:
        return {r["key"] for r in conn().execute("SELECT key FROM photo_blobs").fetchall()}


_bringing_photos = threading.Lock()


def _photo_row(key: str) -> sqlite3.Row | None:
    with _lock:
        return conn().execute("SELECT data, ctype FROM photo_blobs WHERE key=?", (key,)).fetchone()


def get_photo_blob(key: str) -> tuple[bytes, str] | None:
    r = _photo_row(key)
    if r and not r["data"]:
        with _bringing_photos:
            r = _photo_row(key)  # pudo llegar con otra mientras esperaba
            if r and not r["data"]:
                _bring_photos(key)
                r = _photo_row(key)
    return (bytes(r["data"]), str(r["ctype"])) if r and r["data"] else None


def _bring_photos(key: str) -> None:
    """La nube parte solo con la lista de fotos. Con la que se mira vienen otras recientes: son las que el celular aún no tiene."""
    with _lock:
        more = [r["key"] for r in conn().execute(
            "SELECT key FROM photo_blobs WHERE length(data)=0 AND key<>? ORDER BY updated_at DESC LIMIT 15", (key,))]
    found = cloud_store.load_photos([key, *more])
    if found is None:
        return
    with _lock:
        c = conn()
        c.executemany("UPDATE photo_blobs SET data=? WHERE key=? AND length(data)=0", [(data, k) for k, data in found.items()])
        c.execute("DELETE FROM photo_blobs WHERE key=? AND length(data)=0", (key,))  # ya no está en el respaldo: el PC la vuelve a mandar
        c.commit()


def save_photo_blobs(blobs: list[tuple[str, str, bytes]]) -> int:
    if not blobs:
        return 0
    ts = now()
    with _lock:
        c = conn()
        c.executemany(
            "INSERT OR REPLACE INTO photo_blobs(key, ctype, data, updated_at) VALUES (?,?,?,?)",
            [(k, ct, data, ts) for k, ct, data in blobs],
        )
        c.execute(
            "DELETE FROM photo_blobs WHERE key NOT LIKE 'setup:%' AND key NOT IN "
            "(SELECT key FROM photo_blobs WHERE key NOT LIKE 'setup:%' ORDER BY updated_at DESC LIMIT 260)"
        )
        _commit(c)
    return len(blobs)


# ---------------------------------------------------------------- biblioteca de modelos (caché y preferencias)
def _model_row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("pros", "cons"):
        if isinstance(d.get(k), str):
            try:
                d[k] = json.loads(d[k])
            except json.JSONDecodeError:
                d[k] = []
    d["user_discard"] = bool(d.get("user_discard"))
    d["verified"] = bool(d.get("verified"))
    return d


def list_models(*, only_prefs: bool = False, limit: int = 1000) -> list[dict]:
    where = "WHERE ABS(COALESCE(user_nota, 0)) > 0 OR COALESCE(user_discard, 0) = 1" if only_prefs else ""
    order = "ABS(COALESCE(user_nota, 0)) DESC, COALESCE(user_discard, 0) DESC, sample_count DESC, hits DESC, std_name ASC"
    with _lock:
        rows = conn().execute(f"SELECT * FROM models {where} ORDER BY {order} LIMIT ?", (limit,)).fetchall()
    return [_model_row(r) for r in rows]


def get_models_map() -> dict[str, dict]:
    with _lock:
        rows = conn().execute("SELECT * FROM models").fetchall()
    return {r["key"]: _model_row(r) for r in rows}


def upsert_models_bulk(entries: list[dict]) -> int:
    """Actualiza la biblioteca de modelos en 1 transacción, preservando siempre preferencias del usuario y contador de aciertos."""
    if not entries:
        return 0
    ts = now()
    with _lock:
        c = conn()
        c.executemany(
            """INSERT INTO models(
                   key, std_name, brand, model, origin, cal, niv, base_clp, tope,
                   headline, pros, cons, sample_count, verified, profile_hash, updated_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET
                   std_name=excluded.std_name,
                   brand=excluded.brand,
                   model=excluded.model,
                   origin=COALESCE(excluded.origin, models.origin),
                   cal=excluded.cal,
                   niv=excluded.niv,
                   base_clp=excluded.base_clp,
                   tope=excluded.tope,
                   headline=COALESCE(NULLIF(excluded.headline, ''), models.headline),
                   pros=CASE WHEN excluded.pros != '[]' THEN excluded.pros ELSE models.pros END,
                   cons=CASE WHEN excluded.cons != '[]' THEN excluded.cons ELSE models.cons END,
                   sample_count=excluded.sample_count,
                   verified=MAX(models.verified, excluded.verified),
                   profile_hash=excluded.profile_hash,
                   updated_at=excluded.updated_at""",
            [
                (
                    e["key"],
                    e["std_name"],
                    e.get("brand"),
                    e.get("model"),
                    e.get("origin"),
                    e.get("cal"),
                    e.get("niv"),
                    e.get("base_clp"),
                    e.get("tope"),
                    e.get("headline") or "",
                    json.dumps(e.get("pros") or [], ensure_ascii=False),
                    json.dumps(e.get("cons") or [], ensure_ascii=False),
                    int(e.get("sample_count") or 1),
                    1 if e.get("verified") else 0,
                    e.get("profile_hash"),
                    ts,
                )
                for e in entries
            ],
        )
        _commit(c)
    return len(entries)


def set_model_preference(
    key: str,
    *,
    user_nota: float,
    user_reason: str = "",
    user_discard: bool = False,
    std_name: str = "",
    brand: str | None = None,
    model: str | None = None,
) -> dict | None:
    """Guarda en la BD la preferencia del usuario sobre un modelo (se hereda automáticamente en futuros avisos)."""
    if not key:
        return None
    ts = now()
    with _lock:
        c = conn()
        c.execute(
            """INSERT INTO models(key, std_name, brand, model, user_nota, user_reason, user_discard, updated_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET
                   user_nota=excluded.user_nota,
                   user_reason=excluded.user_reason,
                   user_discard=excluded.user_discard,
                   std_name=CASE WHEN models.std_name = '' THEN excluded.std_name ELSE models.std_name END,
                   updated_at=excluded.updated_at""",
            (key, std_name or key, brand, model, float(user_nota), str(user_reason or "")[:200], 1 if user_discard else 0, ts),
        )
        _commit(c)
        return _model_row(c.execute("SELECT * FROM models WHERE key=?", (key,)).fetchone())


def clear_model_preference(key: str) -> bool:
    """Borra la preferencia guardada para un modelo en la BD. Devuelve si había una."""
    with _lock:
        c = conn()
        cur = c.execute(
            "UPDATE models SET user_nota=0, user_reason='', user_discard=0, updated_at=? WHERE key=? AND (user_nota<>0 OR user_discard=1)",
            (now(), key),
        )
        _commit(c)
        return cur.rowcount > 0


def bump_model_hit(key: str) -> None:
    with _lock:
        c = conn()
        c.execute("UPDATE models SET hits=COALESCE(hits,0)+1 WHERE key=?", (key,))
        _commit(c)


def model_cache_stats() -> dict:
    with _lock:
        c = conn()
        row = c.execute(
            """SELECT
                   COUNT(*) AS total_models,
                   SUM(CASE WHEN ABS(COALESCE(user_nota, 0)) > 0 OR COALESCE(user_discard, 0) = 1 THEN 1 ELSE 0 END) AS with_prefs,
                   COALESCE(SUM(hits), 0) AS total_hits,
                   SUM(CASE WHEN verified = 1 THEN 1 ELSE 0 END) AS verified_models
               FROM models"""
        ).fetchone()
    return {
        "total_models": int(row["total_models"] or 0),
        "with_prefs": int(row["with_prefs"] or 0),
        "total_hits": int(row["total_hits"] or 0),
        "verified_models": int(row["verified_models"] or 0),
    }


def update_import_cost(lid: str, price: int, attributes: dict) -> dict | None:
    """Actualiza el costo estimado puesto en Chile sin marcar ai_stale ni ensuciar price_history."""
    with _lock:
        c = conn()
        c.execute(
            "UPDATE listings SET price=?, attributes=?, last_seen=? WHERE id=?",
            (int(price), json.dumps(attributes, ensure_ascii=False), now(), lid),
        )
        _commit(c)
    return get_listing(lid)


def update_price(lid: str, new_price: int, attributes: dict | None = None) -> dict | None:
    """Actualiza el precio de un aviso registrando el cambio en price_history (para bajas de precio)."""
    old = get_listing(lid)
    if not old:
        return None
    ts = now()
    new_price = int(new_price)
    hist = list(old.get("price_history") or [])
    if new_price != old.get("price"):
        if not hist and old.get("price"):
            hist.append({"at": old.get("first_seen") or ts, "price": old["price"]})
        hist.append({"at": ts, "price": new_price})
    upd_cols = ["price=?", "price_history=?", "last_seen=?"]
    vals: list[Any] = [new_price, json.dumps(hist[-30:]), ts]
    if attributes is not None:
        upd_cols.append("attributes=?")
        vals.append(json.dumps(attributes, ensure_ascii=False))
    if new_price != old.get("price") and not (old.get("ai") or {}).get("parts"):
        upd_cols.append("ai_stale=1")
    with _lock:
        conn().execute(f"UPDATE listings SET {', '.join(upd_cols)} WHERE id=?", (*vals, lid))
        _commit()
    return get_listing(lid)


def delete_listing(lid: str) -> bool:
    with _lock:
        c = conn()
        cur = c.execute("DELETE FROM listings WHERE id=?", (lid,))
        _commit(c)
        return cur.rowcount > 0


_EU_CODES = (
    "DE", "NL", "FR", "ES", "IT", "PL", "SE", "FI", "AT", "BE", "DK", "IE", "PT", "CZ",
    "HU", "GR", "RO", "BG", "HR", "SK", "SI", "LT", "LV", "EE", "LU", "MT", "CY", "CH", "NO",
)


def _region_sql(region: str | None) -> tuple[str | None, list[Any]]:
    r = (region or "").strip().upper()
    if not r:
        return None, []
    code_expr = "UPPER(COALESCE(json_extract(attributes, '$.\"País vendedor\"'), ''))"
    if r == "US":
        return f"({code_expr}='US' OR source IN ('sweetwater','guitarcenter') OR location LIKE '%EE. UU.%')", []
    if r == "JP":
        return f"({code_expr}='JP' OR source IN ('digimart','ishibashi') OR location LIKE '%Japón%')", []
    if r == "GB":
        return f"({code_expr} IN ('GB','UK') OR source='andertons' OR location LIKE '%Reino Unido%')", []
    if r == "CA":
        return f"({code_expr}='CA' OR location LIKE '%Canadá%')", []
    if r == "AU":
        return f"({code_expr} IN ('AU','NZ') OR location LIKE '%Australia%' OR location LIKE '%Nueva Zelanda%')", []
    if r == "EU":
        ph = ",".join("?" * len(_EU_CODES))
        return f"({code_expr} IN ({ph}) OR source IN ('thomann','musicstore'))", list(_EU_CODES)
    if r == "OTHER":
        known = ("US", "JP", "GB", "UK", "CA", "AU", "NZ", *_EU_CODES)
        ph = ",".join("?" * len(known))
        return (
            f"({code_expr} NOT IN ({ph}) AND source NOT IN ('sweetwater','guitarcenter','digimart','ishibashi','andertons','thomann','musicstore') "
            "AND COALESCE(location,'') NOT LIKE '%EE. UU.%' AND COALESCE(location,'') NOT LIKE '%Japón%' "
            "AND COALESCE(location,'') NOT LIKE '%Reino Unido%' AND COALESCE(location,'') NOT LIKE '%Canadá%' "
            "AND COALESCE(location,'') NOT LIKE '%Australia%')"
        ), list(known)
    return f"{code_expr}=?", [r]


def list_listings(
    *, q: str = "", source: str = "", scope: str = "", region: str = "", brand: str = "", sort: str = "score", show_hidden: bool = False,
    favorites: bool = False, verdict: str = "", min_price: int | None = None,
    max_price: int | None = None, limit: int = 300, discarded: bool = False, stage: str = "", dropped: bool = False, hardware: bool = False,
) -> list[dict]:
    where, args = [IS_HARDWARE if hardware else f"NOT ({IS_GUITAR}) AND NOT ({IS_HARDWARE})" if discarded else IS_GUITAR], []
    if not show_hidden:
        where.append("hidden=0")
        if not (discarded or favorites or stage):
            where.append(NOT_SOLD)
    if stage:
        where.append("stage IS NOT NULL" if stage == "any" else "stage=?")
        if stage != "any":
            args.append(stage)
    if dropped:
        where.append(DROPPED)
    if favorites:
        where.append("favorite=1")
    if sc := _scope_sql(scope):
        where.append(sc)
    if source in ("import", "international"):
        where.append(IS_INTERNATIONAL)
    elif source == "local":
        where.append(IS_LOCAL)
    elif source == "other_intl":
        where.append(f"{IS_INTERNATIONAL} AND source NOT IN ('reverb','sweetwater','guitarcenter','thomann','ebay')")
    elif source:
        where.append("source=?"); args.append(source)
    if region:
        r_sql, r_args = _region_sql(region)
        if r_sql:
            where.append(r_sql)
            args.extend(r_args)
    if q:
        where.append("(title LIKE ? OR description LIKE ? OR COALESCE(json_extract(ai, '$.std_name'), '') LIKE ? OR COALESCE(json_extract(ai, '$.display_title'), '') LIKE ?)")
        args += [f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%"]
    if min_price is not None:
        where.append("price>=?"); args.append(min_price)
    if max_price is not None:
        where.append("price<=?"); args.append(max_price)
    if verdict:
        some = verdict.split(",")
        where.append(f"json_extract(ai, '$.verdict') IN ({','.join('?' * len(some))})"); args += some
    order = {
        "score": "ai_score IS NULL, ai_score DESC, first_seen DESC",
        "new": "first_seen DESC",
        "price_asc": "price IS NULL OR price < 10000, price ASC",
        "price_desc": "price DESC",
        "discount": "CASE WHEN price >= 10000 AND json_extract(ai, '$.fair_price_clp') > 0 THEN 0 ELSE 1 END, (CAST(price AS REAL) / NULLIF(json_extract(ai, '$.fair_price_clp'), 0)) ASC",
    }.get(sort, "ai_score DESC")
    sql = f"SELECT * FROM listings WHERE {' AND '.join(where)} ORDER BY {order}" + ("" if brand else " LIMIT ?")
    with _lock:
        rows = [_row(r) for r in conn().execute(sql, args if brand else (*args, limit))]
    if brand:
        from . import scoring

        target = (scoring.canonical_brand(brand) or brand.strip()).lower()
        rows = [r for r in rows if (r.get("brand") or "").lower() == target][:limit]
    if not discarded and len(rows) > 1:
        from . import scoring

        scoring.attach_duplicates(rows)
    return rows


def listings_to_rank(limit: int = 500, ids: list[str] | None = None, scope: str = "") -> list[dict]:
    with _lock:
        if ids:
            q = f"SELECT * FROM listings WHERE id IN ({','.join('?' * len(ids))})"
            return [_row(r) for r in conn().execute(q, ids)]
        sc = _scope_sql(scope)
        extra = f" AND {sc}" if sc else ""
        return [_row(r) for r in conn().execute(
            f"SELECT * FROM listings WHERE ai_stale=1 AND hidden=0 AND {IS_GUITAR} AND {NOT_SOLD}{extra} "
            # La cuota de Claude es limitada: primero lo que nunca se ha puntuado y tiene precio de una guitarra a tu nivel.
            "ORDER BY (COALESCE(price,0) >= ?) DESC, ai IS NULL DESC, first_seen DESC LIMIT ?",
            (int(get_settings().get("budget_max_clp") or 0) // 5, limit))]


def listings_missing_detail(source: str, limit: int) -> list[dict]:
    with _lock:
        return [_row(r) for r in conn().execute(
            f"SELECT * FROM listings WHERE source=? AND has_detail=0 AND hidden=0 AND {IS_GUITAR} AND {NOT_SOLD} "
            # Se abren todos, de a poco y primero los que prometen: leer no gasta cuota, y solo se vuelve a puntuar si cuentan algo nuevo.
            "ORDER BY favorite DESC, ai_score IS NULL, ai_score + (CASE WHEN json_extract(ai,'$.verdict')='sin_datos' THEN 35 ELSE 0 END) DESC, first_seen DESC LIMIT ?", (source, limit))]


def listings_to_recheck(source: str, limit: int = 35, prioritize_ids: list[str] | None = None) -> list[dict]:
    """Rotación inteligente por prioridad y antigüedad (last_seen ASC) para revisar precios y vendidos sin estancarse.

    - Nivel 0: avisos que desaparecieron de una búsqueda no truncada (sospechosos de vendidos/eliminados).
    - Nivel 1 (cada 4 h): favoritos, en seguimiento, decisión 'ver' y puntaje >= 75.
    - Nivel 2 (cada 12 h): resto de «Mejores para mí» (puntaje >= 60).
    - Nivel 3 (cada 48 h): resto de avisos activos para limpiar gradualmente avisos viejos.
    """
    picked: list[dict] = []
    seen_ids: set[str] = set()

    def add_rows(rows: list[sqlite3.Row]) -> None:
        for r in rows:
            if len(picked) >= limit:
                break
            d = _row(r)
            if d and d["id"] not in seen_ids:
                seen_ids.add(d["id"])
                picked.append(d)

    base = f"source=? AND hidden=0 AND {IS_GUITAR} AND {NOT_SOLD}"
    with _lock:
        c = conn()
        if prioritize_ids:
            uniq = [x for x in dict.fromkeys(prioritize_ids) if x][:limit]
            if uniq:
                ph = ",".join("?" * len(uniq))
                add_rows(c.execute(
                    f"SELECT * FROM listings WHERE {base} AND id IN ({ph}) ORDER BY ai_score DESC, last_seen ASC LIMIT ?",
                    (source, *uniq, limit),
                ).fetchall())
        if len(picked) < limit:
            add_rows(c.execute(
                f"""SELECT * FROM listings WHERE {base}
                    AND (favorite=1 OR stage IS NOT NULL OR json_extract(ai,'$.decision')='ver' OR ai_score>=75)
                    AND last_seen < strftime('%Y-%m-%dT%H:%M:%S', 'now', '-4 hours')
                    ORDER BY last_seen ASC, (favorite=1 OR stage IS NOT NULL) DESC, ai_score DESC LIMIT ?""",
                (source, limit - len(picked)),
            ).fetchall())
        if len(picked) < limit:
            add_rows(c.execute(
                f"""SELECT * FROM listings WHERE {base}
                    AND ai_score>=60
                    AND last_seen < strftime('%Y-%m-%dT%H:%M:%S', 'now', '-12 hours')
                    ORDER BY last_seen ASC, ai_score DESC LIMIT ?""",
                (source, limit - len(picked)),
            ).fetchall())
        if len(picked) < limit:
            add_rows(c.execute(
                f"""SELECT * FROM listings WHERE {base}
                    AND last_seen < strftime('%Y-%m-%dT%H:%M:%S', 'now', '-48 hours')
                    ORDER BY last_seen ASC, ai_score DESC LIMIT ?""",
                (source, limit - len(picked)),
            ).fetchall())
    return picked


def vanished_from_query(source: str, query: str, seen_external_ids: set[str], limit: int = 20) -> list[str]:
    """Avisos activos de una búsqueda que dejó de devolverlos (cuando la búsqueda NO llegó al tope de resultados)."""
    with _lock:
        rows = conn().execute(
            f"""SELECT id, external_id FROM listings
                WHERE source=? AND hidden=0 AND {IS_GUITAR} AND {NOT_SOLD}
                AND EXISTS (SELECT 1 FROM json_each(queries) WHERE value=?)
                ORDER BY (favorite=1 OR stage IS NOT NULL) DESC, ai_score DESC, last_seen ASC LIMIT ?""",
            (source, query, limit * 3),
        ).fetchall()
    return [r["id"] for r in rows if r["external_id"] not in seen_external_ids][:limit]


def stale_reverb_listings(max_age_hours: int = 6, limit: int = 60) -> list[dict]:
    """Avisos activos de Reverb que no se han consultado en las últimas `max_age_hours` horas."""
    with _lock:
        return [_row(r) for r in conn().execute(
            f"""SELECT * FROM listings WHERE source='reverb' AND hidden=0 AND {IS_GUITAR} AND {NOT_SOLD}
                AND last_seen < strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)
                ORDER BY last_seen ASC, ai_score DESC LIMIT ?""",
            (f"-{int(max(1, max_age_hours))} hours", limit),
        ).fetchall()]


def stale_ml_listings(max_age_hours: int = 24, limit: int = 25) -> list[dict]:
    """Avisos activos de Mercado Libre desactualizados, priorizando favoritos, seguimiento y mejores notas."""
    with _lock:
        return [_row(r) for r in conn().execute(
            f"""SELECT * FROM listings WHERE source='mercadolibre' AND hidden=0 AND {IS_GUITAR} AND {NOT_SOLD}
                AND last_seen < strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)
                ORDER BY (favorite=1 OR stage IS NOT NULL) DESC, (COALESCE(ai_score, 0) >= 60) DESC, last_seen ASC, ai_score DESC LIMIT ?""",
            (f"-{int(max(1, max_age_hours))} hours", limit),
        ).fetchall()]


def top_without_analysis(limit: int, scope: str = "") -> list[dict]:
    """Mejores avisos sin análisis desarrollado. Se espera a tener la descripción: al leerla cambia la nota y habría que reescribirlo."""
    sc = _scope_sql(scope)
    extra = f" AND {sc}" if sc else ""
    with _lock:
        return [_row(r) for r in conn().execute(
            f"""SELECT * FROM listings WHERE hidden=0 AND {IS_GUITAR} AND {NOT_SOLD}{extra} AND ai_stale=0 AND ai_score>=65
                AND json_extract(ai,'$.verified')=1 AND json_extract(ai,'$.analysis') IS NULL
                ORDER BY favorite DESC, ai_score DESC LIMIT ?""", (limit,))]


def finalists(limit: int = 16, floor: int = 72, scope: str = "") -> list[dict]:
    """Las mejores ya verificadas, para que el orquestador las compare entre sí."""
    sc = _scope_sql(scope)
    extra = f" AND {sc}" if sc else ""
    with _lock:
        return [_row(r) for r in conn().execute(
            f"""SELECT * FROM listings WHERE hidden=0 AND {IS_GUITAR} AND {NOT_SOLD}{extra} AND ai_stale=0
                AND (COALESCE(json_extract(ai,'$.raw'), ai_score)>=? OR favorite=1 OR json_extract(ai,'$.decision')='ver') AND json_extract(ai,'$.verified')=1
                ORDER BY favorite DESC, json_extract(ai,'$.decision')='ver' DESC, COALESCE(json_extract(ai,'$.raw'), ai_score) DESC LIMIT ?""", (floor, limit))]


def top_unverified(limit: int, floor: float = 60, scope: str = "") -> list[dict]:
    """Candidatas a recomendarse que aún no se han contrastado con su ficha y sus fotos, de mejor a peor."""
    sc = _scope_sql(scope)
    extra = f" AND {sc}" if sc else ""
    with _lock:
        return [_row(r) for r in conn().execute(
            f"""SELECT * FROM listings WHERE hidden=0 AND {IS_GUITAR} AND {NOT_SOLD}{extra} AND ai_stale=0
                AND (COALESCE(json_extract(ai,'$.raw'), ai_score)>=? OR favorite=1) AND json_extract(ai,'$.parts') IS NOT NULL AND json_extract(ai,'$.verified') IS NULL
                ORDER BY favorite DESC, ai_score DESC LIMIT ?""", (floor, limit))]


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")  # hora del PC: el tope del día se renueva a tu medianoche


def note_ai_use(task: str, provider: str, tokens_in: int = 0, tokens_out: int = 0) -> None:
    with _lock:
        c = conn()
        c.execute("""INSERT INTO ai_usage(day, task, provider, calls, tokens_in, tokens_out) VALUES (?,?,?,1,?,?)
                     ON CONFLICT(day, task, provider) DO UPDATE SET calls=calls+1, tokens_in=tokens_in+excluded.tokens_in,
                     tokens_out=tokens_out+excluded.tokens_out""", (_today(), task or "otro", provider, int(tokens_in or 0), int(tokens_out or 0)))
        c.commit()


def ai_use(since: str) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(
            """SELECT task, SUM(calls) calls, SUM(tokens_in) tokens_in, SUM(tokens_out) tokens_out,
               SUM(CASE WHEN day=? THEN calls ELSE 0 END) calls_today, SUM(CASE WHEN day=? THEN tokens_in+tokens_out ELSE 0 END) tokens_today
               FROM ai_usage WHERE day>=? GROUP BY task ORDER BY SUM(tokens_in)+5*SUM(tokens_out) DESC""", (_today(), _today(), since))]


def log_deep(lid: str) -> None:
    with _lock:
        c = conn()
        c.execute("INSERT INTO deep_log(id, day, at) VALUES (?,?,?)", (lid, _today(), now()))
        c.execute("DELETE FROM deep_log WHERE day < date('now', '-40 days')")
        c.commit()


def deep_today() -> int:
    with _lock:
        return conn().execute("SELECT COUNT(*) FROM deep_log WHERE day=? AND id NOT LIKE 'mirada:%'", (_today(),)).fetchone()[0]


def looked_today() -> int:
    """Vistazos a las fotos de hoy: se anotan en el mismo registro, con «mirada:» por delante."""
    with _lock:
        return conn().execute("SELECT COUNT(*) FROM deep_log WHERE day=? AND id LIKE 'mirada:%'", (_today(),)).fetchone()[0]


def deep_recent(days: int) -> set[str]:
    with _lock:
        return {r[0] for r in conn().execute("SELECT id FROM deep_log WHERE at >= ?",
                                             ((datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds"),))}


def stats(scope: str = "") -> dict:
    sc = _scope_sql(scope)
    extra = f" AND {sc}" if sc else ""
    with _lock:
        c = conn()
        local_total = c.execute(f"SELECT COUNT(*) FROM listings WHERE {IS_GUITAR} AND hidden=0 AND {NOT_SOLD} AND {IS_LOCAL}").fetchone()[0]
        intl_total = c.execute(f"SELECT COUNT(*) FROM listings WHERE {IS_GUITAR} AND hidden=0 AND {NOT_SOLD} AND {IS_INTERNATIONAL}").fetchone()[0]
        total = c.execute(f"SELECT COUNT(*) FROM listings WHERE {IS_GUITAR} AND hidden=0 AND {NOT_SOLD}{extra}").fetchone()[0]
        by_source = {r[0]: r[1] for r in c.execute(f"SELECT source, COUNT(*) FROM listings WHERE {IS_GUITAR} AND hidden=0 AND {NOT_SOLD}{extra} GROUP BY source")}
        ranked = c.execute(f"SELECT COUNT(*) FROM listings WHERE {IS_GUITAR} AND ai IS NOT NULL AND hidden=0 AND {NOT_SOLD}{extra}").fetchone()[0]
        # Hasta dónde se revisó cada uno: leído completo, con sus fotos vistas y a fondo. Mercado Libre solo se lee al abrirlo en su ventana.
        depth = dict(c.execute(f"""SELECT COUNT(CASE WHEN has_detail=1 OR TRIM(COALESCE(description,''))<>'' THEN 1 END) read,
            COUNT(CASE WHEN json_extract(ai,'$.mirada')>0 OR json_extract(ai,'$.verified')=1 THEN 1 END) looked,
            COUNT(CASE WHEN json_extract(ai,'$.verified')=1 THEN 1 END) deep,
            COUNT(CASE WHEN source='mercadolibre' AND has_detail=0 AND TRIM(COALESCE(description,''))='' THEN 1 END) unread_ml
            FROM listings WHERE {IS_GUITAR} AND hidden=0 AND {NOT_SOLD}{extra}""").fetchone())
        pending = c.execute(f"SELECT COUNT(*) FROM listings WHERE {IS_GUITAR} AND ai_stale=1 AND hidden=0 AND {NOT_SOLD}{extra}").fetchone()[0]
        deals = c.execute(f"SELECT COUNT(*) FROM listings WHERE {IS_GUITAR} AND hidden=0 AND {NOT_SOLD}{extra} AND json_extract(ai,'$.verdict') IN ('ganga','muy_buena') AND ai_score>=60").fetchone()[0]
        favs = c.execute(f"SELECT COUNT(*) FROM listings WHERE {IS_GUITAR} AND hidden=0 AND favorite=1{extra}").fetchone()[0]
        discarded = c.execute(f"SELECT COUNT(*) FROM listings WHERE NOT ({IS_GUITAR}) AND NOT ({IS_HARDWARE}) AND hidden=0{extra}").fetchone()[0]
        dropped = c.execute(f"SELECT COUNT(*) FROM listings WHERE {IS_GUITAR} AND hidden=0 AND {NOT_SOLD}{extra} AND {DROPPED}").fetchone()[0]
        tracking = c.execute(f"SELECT COUNT(*) FROM listings WHERE stage IS NOT NULL AND hidden=0{extra}").fetchone()[0]
        if scope in ("international", "import"):
            last = c.execute(f"SELECT MAX(last_seen) FROM listings WHERE {IS_GUITAR} AND hidden=0 AND {NOT_SOLD} AND {IS_INTERNATIONAL}").fetchone()[0]
        else:
            last = c.execute("SELECT MAX(last_run) FROM searches").fetchone()[0]
    return dict(
        scope=scope or "all",
        by_scope={"local": local_total, "international": intl_total},
        total=total, by_source=by_source, ranked=ranked, pending=pending, deals=deals,
        favorites=favs, discarded=discarded, dropped=dropped, tracking=tracking, last_run=last, **depth,
    )


