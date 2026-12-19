"""Utilidades compartidas por los scrapers: precios, JSON embebido y navegador."""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any, Awaitable, Callable, TypeVar

T = TypeVar("T")


class SourceBlocked(RuntimeError):
    """El sitio pidió login/verificación o negó el acceso. No se intenta eludir."""


class Cancelled(BaseException):
    """El usuario detuvo la tarea. Deriva de BaseException para atravesar los `except Exception`."""


def parse_price(text: str | None) -> int | None:
    """'CLP 1.250.000' / '$450.000' / '450000.00' -> 1250000 / 450000 / 450000."""
    if not text:
        return None
    t = text.strip()
    m = re.search(r"\d[\d.,]*", t)
    if not m:
        return None
    num = m.group(0)
    # Decimales tipo "450000.00" (JSON de Facebook)
    if re.fullmatch(r"\d+[.,]\d{1,2}", num):
        num = re.split(r"[.,]", num)[0]
    digits = re.sub(r"\D", "", num)
    return int(digits) if digits else None


def json_at(html: str, key: str, start: int = 0) -> Any:
    """Decodifica el valor JSON que sigue a la primera aparición de "key": en html."""
    needle = f'"{key}":'
    i = html.find(needle, start)
    if i < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(html, i + len(needle))
        return value
    except ValueError:
        return None


def clean_text(text: str | None, limit: int = 6000) -> str | None:
    if not text:
        return None
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:limit] or None


def run_in_browser_thread(fn: Callable[[], Awaitable[T]]) -> T:
    """Ejecuta una corrutina de Playwright en su propio loop (Proactor en Windows).

    Se llama desde un hilo de trabajo; Playwright necesita subprocesos, que el loop
    Selector de Windows no soporta.
    """
    if os.name == "nt":
        with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
            return runner.run(fn())
    return asyncio.run(fn())


BLOCK_MARKERS = ("/login", "/checkpoint", "/challenge", "account-verification", "/gz/")
