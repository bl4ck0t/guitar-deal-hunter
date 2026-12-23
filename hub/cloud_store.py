"""Persistencia durable en Supabase Postgres para despliegues gratuitos (Render/Docker).

En Render Free el disco del contenedor es efímero (se borra al reiniciar o redesplegar).
Este módulo guarda snapshots comprimidos y consistentes (hot-backup online de SQLite) en una tabla
de Supabase Postgres (`hub_cloud_state`, con slot `primary` y `backup`), de modo que:
- Toda la app usa exactamente el mismo motor SQLite en PC, tests, CI y producción (0 deriva SQL).
- Al iniciar el contenedor en Render, restaura la última BD desde Supabase en ~150 ms.
- Al mutar datos (notas, favoritos, precios, sync desde tu PC), persiste de forma atómica a Supabase.
- Las fotos van aparte (`hub_cloud_photos`), porque son casi todo el peso y los planes gratis cobran por lo que viaja:
  cada una se respalda una sola vez, y al iniciar se trae solo la lista; la foto llega cuando alguien la mira.
"""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import os
import re
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

_lock = threading.Lock()
_timer: threading.Timer | None = None
_last_sha: str | None = None
_last_backup_at: float = 0.0
_last_saved_at: str | None = None
_last_error: str | None = None
_connected_ok: bool = False
_restored: bool = False
_restore_failed: bool = False
_last_saved_listings: int = 0
_saved_photos: dict[str, str] | None = None  # clave y fecha de las que ya están respaldadas
_photos_unread = False  # al arrancar no se pudo leer la lista: aquí faltan fotos que en el respaldo sí existen, y no hay que borrarlas
_photos_wait: float = 0.0  # si la base no contesta, hasta cuándo no se le vuelven a pedir fotos

