"""Autenticación de sesión (cookies firmadas HttpOnly) y token de sincronización PC ↔ Nube.

- En modo local (`GUITAR_HUB_MODE=local`, por defecto en tu PC) no pide login salvo que configures
  `GUITAR_HUB_AUTH_REQUIRED=1`.
- En modo nube (`GUITAR_HUB_MODE=cloud`, Render) exige login en toda la app (fail-closed) y
  token `X-Hub-Sync-Token` en los endpoints de sincronización PC ↔ Nube.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

from . import config

COOKIE_NAME = "ghub_session"
_EPHEMERAL_SECRET = secrets.token_hex(32)
_rate_lock = threading.Lock()
_login_attempts: dict[str, list[float]] = {}
_RATE_WINDOW = 300.0
_RATE_MAX = 8


def auth_required() -> bool:
    flag = (os.environ.get("GUITAR_HUB_AUTH_REQUIRED") or "").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no") and not config.IS_CLOUD:
        return False
    return config.IS_CLOUD


def configured_username() -> str:
    return (os.environ.get("GUITAR_HUB_USERNAME") or "matias").strip()


def _session_secret() -> bytes:
    raw = (os.environ.get("GUITAR_HUB_SESSION_SECRET") or "").strip()
    if not raw:
        raw = (os.environ.get("GUITAR_HUB_SYNC_TOKEN") or "").strip() or _EPHEMERAL_SECRET
    return raw.encode("utf-8")


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Genera un hash seguro `scrypt$<salt_b64>$<hash_hex>` para usar en `GUITAR_HUB_PASSWORD_HASH`."""
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode('ascii')}${dk.hex()}"


def verify_credentials(username: str, password: str) -> bool:
    expected_user = configured_username()
    if not hmac.compare_digest(username.strip().lower(), expected_user.lower()):
        return False
    pw_hash = (os.environ.get("GUITAR_HUB_PASSWORD_HASH") or "").strip()
    if pw_hash.startswith("scrypt$"):
        parts = pw_hash.split("$")
        if len(parts) != 3:
            return False
        try:
            salt = base64.b64decode(parts[1].encode("ascii"))
            expected = bytes.fromhex(parts[2])
        except ValueError:
            return False
        got = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(got, expected)
    plain = os.environ.get("GUITAR_HUB_PASSWORD") or ""
    if not plain:
        return False  # fail-closed: sin contraseña configurada nadie puede entrar en modo cloud
    return hmac.compare_digest(password.encode("utf-8"), plain.encode("utf-8"))


def check_rate_limit(client_ip: str) -> bool:
    """True si está permitido intentar login; False si excedió 8 intentos en 5 minutos."""
    now = time.time()
    key = client_ip or "unknown"
    with _rate_lock:
        recent = [t for t in _login_attempts.get(key, []) if now - t < _RATE_WINDOW]
        if len(recent) >= _RATE_MAX:
            _login_attempts[key] = recent
            return False
        recent.append(now)
        _login_attempts[key] = recent
        return True


def clear_rate_limit(client_ip: str) -> None:
    with _rate_lock:
        _login_attempts.pop(client_ip or "unknown", None)


def create_session_token(username: str, *, remember: bool = True) -> tuple[str, int]:
    ttl = 30 * 86400 if remember else 86400
    payload = {"u": username, "exp": int(time.time()) + ttl, "n": secrets.token_hex(6)}
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_session_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}", ttl


def verify_session_token(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    expected = hmac.new(_session_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = body + "=" * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if int(data.get("exp") or 0) < int(time.time()):
            return None
        return str(data.get("u") or "") or None
    except Exception:
        return None


def verify_sync_token(presented: str | None) -> bool:
    expected = (os.environ.get("GUITAR_HUB_SYNC_TOKEN") or "").strip()
    if not expected or not presented:
        return False
    return hmac.compare_digest(presented.strip().encode("utf-8"), expected.encode("utf-8"))
