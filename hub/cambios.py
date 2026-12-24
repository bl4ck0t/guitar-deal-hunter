"""Qué vale cuando cambiaste cosas en el PC y en el celular por separado: siempre el cambio más nuevo.

Cada vez que editas o borras algo queda una marca con su hora (`db.mark`). Al sincronizar, los dos lados las comparan con la misma regla:
  - gana la marca más nueva, y lo que borraste no vuelve a aparecer;
  - sin marcas (lo guardado antes de que existieran) manda el PC, sin perder los favoritos, etapas ni notas del celular.
Solo marca lo que haces tú: lo que escriben los agentes sale siempre del PC.

Claves: l:<aviso>:<campo> · n:<nota> · s:<ajuste> · g:<guitarra de Mi setup> · v:<venta> · q:<búsqueda> · t:<permuta> · m:<modelo>
"""
from __future__ import annotations

from typing import Any, Callable

FIELDS = ("favorite", "hidden", "hidden_why", "stage", "kind_user", "seen")  # lo que tú pones o corriges en un aviso


def query_key(query: str | None) -> str:
    return " ".join(str(query or "").lower().split())


class Marks:
    """Las marcas del celular y las del PC. {clave: [hora, borrado]}"""

    def __init__(self, phone: dict | None, pc: dict | None):
        self.phone, self.pc = phone or {}, pc or {}

    def from_phone(self, key: str) -> bool:
        """¿Lo último que se hizo con esto fue en el celular?"""
        return str((self.phone.get(key) or [""])[0]) > str((self.pc.get(key) or [""])[0])

    def known(self, key: str) -> bool:
        return key in self.phone or key in self.pc

    def gone(self, key: str) -> bool:
        return bool(((self.phone if self.from_phone(key) else self.pc).get(key) or ["", 0])[1])

    def news(self, kind: str) -> list[str]:
        """Lo de ese tipo que cambió en el celular y el PC no tiene todavía."""
        return [k[2:] for k in self.phone if k.startswith(kind + ":") and self.from_phone(k)]

    def dead_notes(self) -> set[str]:
        return {k[2:] for side in (self.phone, self.pc) for k, v in side.items() if k.startswith("n:") and v[1]}

    def merge(self, kind: str, pc: list[dict], phone: list[dict], key: Callable[[dict], Any]) -> list[dict]:
        """La lista del PC con los cambios más nuevos del celular: lo que editó, lo que agregó y sin lo que borró."""
        theirs, out = {str(key(x)): x for x in phone}, []
        for x in pc:
            k = str(key(x))
            if not self.from_phone(f"{kind}:{k}"):
                out.append(x)
            elif not self.gone(f"{kind}:{k}"):
                out.append(theirs.get(k, x))
        have = {str(key(x)) for x in pc}
        return out + [x for k, x in theirs.items() if k not in have and self.from_phone(f"{kind}:{k}") and not self.gone(f"{kind}:{k}")]
