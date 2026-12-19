import re
from urllib.parse import urlparse

from . import facebook, mercadolibre
from .common import SourceBlocked

SCRAPERS = {"facebook": facebook, "mercadolibre": mercadolibre}


def parse_capture(url: str, html: str) -> list[dict]:
    """Interpreta una página enviada por la extensión del navegador."""
    try:
        parsed = urlparse(url)
    except ValueError:
        parsed = None
    host = (parsed.hostname or "").lower().rstrip(".") if parsed else ""
    if not parsed or parsed.scheme != "https":
        raise ValueError("La captura debe venir de una página HTTPS autorizada.")
    if host == "facebook.com" or host.endswith(".facebook.com"):
        return facebook.parse_page(url, html)
    if re.fullmatch(r"(?:[a-z0-9-]+\.)*mercadoli[bv]re\.(?:cl|com(?:\.[a-z]{2})?)", host):
        return mercadolibre.parse_page(url, html)
    raise ValueError("Solo se aceptan páginas de Facebook Marketplace o Mercado Libre.")


__all__ = ["SCRAPERS", "SourceBlocked", "parse_capture"]
