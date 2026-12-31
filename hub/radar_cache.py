"""Respuestas del radar por revisión de SQLite y consulta exacta.

IndexedDB conserva el listado en el dispositivo. Este índice en memoria solo necesita
las huellas de versiones anteriores para enviar altas, modificaciones y el orden
vigente. La versión (ETag) sale del contenido y en la nube las huellas se guardan en la
base: el servidor gratuito se duerme a cada rato y eso no debe costar otra descarga completa.
"""
from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from fastapi import Request, Response

from . import config, db, deal

UNSEEN_DAYS = 7  # un aviso de Mercado Libre que no aparece hace más que esto puede haberse vendido


def resource_id(request: Request) -> str:
    key = request.url.path.encode() + b"?" + request.scope["query_string"]
    return hashlib.sha256(key).hexdigest()[:16]


def etag(resource: str, revision: str) -> str:
    return f'W/"{config.APP_VERSION}-{revision}-{resource}"'


_DIGEST = 8  # bytes por huella


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


@dataclass(frozen=True)
class _Snapshot:
    body: bytes
    order: bytes = b""
    # Cada par contiene la huella y el tamaño exacto en bytes de una ficha del array.
    index: tuple[tuple[bytes, int], ...] = ()

    def tag(self, resource: str) -> str:
        return f'W/"{hashlib.sha256(self.body).hexdigest()[:24]}-{resource}"'

    @property
    def cost(self) -> int:
        # Cota conservadora para las tuplas, tamaños y huellas además de los bytes de JSON.
        return len(self.body) + len(self.order) + 256 * len(self.index)

    def delta(self, base: str, known: frozenset[bytes]) -> bytes | None:
        prefix = b'{"base":' + _json(base) + b',"order":' + self.order + b',"upserts":['
        start = 1  # el primer byte de body es '['
        size = len(prefix) + 2
        changed = []
        for digest, length in self.index:
            if digest not in known:
                size += length + 1
                if size >= len(self.body):
                    return None
                changed.append(self.body[start:start + length])
            start += length + 1
        if size >= len(self.body):
            return None
        return prefix + b",".join(changed) + b"]}"


def _listings(query: dict) -> _Snapshot:
    from . import scout

    rows = db.list_listings(**query)
    if not query.get("discarded"):  # Floyds y pastillas viajan en la misma lista; la pantalla los pone en su pestaña
        rows += [{**l, "ai": None, "ai_score": None} for l in db.list_listings(**query, hardware=True)]
    scout.annotate(rows)
    settings = db.get_settings()
    for r in rows:  # las puntuadas ya lo traen en su análisis
        if not (r.get("ai") or {}).get("parts") and (swap := deal.of(r, settings)):
            r["trato"] = swap
    old = (date.today() - timedelta(days=UNSEEN_DAYS)).isoformat()
    for r in rows:  # cambian en cada búsqueda y la pantalla no los usa: sin esto el celular baja cientos de avisos iguales
        seen = str(r.pop("last_seen", None) or "")[:10]
        if r.get("source") == "mercadolibre" and seen and seen <= old:
            r["sin_ver"] = seen  # solo se revisa cuando recorres Mercado Libre: hace rato que nadie confirma que siga a la venta
        r.pop("queries", None)
    ids = [r["id"] for r in rows]
    if not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
        return _Snapshot(_json(rows))
    # Serializamos cada ficha una sola vez y descartamos los objetos Python grandes.
    encoded = [_json(row) for row in rows]
    index = tuple((hashlib.sha256(row).digest()[:_DIGEST], len(row)) for row in encoded)
    return _Snapshot(b"[" + b",".join(encoded) + b"]", _json(ids), index)


class _Cache:
    """Una lectura simultánea por recurso. Los totales y los avisos tienen bloqueos separados."""

    def __init__(self, *, max_bytes: int, max_entries: int = 8, max_history: int = 12):
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.max_history = max_history
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[str, str, _Snapshot]] = OrderedDict()  # revisión, ETag, respuesta
        self._history: OrderedDict[tuple[str, str], frozenset[bytes]] = OrderedDict()
        self._bytes = 0

    def _save(self, resource: str, revision: str, tag: str, snapshot: _Snapshot) -> None:
        if snapshot.cost > self.max_bytes:
            return
        if old := self._entries.pop(resource, None):
            self._bytes -= old[2].cost
        self._entries[resource] = revision, tag, snapshot
        self._bytes += snapshot.cost
        while len(self._entries) > self.max_entries or self._bytes > self.max_bytes:
            self._bytes -= self._entries.popitem(last=False)[1][2].cost
        # Hasta 12 × 5000 huellas. No retenemos los títulos, fotos ni notas de versiones previas.
        if snapshot.order and len(snapshot.index) <= 5000:
            self._history[resource, tag] = frozenset(digest for digest, _ in snapshot.index)
            while len(self._history) > self.max_history:
                self._history.popitem(last=False)

    def _known(self, resource: str, base: str) -> frozenset[bytes] | None:
        if (known := self._history.get((resource, base))) is not None:
            return known
        if not config.IS_CLOUD or not base.endswith(f'-{resource}"') or not (blob := db.radar_digests(base)):
            return None
        return frozenset(blob[i:i + _DIGEST] for i in range(0, len(blob), _DIGEST))

    def response(self, request: Request, build: Callable[[], _Snapshot]) -> Response:
        resource = resource_id(request)
        base = request.headers.get("if-none-match") if request.headers.get("x-radar-delta") == "1" else None
        with self._lock:
            revision = db.data_revision()
            entry = self._entries.get(resource)
            if entry and entry[0] == revision:
                self._entries.move_to_end(resource)
                _, tag, snapshot = entry
            else:
                snapshot = build()
                if revision != db.data_revision():
                    # Se guardó algo durante la consulta. No vincular una respuesta mixta a un ETag.
                    return Response(snapshot.body, media_type="application/json", headers={"Cache-Control": "private, no-store"})
                tag = snapshot.tag(resource)
                if config.IS_CLOUD and snapshot.index and db.radar_digests(tag) is None:
                    revision = db.save_radar_digests(tag, b"".join(d for d, _ in snapshot.index), revision) or revision
                self._save(resource, revision, tag, snapshot)
            known = self._known(resource, base) if base and base != tag else None

        headers = {"ETag": tag, "Vary": "Accept-Encoding, X-Radar-Delta"}
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers={**headers, "Cache-Control": "private, no-cache"})
        if known is not None and snapshot.order and (partial := snapshot.delta(base, known)):
            # Solo IndexedDB debe aplicar el delta. Una caché intermedia nunca debe servirlo como array.
            headers.update({"X-Radar-Delta": "1", "Cache-Control": "private, no-store"})
            return Response(partial, media_type="application/json", headers=headers)
        return Response(snapshot.body, media_type="application/json", headers=headers)


_rows = _Cache(max_bytes=32 * 1024 * 1024)
_totals = _Cache(max_bytes=64 * 1024, max_history=0)


def read_listings(request: Request, **query) -> Response:
    return _rows.response(request, lambda: _listings(query))


def read_stats(request: Request, scope: str) -> Response:
    return _totals.response(request, lambda: _Snapshot(_json(db.stats(scope=scope))))
