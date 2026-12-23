"""Cola durable de un solo turno. El PC consulta por HTTPS saliente y solo acepta operaciones fijas."""
from __future__ import annotations

import json
import secrets
import threading
import time
from urllib.parse import urlsplit

import httpx

from . import ai_bridge, config, db, jobs, photos, ranker, scout, sync

_KINDS = {"refresh": "Buscar desde el celular", "recheck": "Revisar vigentes", "identify": "Investigar oportunidades"}
_KEY = "_mobile_radar_job_v1"
_FIELDS = ("new", "found", "ranked", "reviewed", "identified", "priced", "fb_checked", "fb_sold", "fb_price_changed")
_stop = threading.Event()
_worker = None
_lock = threading.RLock()
_last_pc = None
_last_job = None


def _write(job):
    global _last_job
    with db._lock:
        conn = db.conn()
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (_KEY, json.dumps(job)))
        db._commit(conn)
        _last_job = (conn, job)
    return job


def _read():
    global _last_job
    with db._lock:
        conn = db.conn()
        if not _last_job or _last_job[0] is not conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (_KEY,)).fetchone()
            _last_job = (conn, json.loads(row[0]) if row else None)
        job = _last_job[1]
    if job and job.get("expires", 0) <= time.time() and job["status"] in ("queued", "reserved", "running"):
        deadline = job["created"] + 12 * 3600
        if job["status"] == "reserved" and deadline > time.time():
            return _write({**job, "status": "queued", "expires": deadline})
        return _write({**job, "status": "expired"})
    return job


def status():
    with _lock:
        job = _read()
        public = {k: v for k, v in job.items() if k not in ("lease", "expires")} if job else None
        return {"online": _last_pc is not None and time.monotonic() - _last_pc < 75, "job": public}


def enqueue(kind):
    if kind not in _KINDS:
        raise ValueError("Operación no admitida")
    with _lock:
        job = _read()
        if job and job["status"] in ("queued", "reserved", "running"):
            if job["kind"] != kind:
                raise RuntimeError("Ya hay otra solicitud pendiente en el PC.")
            return status()
        now = int(time.time())
        _write({"id": secrets.token_hex(12), "kind": kind, "status": "queued", "created": now, "expires": now + 12 * 3600})
        return status()


def cancel():
    with _lock:
        job = _read()
        if job and job["status"] in ("queued", "reserved"):
            _write({**job, "status": "cancelled"})
        return status()


def poll(*, search, ai, idle):
    global _last_pc
    with _lock:
        _last_pc = time.monotonic() if search else None
        ai_bridge.heartbeat(ai and idle)
        if not idle:
            return {}
        if ai and (turn := ai_bridge.take()):
            return {"ai": turn}
        if search and (job := _read()) and job["status"] == "queued":
            reserved = _write({**job, "status": "reserved", "lease": secrets.token_hex(16), "expires": time.time() + 60})
            return {"search": {k: reserved[k] for k in ("kind", "lease")}}
        return {}


def report(lease, state, counts):
    global _last_pc
    with _lock:
        job = _read()
        if not job or not lease or job.get("lease") != lease:
            return False
        _last_pc = time.monotonic()
        # El dueño del turno puede retomarlo si venció por un reinicio del servidor o un corte de red.
        if state == "running" and job["status"] in ("reserved", "running", "expired"):
            # Renovación en RAM para no reescribir la BD mientras busca. Tras reinicio caduca en minutos.
            if job["status"] != "running":
                _write({**job, "status": state, "expires": time.time() + 180})
            else:
                job["expires"] = time.time() + 180
            return True
        if state in ("done", "error", "blocked", "partial") and job["status"] in ("running", "expired"):
            result = {k: max(0, int(counts.get(k) or 0)) for k in _FIELDS}
            _write({**job, "status": state, "result": result, "finished": int(time.time())})
            return True
        return False


