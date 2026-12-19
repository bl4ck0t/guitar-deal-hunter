"""Lee saldos de cuota de Google Antigravity CLI (`agy usage --json`) sin gastar tokens."""
from __future__ import annotations

import copy
import json
import math
import subprocess
import threading
import time
from datetime import datetime, timezone

from . import ranker

_CACHE_SECONDS = 90
_MIN_REFRESH_SECONDS = 15
_cache: dict | None = None
_cache_at = 0.0
_cache_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _percent(value) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(max(0.0, min(100.0, number)))


def _window(window_id: str, label: str, remaining_fraction, reset_at=None) -> dict | None:
    try:
        frac = float(remaining_fraction)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(frac):
        return None
    remaining = _percent(frac * 100.0)
    if remaining is None:
        return None
    return {
        "id": window_id,
        "label": label,
        "used_percent": 100 - remaining,
        "remaining_percent": remaining,
        "resets_at": reset_at if isinstance(reset_at, str) else None,
        "window_minutes": 300 if "5h" in window_id else 10080 if "weekly" in window_id else None,
    }


def _friendly_bucket(bucket: dict) -> str:
    window = bucket.get("window") or ""
    if window == "5h":
        return "Sesión · 5 horas"
    if window == "weekly":
        return "Semana"
    return str(bucket.get("name") or window or "Cuota")


def _agy_usage() -> dict:
    exe = ranker.agy_path()
    if not exe:
        return {
            "status": "not_connected",
            "message": "No encontré Antigravity CLI (`agy`). Instálalo o revisa la ruta en Ajustes.",
            "gemini": {"provider": "Google Gemini", "status": "not_connected", "message": "CLI `agy` no encontrada.", "windows": []},
            "claude_google": {"provider": "Claude vía Google", "status": "not_connected", "message": "CLI `agy` no encontrada.", "windows": []},
        }
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [exe, "usage", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            env=ranker._agy_env(),
            creationflags=flags,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {
            "status": "unavailable",
            "message": "No pude consultar la cuota en Antigravity CLI.",
            "gemini": {"provider": "Google Gemini", "status": "unavailable", "message": "Consulta agotada.", "windows": []},
            "claude_google": {"provider": "Claude vía Google", "status": "unavailable", "message": "Consulta agotada.", "windows": []},
        }

    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").lower()
        not_auth = any(k in msg for k in ("login", "auth", "not signed", "unauthenticated"))
        status = "not_connected" if not_auth else "unavailable"
        text = "Inicia sesión en Google desde Ajustes → «Iniciar sesión en Google»." if not_auth else "Antigravity CLI no entregó la cuota."
        return {
            "status": status,
            "message": text,
            "gemini": {"provider": "Google Gemini", "status": status, "message": text, "windows": []},
            "claude_google": {"provider": "Claude vía Google", "status": status, "message": text, "windows": []},
        }

    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        text = "Respuesta inesperada de `agy usage`."
        return {
            "status": "unavailable",
            "message": text,
            "gemini": {"provider": "Google Gemini", "status": "unavailable", "message": text, "windows": []},
            "claude_google": {"provider": "Claude vía Google", "status": "unavailable", "message": text, "windows": []},
        }

    groups = ((payload.get("command") or {}).get("data") or {}).get("groups") or []
    gemini = {"provider": "Google Gemini", "plan": "Plan Google", "status": "no_limits", "message": "Sin ventanas reportadas.", "windows": []}
    claude_google = {"provider": "Claude vía Google", "plan": "Cuota 3p Google", "status": "no_limits", "message": "Sin ventanas reportadas.", "windows": []}

    for group in groups:
        name = str(group.get("name") or "").lower()
        target = gemini if "gemini" in name else claude_google if ("claude" in name or "gpt" in name or "3p" in name) else None
        if target is None:
            continue
        windows = []
        for bucket in group.get("buckets") or []:
            w = _window(str(bucket.get("id") or ""), _friendly_bucket(bucket), bucket.get("remaining_fraction"), bucket.get("reset_time"))
            if w:
                windows.append(w)
        # Mostrar primero 5h y luego semanal
        windows.sort(key=lambda w: 0 if "5h" in w["id"] else 1)
        target["windows"] = windows
        target["status"] = "ok" if windows else "no_limits"
        target["message"] = "" if windows else "Sin límites activos."
        if group.get("description") and "Models within" in str(group.get("description")):
            target["models_hint"] = str(group["description"]).split(":", 1)[-1].strip()

    return {"status": "ok", "message": "", "gemini": gemini, "claude_google": claude_google}


def _legacy_status() -> list[dict]:
    """Solo se consulta si el usuario activa el respaldo heredado (fuera del plan Google)."""
    out = []
    try:
        from .db import get_settings
        if not get_settings().get("legacy_cli_fallback", False):
            return out
    except Exception:
        return out
    c_exe = ranker.claude_path()
    out.append({
        "provider": "Claude CLI (respaldo heredado)",
        "status": "ok" if c_exe else "not_connected",
        "message": "CLI instalada (solo se usa si falla Google)." if c_exe else "No encontrada.",
        "windows": [],
    })
    return out


def get_provider_balances(force: bool = False) -> dict:
    """Devuelve cuotas normalizadas de Google Gemini y Claude vía Google; nunca expone credenciales."""
    global _cache, _cache_at
    with _cache_lock:
        age = time.monotonic() - _cache_at
        if _cache is not None and (age < _CACHE_SECONDS and (not force or age < _MIN_REFRESH_SECONDS)):
            return copy.deepcopy(_cache)
        usage = _agy_usage()
        _cache = {
            "updated_at": _now(),
            "status": usage["status"],
            "message": usage["message"],
            "gemini": usage["gemini"],
            "claude_google": usage["claude_google"],
            # Mantenemos claves para clientes antiguos.
            "chatgpt": usage["gemini"],
            "claude": usage["claude_google"],
            "legacy": _legacy_status(),
        }
        _cache_at = time.monotonic()
        return copy.deepcopy(_cache)


def min_remaining(group_key: str, *, allow_stale: bool = True) -> int | None:
    """Porcentaje mínimo restante en las ventanas de `gemini` o `claude_google`. None si no se pudo leer."""
    with _cache_lock:
        snap = copy.deepcopy(_cache) if _cache is not None and (allow_stale or time.monotonic() - _cache_at < _CACHE_SECONDS) else None
    if snap is None:
        try:
            snap = get_provider_balances(force=False)
        except Exception:
            return None
    group = snap.get(group_key) or {}
    if group.get("status") != "ok":
        return None
    vals = [w["remaining_percent"] for w in group.get("windows") or [] if isinstance(w.get("remaining_percent"), int)]
    return min(vals) if vals else None
