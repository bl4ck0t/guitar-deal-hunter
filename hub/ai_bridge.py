"""Turno efímero de IA. La sesión de Codex y sus credenciales permanecen en el PC."""
from __future__ import annotations

import json
import secrets
import threading
import time

from . import config, ranker

_TASKS = {"ask", "explain", "final", "identify", "verify"}
_MAX_BYTES = 7_000_000
_lock = threading.Lock()
_last_ready = None
_pending = None


def online():
    return _last_ready is not None and time.monotonic() - _last_ready < 28


def heartbeat(ready: bool) -> None:
    global _last_ready
    _last_ready = time.monotonic() if ready else None


def try_remote(stdin, *, system, schema, images, thinking, timeout, tools, task):
    """En nube, pasar al proveedor normal si el PC no está disponible o no toma el turno."""
    global _pending
    if not config.IS_CLOUD or not online() or tools or task not in _TASKS or len(stdin.encode()) > _MAX_BYTES:
        return None
    seconds = max(1, min(75, timeout))
    job = {"id": secrets.token_hex(16), "stdin": stdin, "system": system, "schema": schema,
           "images": images, "thinking": thinking, "timeout": seconds, "task": task}
    ticket = {"job": job, "picked": threading.Event(), "done": threading.Event(), "response": None}
    with _lock:
        if _pending:
            return None
        _pending = ticket
    try:
        if not ticket["picked"].wait(min(13, seconds)):
            return None
        if not ticket["done"].wait(seconds + 8):
            return None
        return ticket["response"]
    finally:
        with _lock:
            if _pending is ticket:
                _pending = None


def take():
    with _lock:
        if not _pending or _pending["picked"].is_set():
            return None
        _pending["picked"].set()
        return _pending["job"]


def finish(job_id, text, model):
    with _lock:
        if not _pending or _pending["job"]["id"] != job_id or not _pending["picked"].is_set() or _pending["done"].is_set():
            return False
        if text and len(text) <= 200_000:
            _pending["response"] = {"result": text, "_provider": "pc",
                                    "_model": "Vía PC · " + str(model or "ChatGPT")[:96]}
        _pending["done"].set()
        return True


def answer(job):
    """Solo inferencia. No aceptar rutas, comandos, selección de modelo ni herramientas del servidor."""
    if (job.get("task") not in _TASKS or not isinstance(job.get("stdin"), str)
            or len(job["stdin"].encode()) > _MAX_BYTES or not isinstance(job.get("system"), str)
            or len(job["system"]) > 60_000 or len(json.dumps(job.get("schema"))) > 60_000):
        return {}
    # Solo ChatGPT o Claude y sin herramientas: el texto viene de fuera del PC.
    out = ranker._call(job["stdin"], model="", system=job["system"], schema=job.get("schema"),
                       images=job.get("images") is True, thinking=job.get("thinking") is True,
                       timeout=min(75, max(1, int(job["timeout"]))), task=job["task"], only=("gpt", "claude"))
    return {"text": out["result"][:200_000], "model": (ranker.current_provider_label() or out["_model"])[:96]}
