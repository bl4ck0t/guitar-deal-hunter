"""Persistencia durable en Supabase Postgres para despliegues gratuitos (Render/Docker).

En Render Free el disco del contenedor es efímero (se borra al reiniciar o redesplegar).
Este módulo guarda snapshots comprimidos y consistentes (hot-backup online de SQLite) en una tabla
de Supabase Postgres (`hub_cloud_state`, con slot `primary` y `backup`), de modo que:
- Toda la app usa exactamente el mismo motor SQLite en PC, tests, CI y producción (0 deriva SQL).
- Al iniciar el contenedor en Render, restaura la última BD desde Supabase en ~150 ms.
- Al mutar datos (notas, favoritos, precios, sync desde tu PC), persiste de forma atómica a Supabase.
"""
from __future__ import annotations

import gzip
import hashlib
import os
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

_lock = threading.Lock()
_timer: threading.Timer | None = None
_last_sha: str | None = None
_last_backup_at: float = 0.0
_last_saved_at: str | None = None
_last_error: str | None = None

_DDL = """
CREATE TABLE IF NOT EXISTS hub_cloud_state (
    slot        TEXT PRIMARY KEY,
    db_gzip     BYTEA NOT NULL,
    sha256      TEXT NOT NULL,
    size_bytes  INTEGER NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def database_url() -> str:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def enabled() -> bool:
    return database_url().startswith("postgresql://")


def status() -> dict:
    return {
        "enabled": enabled(),
        "last_saved_at": _last_saved_at,
        "last_error": _last_error,
    }


def _connect():
    import psycopg  # importación perezosa: en Windows local no hace falta instalarlo

    # prepare_threshold=None asegura compatibilidad con Supabase Transaction/Session Pooler (PgBouncer).
    return psycopg.connect(database_url(), connect_timeout=15, prepare_threshold=None)


def restore_if_configured(db_path: Path) -> bool:
    """Descarga el último snapshot de Supabase Postgres antes de abrir SQLite. Devuelve True si restauró."""
    global _last_sha, _last_error
    if not enabled():
        return False
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(_DDL)
                conn.commit()
                cur.execute("SELECT db_gzip, sha256 FROM hub_cloud_state WHERE slot='primary'")
                row = cur.fetchone()
                if not row:
                    cur.execute("SELECT db_gzip, sha256 FROM hub_cloud_state WHERE slot='backup'")
                    row = cur.fetchone()
        if not row:
            _last_error = None
            return False
        blob, expected_sha = bytes(row[0]), str(row[1] or "")
        raw = gzip.decompress(blob)
        got_sha = hashlib.sha256(raw).hexdigest()
        if expected_sha and got_sha != expected_sha:
            raise RuntimeError("SHA-256 de snapshot en Supabase no coincide.")
        tmp = db_path.with_suffix(".db.restore")
        tmp.write_bytes(raw)
        # Limpia restos WAL/SHM de un arranque anterior antes de reemplazar el archivo principal.
        for suffix in ("-wal", "-shm"):
            side = Path(str(db_path) + suffix)
            if side.exists():
                side.unlink(missing_ok=True)
        os.replace(tmp, db_path)
        _last_sha = got_sha
        _last_error = None
        print(f"Supabase Postgres: BD restaurada ({len(raw) // 1024} KB, gz {len(blob) // 1024} KB).")
        return True
    except Exception as exc:
        _last_error = str(exc)
        print(f"Supabase Postgres: error al restaurar BD: {exc}")
        return False


def _snapshot_bytes(src_conn: sqlite3.Connection) -> tuple[bytes, str, int]:
    """Genera un hot-backup consistente de SQLite (sin bloquear lectores) y lo comprime con gzip."""
    fd, tmp_name = tempfile.mkstemp(prefix="ghub-snap-", suffix=".db")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        dst = sqlite3.connect(tmp_path)
        try:
            src_conn.backup(dst)
        finally:
            dst.close()
        raw = tmp_path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        return gzip.compress(raw, compresslevel=6), sha, len(raw)
    finally:
        tmp_path.unlink(missing_ok=True)


def save_now(src_conn: sqlite3.Connection | None = None, *, force: bool = False) -> bool:
    """Guarda el estado actual de SQLite en Supabase Postgres de forma atómica."""
    global _last_sha, _last_backup_at, _last_saved_at, _last_error
    if not enabled():
        return False
    if src_conn is None:
        from . import db

        src_conn = db.conn()
    with _lock:
        try:
            blob, sha, raw_size = _snapshot_bytes(src_conn)
            if not force and sha == _last_sha:
                return False
            with _connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(_DDL)
                    # Cada 30 minutos respalda la versión anterior en el slot `backup`.
                    if time.time() - _last_backup_at >= 1800:
                        cur.execute(
                            """INSERT INTO hub_cloud_state(slot, db_gzip, sha256, size_bytes, updated_at)
                               SELECT 'backup', db_gzip, sha256, size_bytes, updated_at
                               FROM hub_cloud_state WHERE slot='primary'
                               ON CONFLICT(slot) DO UPDATE SET
                                   db_gzip=EXCLUDED.db_gzip,
                                   sha256=EXCLUDED.sha256,
                                   size_bytes=EXCLUDED.size_bytes,
                                   updated_at=EXCLUDED.updated_at"""
                        )
                        _last_backup_at = time.time()
                    cur.execute(
                        """INSERT INTO hub_cloud_state(slot, db_gzip, sha256, size_bytes, updated_at)
                           VALUES ('primary', %s, %s, %s, NOW())
                           ON CONFLICT(slot) DO UPDATE SET
                               db_gzip=EXCLUDED.db_gzip,
                               sha256=EXCLUDED.sha256,
                               size_bytes=EXCLUDED.size_bytes,
                               updated_at=NOW()""",
                        (blob, sha, raw_size),
                    )
                    conn.commit()
            _last_sha = sha
            _last_saved_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _last_error = None
            return True
        except Exception as exc:
            _last_error = str(exc)
            print(f"Supabase Postgres: error al guardar BD: {exc}")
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
