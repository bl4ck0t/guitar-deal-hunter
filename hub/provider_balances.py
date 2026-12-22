"""Saldos de Google Antigravity y metadatos locales de cuota de Codex."""
from __future__ import annotations

import copy
import json
import math
import mmap
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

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


_CODEX_MAX_AGE = 6 * 3600
_CODEX_EVENT = re.compile(
    rb'\s*\{\s*"timestamp"\s*:\s*"([0-9TtZz:+.-]{10,40})"\s*,\s*'
    rb'"type"\s*:\s*"event_msg"\s*,\s*"payload"\s*:\s*\{\s*"type"\s*:\s*"token_count"\s*,'
)
_CODEX_LIMITS = re.compile(rb'"rate_limits"\s*:\s*(\{(?:[^{}\n]|\{[^{}\n]*\})*\})')
_codex_lock = threading.Lock()
_codex_saved: tuple[Path, float, tuple[float, dict] | None] | None = None


def _codex_enabled() -> bool:
    try:
        from . import config, db
        if config.IS_CLOUD:
            return False
        settings = db.get_settings()
        return settings.get("llm_provider") == "smart" and settings.get("chatgpt_enabled") is True
    except Exception:
        return False


def _codex_sample(home: Path, now: float) -> tuple[float, dict] | None:
    """Solo extrae fecha y rate_limits de eventos token_count. Nunca carga el texto de una conversación."""
    recent = []
    for path in (home / "sessions").glob("[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9]/rollout-*.jsonl"):
        try:
            modified = path.stat().st_mtime
            if modified >= now - _CODEX_MAX_AGE and not path.is_symlink() and path.is_file():
                recent.append((modified, path))
        except OSError:
            continue
    newest = None
    for _, path in sorted(recent, reverse=True)[:12]:
        try:
            with path.open("rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if not size:
                    continue
                step = mmap.ALLOCATIONGRANULARITY
                offset = max(0, size - 512 * 1024) // step * step
                # Buscar en bytes evita decodificar mensajes. Solo se deserializa el objeto de cuota.
                with mmap.mmap(stream.fileno(), size - offset, access=mmap.ACCESS_READ, offset=offset) as data:
                    end = len(data)
                    while end > 0:
                        start = data.rfind(b"\n", 0, end) + 1
                        stop, end = end, start - 1
                        if (offset and start == 0) or stop - start > 8192:
                            continue
                        stamp = _CODEX_EVENT.match(data, start, stop)
                        if not stamp:
                            continue
                        quota = _CODEX_LIMITS.search(data, stamp.end(), stop)
                        if not quota:
                            continue
                        try:
                            dt = datetime.fromisoformat(stamp[1].decode("ascii").replace("Z", "+00:00"))
                            if dt.tzinfo is None or not 0 <= now - dt.timestamp() < _CODEX_MAX_AGE:
                                continue
                            limits = json.loads(quota[1])
                        except (ValueError, OverflowError):
                            continue
                        if limits.get("limit_id") not in (None, "codex"):
                            continue
                        if newest is None or dt.timestamp() > newest[0]:
                            newest = dt.timestamp(), limits
                        break
        except (OSError, ValueError):
            continue
    return newest


def _codex_window(key: str, data: dict, now: float) -> dict | None:
    if not isinstance(data, dict):
        return None
    used = data.get("used_percent")
    end = data.get("resets_at")
    minutes = data.get("window_minutes")
    if type(used) not in (int, float) or not 0 <= used <= 100:
        return None
    if type(end) not in (int, float) or not now < end < 253402300800:
        return None
    if type(minutes) is not int or minutes <= 0:
        return None
    suffix, label = {
        300: ("5h", "Sesión · 5 horas"),
        10080: ("weekly", "Semana"),
    }.get(minutes, (key, f"{minutes} minutos"))
    # El redondeo de 99,9 % no debe bloquear las tareas antes de agotar la cuota.
    used_pct = 100 if used == 100 else min(99, round(used))
    return {
        "id": "codex_" + suffix, "label": label,
        "used_percent": used_pct, "remaining_percent": 100 - used_pct,
        "resets_at": datetime.fromtimestamp(end, timezone.utc).isoformat(timespec="seconds"),
        "window_minutes": minutes,
    }


def _codex_usage(force: bool = False) -> dict:
    """Muestra la última cuota local de la suscripción sin ejecutar ninguna CLI."""
    global _codex_saved
    group = {"provider": "ChatGPT · Codex", "plan": "Suscripción ChatGPT", "status": "unavailable",
             "message": "Sin datos recientes de cuota de Codex.", "windows": []}
    with _codex_lock:
        if not _codex_enabled():
            _codex_saved = None
            group["message"] = "ChatGPT no está habilitado en este dispositivo."
            return group
        try:
            home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            now = time.time()
            if force or not _codex_saved or _codex_saved[0] != home or not 0 <= now - _codex_saved[1] < _MIN_REFRESH_SECONDS:
                _codex_saved = home, now, _codex_sample(home, now)
            sample = _codex_saved[2]
        except (OSError, ValueError, RuntimeError):
            return group
    if not sample or not 0 <= now - sample[0] < _CODEX_MAX_AGE:
        return group
    stamp, limits = sample
    for field in ("primary", "secondary"):
        window = _codex_window(field, limits.get(field), now)
        if window:
            group["windows"].append(window)
    if group["windows"]:
        plan = limits.get("plan_type")
        if plan in ("plus", "pro", "team", "business", "enterprise", "edu"):
            group["plan"] = f"ChatGPT {plan.title()}"
        group.update(status="ok", message="", updated_at=datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds"))
    return group


def codex_quota_exhausted() -> bool:
    """Solo bloquea Codex con una ventana agotada confirmada, reciente y aún vigente."""
    return any(w["remaining_percent"] == 0 for w in _codex_usage()["windows"])


def _claude_status() -> list[dict]:
    """Suscripción de Claude: estado según los avisos de la propia CLI, sin consultas extra ni leer credenciales."""
    try:
        from .db import get_settings
        cfg = get_settings()
    except Exception:
        return []
    if not (cfg.get("legacy_cli_fallback") or (cfg.get("llm_provider") == "smart" and cfg.get("claude_enabled"))):
        return []
    group = {"provider": "Claude · suscripción", "status": "ok", "windows": [], "message": ""}
    if not ranker.claude_path():
        return [{**group, "status": "not_connected", "message": "No encontré la CLI `claude` en este PC."}]
    names = {"five_hour": "Sesión · 5 horas"}
    for kind, info in ranker.claude_quota().items():
        used = info.get("utilization")
        if type(used) in (int, float):
            w = _window("claude_" + kind, names.get(kind, "Semana"), 1 - used,
                        datetime.fromtimestamp(info["resetsAt"], timezone.utc).isoformat(timespec="seconds"))
            if w:
                group["windows"].append(w)
    if not ranker.claude_available():
        group["message"] = "Sin cuota por ahora. Se usan las otras suscripciones."
    else:
        group["message"] = "Disponible. Claude informa el porcentaje solo cuando queda poco."
    return [group]


def get_provider_balances(force: bool = False) -> dict:
    """La lectura de Codex tiene su propia caché y comprueba la activación en cada consulta."""
    global _cache, _cache_at
    with _cache_lock:
        age = time.monotonic() - _cache_at
        if _cache is None or age >= _CACHE_SECONDS or (force and age >= _MIN_REFRESH_SECONDS):
            usage = _agy_usage()
            _cache = {
                "updated_at": _now(),
                "status": usage["status"],
                "message": usage["message"],
                "gemini": usage["gemini"],
                "claude_google": usage["claude_google"],
                "claude": usage["claude_google"],
            }
            _cache_at = time.monotonic()
        result = copy.deepcopy(_cache)
    result["chatgpt"] = _codex_usage(force=force)
    result["legacy"] = _claude_status()
    return result


def min_remaining(group_key: str, *, allow_stale: bool = True) -> int | None:
    """Porcentaje mínimo restante. None si no se pudo leer."""
    if group_key == "chatgpt":
        return min((w["remaining_percent"] for w in _codex_usage()["windows"]), default=None)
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