_DDL = """
CREATE TABLE IF NOT EXISTS hub_cloud_state (
    slot           TEXT PRIMARY KEY,
    db_gzip        BYTEA NOT NULL,
    sha256         TEXT NOT NULL,
    size_bytes     INTEGER NOT NULL,
    listings_count INTEGER NOT NULL DEFAULT 0,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""
_DDL_PHOTOS = """
CREATE TABLE IF NOT EXISTS hub_cloud_photos (
    key        TEXT PRIMARY KEY,
    ctype      TEXT NOT NULL,
    data       BYTEA NOT NULL,
    updated_at TEXT NOT NULL
);
"""
_DDL_MIGRATE_COUNT = "ALTER TABLE hub_cloud_state ADD COLUMN IF NOT EXISTS listings_count INTEGER NOT NULL DEFAULT 0"


def _ensure_state_table(cur) -> None:
    cur.execute(_DDL)
    cur.execute(_DDL_MIGRATE_COUNT)
    cur.execute(_DDL_PHOTOS)

_ARTIFACT_DDL = """
CREATE TABLE IF NOT EXISTS hub_cloud_artifacts (
    name        TEXT PRIMARY KEY,
    data        BYTEA NOT NULL,
    version     TEXT NOT NULL DEFAULT '',
    sha256      TEXT NOT NULL,
    size_bytes  INTEGER NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def _local_artifact_dir() -> Path:
    from .config import DATA_DIR

    d = DATA_DIR / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_artifact(name: str, data: bytes, version: str = "") -> dict:
    """Guarda un artefacto binario (ej. GuitarHub.apk) en Supabase Postgres o disco local."""
    import json

    clean = Path(name).name
    sha = hashlib.sha256(data).hexdigest()
    size_b = len(data)
    ver = str(version or "").strip()[:60]
    updated = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if enabled():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(_ARTIFACT_DDL)
                cur.execute(
                    """INSERT INTO hub_cloud_artifacts(name, data, version, sha256, size_bytes, updated_at)
                       VALUES (%s, %s, %s, %s, %s, NOW())
                       ON CONFLICT(name) DO UPDATE SET
                           data=EXCLUDED.data,
                           version=EXCLUDED.version,
                           sha256=EXCLUDED.sha256,
                           size_bytes=EXCLUDED.size_bytes,
                           updated_at=NOW()""",
                    (clean, data, ver, sha, size_b),
                )
                conn.commit()
    else:
        folder = _local_artifact_dir()
        (folder / clean).write_bytes(data)
        (folder / f"{clean}.json").write_text(
            json.dumps({"name": clean, "version": ver, "sha256": sha, "size_bytes": size_b, "updated_at": updated}),
            encoding="utf-8",
        )
    return {"name": clean, "version": ver, "sha256": sha, "size_bytes": size_b, "updated_at": updated}


def artifact_info(name: str) -> dict | None:
    """Devuelve metadatos del artefacto sin descargar los bytes."""
    import json

    clean = Path(name).name
    if enabled():
        try:
            with _connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(_ARTIFACT_DDL)
                    conn.commit()
                    cur.execute(
                        "SELECT version, sha256, size_bytes, updated_at FROM hub_cloud_artifacts WHERE name=%s",
                        (clean,),
                    )
                    row = cur.fetchone()
            if not row:
                return None
            ts = row[3].isoformat() if hasattr(row[3], "isoformat") else str(row[3] or "")
            return {"name": clean, "version": str(row[0] or ""), "sha256": str(row[1] or ""), "size_bytes": int(row[2] or 0), "updated_at": ts}
        except Exception:
            return None
    meta = _local_artifact_dir() / f"{clean}.json"
    blob = _local_artifact_dir() / clean
    if not blob.exists():
        return None
    if meta.exists():
        try:
            return json.loads(meta.read_text(encoding="utf-8"))
        except Exception:
            pass
    raw = blob.read_bytes()
    return {"name": clean, "version": "", "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw), "updated_at": ""}


def load_artifact(name: str) -> tuple[bytes, dict] | None:
    """Lee los bytes + metadatos del artefacto guardado."""
    clean = Path(name).name
    if enabled():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(_ARTIFACT_DDL)
                conn.commit()
                cur.execute(
                    "SELECT data, version, sha256, size_bytes, updated_at FROM hub_cloud_artifacts WHERE name=%s",
                    (clean,),
                )
                row = cur.fetchone()
        if not row:
            return None
        ts = row[4].isoformat() if hasattr(row[4], "isoformat") else str(row[4] or "")
        return bytes(row[0]), {"name": clean, "version": str(row[1] or ""), "sha256": str(row[2] or ""), "size_bytes": int(row[3] or 0), "updated_at": ts}
    blob = _local_artifact_dir() / clean
    if not blob.exists():
        return None
    return blob.read_bytes(), artifact_info(clean) or {"name": clean, "version": "", "size_bytes": blob.stat().st_size}


def database_url() -> str:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def enabled() -> bool:
    return database_url().startswith("postgresql://")


def _sanitize_error(exc: Exception | str) -> str:
    """Devuelve un mensaje de error claro sin exponer contraseñas ni URLs completas."""
    msg = str(exc or "").strip()
    msg = re.sub(r"postgres(?:ql)?://[^\s'\"<>]+", "postgresql://***", msg, flags=re.IGNORECASE)
    msg = re.sub(r"password\s*=\s*\S+", "password=***", msg, flags=re.IGNORECASE)
    msg = " ".join(msg.split())
    return msg[:220]


def _count_listings(src_conn: sqlite3.Connection) -> int:
    try:
        row = src_conn.execute("SELECT COUNT(*) FROM listings").fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def status() -> dict:
    is_enabled = enabled()
    return {
        "enabled": is_enabled,
        "ok": bool(is_enabled and _connected_ok and _last_error is None),
        "restored": _restored,
        "restore_failed": _restore_failed,
        "last_saved_at": _last_saved_at,
        "last_saved_listings": _last_saved_listings,
        "last_error": _last_error,
    }


def _connect():
    import psycopg  # importación perezosa: en Windows local no hace falta instalarlo

    url = database_url()
    kwargs: dict = {"connect_timeout": 15, "prepare_threshold": None}
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "sslmode=" not in (parsed.query or "").lower() and host not in ("", "localhost", "127.0.0.1"):
        kwargs["sslmode"] = "require"
    # prepare_threshold=None asegura compatibilidad con Supabase Transaction/Session Pooler (PgBouncer).
    return psycopg.connect(url, **kwargs)


def restore_if_configured(db_path: Path, *, retries: int = 3, retry_delay: float = 1.0) -> bool:
    """Descarga el último snapshot de Supabase Postgres antes de abrir SQLite. Devuelve True si restauró."""
    global _last_sha, _last_error, _connected_ok, _restored, _restore_failed, _last_saved_listings, _photos_unread
    _restored = False
    _restore_failed = False
    if not enabled():
        _connected_ok = False
        return False
    _photos_unread = True
    db_path.parent.mkdir(parents=True, exist_ok=True)
    attempts = max(1, int(retries))
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            with _connect() as conn:
                with conn.cursor() as cur:
                    _ensure_state_table(cur)
                    conn.commit()
                    cur.execute("SELECT db_gzip, sha256, listings_count FROM hub_cloud_state WHERE slot='primary'")
                    row = cur.fetchone()
                    if not row:
                        cur.execute("SELECT db_gzip, sha256, listings_count FROM hub_cloud_state WHERE slot='backup'")
                        row = cur.fetchone()
                    pictures = _read_photos(cur)
            _connected_ok = True
            _restore_failed = False
            if not row:
                _last_error = None
                print("Supabase Postgres: conectado (BD nueva sin snapshot previo).")
                return False
            blob, expected_sha = bytes(row[0]), str(row[1] or "")
            saved_count = int(row[2] or 0) if len(row) > 2 else 0
            raw = gzip.decompress(blob)
            if not raw.startswith(b"SQLite format 3\x00"):
                raise RuntimeError("Snapshot en Supabase no tiene cabecera SQLite válida.")
            got_sha = hashlib.sha256(raw).hexdigest()
            if expected_sha and got_sha != expected_sha:
                raise RuntimeError("SHA-256 de snapshot en Supabase no coincide.")
            tmp = db_path.with_suffix(".db.restore")
            tmp.write_bytes(raw)
            try:
                with contextlib.closing(sqlite3.connect(tmp)) as copy:
                    copy.executemany("INSERT OR IGNORE INTO photo_blobs(key, ctype, data, updated_at) VALUES (?,?,x'',?)", pictures)
                    copy.commit()
            except sqlite3.Error as exc:
                _photos_unread = True
                print(f"Supabase Postgres: no se pudieron cargar las fotos: {exc}")
            # Limpia restos WAL/SHM de un arranque anterior antes de reemplazar el archivo principal.
            for suffix in ("-wal", "-shm"):
                side = Path(str(db_path) + suffix)
                if side.exists():
                    side.unlink(missing_ok=True)
            os.replace(tmp, db_path)
            _last_sha = got_sha
            _last_error = None
            _restored = True
            _last_saved_listings = saved_count
            print(f"Supabase Postgres: BD restaurada ({len(raw) // 1024} KB, gz {len(blob) // 1024} KB, {saved_count} avisos).")
            return True
        except Exception as exc:
            last_exc = exc
            if attempt < attempts:
                wait_s = retry_delay * attempt
                print(f"Supabase Postgres: intento {attempt}/{attempts} falló ({_sanitize_error(exc)}); reintentando en {wait_s:.1f}s…")
                time.sleep(wait_s)
    _connected_ok = False
    _restore_failed = True
    _last_error = _sanitize_error(last_exc or "Error desconocido conectando a Supabase Postgres.")
    print(f"Supabase Postgres: error al restaurar BD tras {attempts} intentos: {_last_error}")
    return False


def _read_photos(cur) -> list[tuple]:
    global _photos_unread
    try:
        cur.execute("SELECT key, ctype, updated_at FROM hub_cloud_photos")
        rows = [tuple(r) for r in cur.fetchall()]
        _photos_unread = False
        return rows
    except Exception as exc:  # sin fotos la app sirve igual: el PC vuelve a mandar las que falten
        print(f"Supabase Postgres: no se pudo leer la lista de fotos: {_sanitize_error(exc)}")
        return []


def load_photos(keys: list[str]) -> dict[str, bytes] | None:
    """Trae fotos del respaldo. None: la base no contestó."""
    global _photos_wait
    if not enabled() or time.monotonic() < _photos_wait:
        return None
    try:
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT key, data FROM hub_cloud_photos WHERE key = ANY(%s)", (keys,))
                return {key: bytes(data) for key, data in cur.fetchall()}
    except Exception as exc:
        _photos_wait = time.monotonic() + 60
        print(f"Supabase Postgres: no se pudieron traer fotos: {_sanitize_error(exc)}")
        return None


def _save_photos(cur, src_conn: sqlite3.Connection, here: dict[str, str]) -> None:
    cur.execute("SELECT key, updated_at FROM hub_cloud_photos")
    there = dict(cur.fetchall())
    new = [k for k, at in here.items() if there.get(k) != at]
    for part in (new[i:i + 20] for i in range(0, len(new), 20)):
        rows = src_conn.execute(
            f"SELECT key, ctype, data, updated_at FROM photo_blobs WHERE length(data) > 0 AND key IN ({','.join('?' * len(part))})", part).fetchall()
        if rows:
            cur.execute(
                f"""INSERT INTO hub_cloud_photos(key, ctype, data, updated_at) VALUES {','.join(['(%s, %s, %s, %s)'] * len(rows))}
                    ON CONFLICT(key) DO UPDATE SET ctype=EXCLUDED.ctype, data=EXCLUDED.data, updated_at=EXCLUDED.updated_at""",
                [value for row in rows for value in tuple(row)],
            )
    gone = [k for k in there if k not in here]
    if gone and not _photos_unread:
        cur.execute("DELETE FROM hub_cloud_photos WHERE key = ANY(%s)", (gone,))


def _snapshot_bytes(src_conn: sqlite3.Connection) -> tuple[bytes, str, int]:
    """Copia consistente de SQLite (sin bloquear lectores), sin las fotos y comprimida con gzip."""
    fd, tmp_name = tempfile.mkstemp(prefix="ghub-snap-", suffix=".db")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        dst = sqlite3.connect(tmp_path)
        try:
            src_conn.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.execute("PRAGMA synchronous=OFF")  # es una copia temporal
            dst.execute("DELETE FROM photo_blobs")
            dst.commit()
            dst.execute("VACUUM")
        finally:
            dst.close()
        raw = tmp_path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        return gzip.compress(raw, compresslevel=6), sha, len(raw)
    finally:
        tmp_path.unlink(missing_ok=True)


def save_now(src_conn: sqlite3.Connection | None = None, *, force: bool = False, allow_empty: bool = False) -> bool:
    """Guarda el estado actual de SQLite en Supabase Postgres de forma atómica."""
    global _last_sha, _last_backup_at, _last_saved_at, _last_error, _connected_ok, _restore_failed, _last_saved_listings, _saved_photos
    if not enabled():
        return False
    if src_conn is None:
        from . import db

        src_conn = db.conn()
    with _lock:
        try:
            local_listings = _count_listings(src_conn)
            # Si falló la restauración al arrancar, nunca sobrescribas automáticamente Supabase
            # con una BD recién creada (solo se desbloquea tras un sync explícito `force=True` con datos).
            if _restore_failed and not (force and (local_listings > 0 or allow_empty)):
                print("Supabase Postgres: guardado automático omitido porque falló la restauración inicial.")
                return False
            blob, sha, raw_size = _snapshot_bytes(src_conn)
            here = dict(src_conn.execute("SELECT key, updated_at FROM photo_blobs").fetchall())
            if not force and sha == _last_sha and here == _saved_photos:
                return False
            with _connect() as conn:
                with conn.cursor() as cur:
                    _ensure_state_table(cur)
                    # Protección anti-borrado: nunca sobrescribir un snapshot remoto con avisos usando 0 avisos.
                    if local_listings == 0 and not allow_empty:
                        cur.execute("SELECT size_bytes, listings_count FROM hub_cloud_state WHERE slot='primary'")
                        remote = cur.fetchone()
                        if remote and (int(remote[1] or 0) > 0 or int(remote[0] or 0) > 180_000):
                            print("Supabase Postgres: protección anti-borrado evitó sobrescribir un snapshot con datos usando 0 avisos.")
                            _connected_ok = True
                            return False
                    _save_photos(cur, src_conn, here)
                    # Cada 30 minutos respalda la versión anterior en el slot `backup`.
                    if time.time() - _last_backup_at >= 1800:
                        cur.execute(
                            """INSERT INTO hub_cloud_state(slot, db_gzip, sha256, size_bytes, listings_count, updated_at)
                               SELECT 'backup', db_gzip, sha256, size_bytes, listings_count, updated_at
                               FROM hub_cloud_state WHERE slot='primary'
                               ON CONFLICT(slot) DO UPDATE SET
                                   db_gzip=EXCLUDED.db_gzip,
                                   sha256=EXCLUDED.sha256,
                                   size_bytes=EXCLUDED.size_bytes,
                                   listings_count=EXCLUDED.listings_count,
                                   updated_at=EXCLUDED.updated_at"""
                        )
                        _last_backup_at = time.time()
                    cur.execute(
                        """INSERT INTO hub_cloud_state(slot, db_gzip, sha256, size_bytes, listings_count, updated_at)
                           VALUES ('primary', %s, %s, %s, %s, NOW())
                           ON CONFLICT(slot) DO UPDATE SET
                               db_gzip=EXCLUDED.db_gzip,
                               sha256=EXCLUDED.sha256,
                               size_bytes=EXCLUDED.size_bytes,
                               listings_count=EXCLUDED.listings_count,
                               updated_at=NOW()""",
                        (blob, sha, raw_size, local_listings),
                    )
                    conn.commit()
            _last_sha, _saved_photos = sha, here
            _last_saved_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _last_saved_listings = local_listings
            _last_error = None
            _connected_ok = True
            _restore_failed = False
            return True
        except Exception as exc:
            _connected_ok = False
            _last_error = _sanitize_error(exc)
            print(f"Supabase Postgres: error al guardar BD: {_last_error}")
            return False


def schedule_save(delay_seconds: float = 1.5) -> None:
    """Agenda un guardado agrupado en segundo plano (evita múltiples subidas en ráfaga)."""
    global _timer
    if not enabled():
        return
    with _lock:
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(delay_seconds, save_now)
        _timer.daemon = True
        _timer.start()