def _run(kind, log, destination):
    # El pedido solo dice qué tarea correr, nunca qué buscar ni qué dirección abrir: eso sale de las búsquedas guardadas.
    if not db.get_settings().get("mobile_refresh_enabled") or kind not in _KINDS:
        raise RuntimeError("Control desde el celular desactivado.")
    if kind == "refresh":
        if not any(s["enabled"] and "facebook" in s["sources"] for s in db.list_searches()):
            raise RuntimeError("Activa al menos una búsqueda de Facebook en el PC.")
        counts = jobs.refresh(log, auto_sync=False)
    elif kind == "recheck":
        counts = jobs.sync_freshness(log, include_reverb=False)
    else:
        counts = scout.investigate(log)
    jobs.check_cancel()
    if not db.get_settings().get("mobile_refresh_enabled"):
        raise RuntimeError("Se desactivó la sincronización móvil durante la tarea.")
    sync.sync_with_cloud(log, radar_only=True, destination=destination)
    return counts


def _process(client, base, settings):
    search = settings.get("mobile_refresh_enabled") is True
    ai = (settings.get("cloud_ai_bridge") is True and settings.get("llm_provider") == "smart"
          and ((settings.get("chatgpt_enabled") is True and ranker.codex_available() and bool(ranker.codex_path()))
               or (settings.get("claude_enabled") is True and ranker.claude_available())))
    idle = not jobs.busy()
    work = client.post(base + "/poll", json={"search": search, "ai": ai, "idle": idle}).raise_for_status().json()
    if not idle:
        return
    if ai and (turn := work.get("ai")):
        answer = {}
        try:
            if db.get_settings().get("cloud_ai_bridge") and not jobs.busy():
                answer = ai_bridge.answer(turn)
        finally:
            client.post(base + "/answer", json={"job_id": turn["id"], **answer}).raise_for_status()
    elif search and (req := work.get("search")) and req.get("kind") in _KINDS:
        kind, lease = req["kind"], req["lease"]
        if not client.post(base + "/report", json={"lease": lease, "state": "running"}).raise_for_status().json().get("ok"):
            return
        state, counts = "error", {}
        try:
            task = jobs.start("mobile", _KINDS[kind], lambda log: _run(kind, log, sync.cloud_configured(settings)))
            next_beat = time.monotonic() + 25
            while task["status"] == "running":
                if _stop.wait(1):
                    return
                if time.monotonic() >= next_beat:
                    next_beat = time.monotonic() + 25
                    try:
                        client.post(base + "/report", json={"lease": lease, "state": "running"}).raise_for_status()
                    except httpx.HTTPError:
                        pass
            if task["status"] == "done":
                result = task["result"] or {}
                counts = {k: int(result.get(k) or 0) for k in _FIELDS}
                state = "blocked" if result.get("blocked") else "partial" if result.get("claude_error") or result.get("search_errors") else "done"
        finally:
            for delay in (0, 3, 10):
                if _stop.wait(delay):
                    break
                try:
                    client.post(base + "/report", json={"lease": lease, "state": state, "counts": counts}).raise_for_status()
                    break
                except httpx.HTTPError:
                    continue


def _loop():
    previous, settings = None, {}
    while not _stop.wait(1):
        delay = 12
        try:
            revision = db.data_revision()
            if previous != revision:
                settings = db.get_settings()
                previous = revision
            if settings.get("mobile_refresh_enabled") is True or settings.get("cloud_ai_bridge") is True:
                url, token = sync.cloud_configured(settings)
                target = urlsplit(url)
                if token and target.scheme == "https" and target.hostname and not (target.username or target.password or target.query or target.fragment):
                    with httpx.Client(headers={"X-Hub-Sync-Token": token}, verify=photos._ssl_context(),
                                      follow_redirects=False, timeout=25) as client:
                        _process(client, url + "/api/sync/worker", settings)
                    delay = 6 if settings.get("cloud_ai_bridge") else 25
        except Exception:
            # No exponer credenciales, mensajes ni datos de tareas a otros clientes.
            delay = 20
        _stop.wait(delay)


def start():
    global _worker
    if config.IS_CLOUD or (_worker and _worker.is_alive()):
        return
    _stop.clear()
    _worker = threading.Thread(target=_loop, daemon=True, name="guitar-hub-mobile")
    _worker.start()


def stop():
    _stop.set()
