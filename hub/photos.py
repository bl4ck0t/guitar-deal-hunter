"""Caché local de fotos.

Las URLs de Facebook vencen a los pocos días; al guardar una copia local las fotos
siguen visibles en el Hub aunque el enlace original expire. Solo se descargan
imágenes de los CDN permitidos en IMAGE_HOSTS.
"""
from __future__ import annotations

import hashlib
import ipaddress
import mimetypes
import os
import re
import socket
import ssl
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from itertools import combinations
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from . import config
from .config import IMAGE_HOSTS, PHOTO_CACHE

EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "image/webp,image/jpeg,image/png,image/gif,*/*;q=0.8",
}
MAX_PHOTO_BYTES = 12 * 1024 * 1024

_key_locks_guard = threading.Lock()
_key_locks: dict[str, threading.Lock] = {}
_failed_urls: dict[str, float] = {}
_FAILED_TTL = 600.0
_queue = ThreadPoolExecutor(8, thread_name_prefix="fotos")
_coming: dict[str, Future] = {}


def _mark_failed(key: str) -> None:
    with _key_locks_guard:
        if len(_failed_urls) > 1000:
            now_t = time.time()
            for k in [k for k, t in _failed_urls.items() if now_t - t > _FAILED_TTL]:
                _failed_urls.pop(k, None)
        _failed_urls[key] = time.time()


def _is_recently_failed(key: str) -> bool:
    with _key_locks_guard:
        ts = _failed_urls.get(key)
        if ts is None:
            return False
        if time.time() - ts > _FAILED_TTL:
            _failed_urls.pop(key, None)
            return False
        return True


def _lock_for(key: str) -> threading.Lock:
    with _key_locks_guard:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


def _ssl_context() -> ssl.SSLContext | bool:
    """Devuelve un contexto SSL tolerante a builds congelados (PyInstaller / certifi / sistema)."""
    cafile = None
    try:
        import certifi
        cand = certifi.where()
        if cand and os.path.isfile(cand):
            cafile = cand
    except Exception:
        cafile = None
    try:
        return ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()
    except OSError:
        # Si ssl.SSLContext.__new__ falla por falta de codex-rejected-cas.pem en un build movido,
        # creamos el contexto C subyacente con las raíces del sistema o certifi.
        raw_cls = getattr(ssl, "_SSLContext", ssl.SSLContext)
        ctx = raw_cls(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        if cafile:
            ctx.load_verify_locations(cafile=cafile)
        else:
            ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)
        return ctx


def allowed(url: str) -> bool:
    try:
        p = urlparse(url)
        port = p.port
    except ValueError:
        return False
    return (p.scheme == "https" and not p.username and not p.password and port in (None, 443)
            and any(p.hostname == h or (p.hostname or "").endswith("." + h) for h in IMAGE_HOSTS))


_ML_ID = re.compile(r"(\d+-ML[A-Z]+\d+_\d+)-[A-Z]\b")


def best(urls) -> list[str]:
    """Cada foto una sola vez y en grande. Mercado Libre entrega la miniatura (70 px) y la ampliada como si fueran dos."""
    out: list[str] = []
    for u in urls or []:
        if not u or not u.startswith("http"):
            continue
        if "mlstatic.com" in u and (m := _ML_ID.search(u)):
            u = f"https://http2.mlstatic.com/D_NQ_NP_2X_{m[1]}-F.webp"
        if u not in out:
            out.append(u)
    return out[:20]


def size(data: bytes) -> tuple[int, int]:
    """Ancho y alto leídos de la cabecera del archivo; (0, 0) si no se reconoce."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8 ":
            return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
        if data[12:16] == b"VP8X":
            return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
        if data[12:16] == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data) and data[i] == 0xFF:
            if data[i + 1] in (0xC0, 0xC1, 0xC2, 0xC3):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    return 0, 0


def _key(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()


def photo_key(url: str) -> str:
    return _key(url)


def _find_cached(key: str) -> tuple[Path, str] | None:
    for ctype, ext in EXT.items():
        if ctype == "image/jpg":
            continue
        p = PHOTO_CACHE / (key + ext)
        if p.exists() and p.stat().st_size > 0:
            return p, ctype
    # En modo nube (Render), las miniaturas sincronizadas desde el PC viven en SQLite (`photo_blobs`).
    try:
        from . import db

        blob = db.get_photo_blob(key)
        if blob:
            data, ctype = blob
            ext = EXT.get(ctype, ".webp")
            PHOTO_CACHE.mkdir(parents=True, exist_ok=True)
            dest = PHOTO_CACHE / (key + ext)
            tmp = dest.with_suffix(dest.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            return dest, ctype
    except Exception:
        pass
    return None


TRADE_HOST = "permuta.local"  # fotos que subiste en Permutas: viven en tu PC, nunca se descargan


def fetch_cached(url: str) -> tuple[Path, str] | None:
    p = urlparse(url) if isinstance(url, str) else None
    if p and p.scheme == "https" and p.hostname == TRADE_HOST:
        m = re.fullmatch(r"/(\d+)/(\d{1,3}\.(?:jpg|png|webp))", p.path)
        if not m:
            return None
        from . import trade

        f = trade.photo_path(int(m[1]), m[2])
        return (f, guess_type(f)) if f and f.is_file() else None
    if not allowed(url):
        return None
    PHOTO_CACHE.mkdir(parents=True, exist_ok=True)
    key = _key(url)
    if hit := _find_cached(key):
        return hit
    if _is_recently_failed(key):
        return None

    with _lock_for(key):
        if hit := _find_cached(key):
            return hit
        if _is_recently_failed(key):
            return None
        current, data, ctype = url, b"", ""
        timeout = httpx.Timeout(5.0, connect=3.0) if config.IS_CLOUD else httpx.Timeout(12.0, connect=5.0)
        try:
            with httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=False, verify=_ssl_context()) as client:
                for _ in range(4):
                    if not allowed(current):
                        _mark_failed(key)
                        return None
                    with client.stream("GET", current) as r:
                        if r.status_code in (301, 302, 303, 307, 308):
                            location = r.headers.get("location")
                            if not location:
                                _mark_failed(key)
                                return None
                            current = urljoin(current, location)
                            continue
                        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                        length = r.headers.get("content-length")
                        if r.status_code != 200 or ctype not in EXT or (length and int(length) > MAX_PHOTO_BYTES):
                            _mark_failed(key)
                            return None
                        chunks = bytearray()
                        for chunk in r.iter_bytes(64 * 1024):
                            chunks.extend(chunk)
                            if len(chunks) > MAX_PHOTO_BYTES:
                                _mark_failed(key)
                                return None
                        data = bytes(chunks)
                        break
        except (httpx.HTTPError, ValueError, OSError):
            _mark_failed(key)
            return None
        if ctype not in EXT or len(data) < 500:
            _mark_failed(key)
            return None
        norm_ctype = "image/jpeg" if ctype == "image/jpg" else ctype
        dest = PHOTO_CACHE / (key + EXT[norm_ctype])
        tmp = dest.with_suffix(dest.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, dest)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return dest, norm_ctype


def fetch_soon(url: str, wait: float = 1.0) -> tuple[Path, str] | None:
    """La foto, si está guardada o llega pronto. Si demora, se sigue bajando por detrás para la próxima vez.

    El navegador abre solo 6 conexiones con la app. Con fotos que no contestan (12 s cada una) quedaban todas ocupadas, y la
    pestaña recién abierta esperaba su turno vacía, como si la app se hubiera pegado."""
    key = _key(url)
    if not allowed(url) or _is_recently_failed(key):
        return fetch_cached(url)  # en estos casos no descarga nada
    if hit := _find_cached(key):
        return hit
    with _key_locks_guard:
        task = _coming.get(key)
        if not task:
            task = _coming[key] = _queue.submit(fetch_cached, url)
            task.add_done_callback(lambda _: _coming.pop(key, None))
    try:
        return task.result(timeout=wait)
    except TimeoutError:
        return None


def thumb(url: str, side: int = 384) -> bytes | None:
    """Miniatura JPEG (lado mayor `side`) para que un agente compare muchas fotos gastando poco."""
    got = fetch_cached(url)
    if not got:
        return None
    path = got[0]
    mini = PHOTO_CACHE / "mini" / f"{_key(str(path))}-{side}.jpg"
    if mini.exists() and mini.stat().st_size:
        return mini.read_bytes()
    try:
        from io import BytesIO
        from PIL import Image
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((side, side))
            buf = BytesIO()
            im.save(buf, "JPEG", quality=72)
    except Exception:
        return None
    mini.parent.mkdir(parents=True, exist_ok=True)
    mini.write_bytes(buf.getvalue())
    return buf.getvalue()


MOSAIC_AREA, MOSAIC_SIDE = 1_150_000, 1560  # lo mayor que los agentes ven sin achicar: más grande cuesta igual y no se ve mejor
PHOTO_AREA = 500_000  # con una o dos fotos no hace falta tanto


def pick_spread(count: int, limit: int) -> list[int]:
    """Qué fotos mostrar si no caben todas: la primera, la última y las del medio repartidas."""
    if count <= limit:
        return list(range(count))
    return sorted({round(k * (count - 1) / (limit - 1)) for k in range(limit)})


def mosaic(urls: list[str], label: str, limit: int = 8) -> tuple[bytes, list[int]] | None:
    """Las fotos de un aviso juntas en una sola imagen, cada una con su número. Un agente paga por superficie:
    ocho fotos así cuestan lo mismo que una. Devuelve (JPEG, números de las fotos que se alcanzaron a ver)."""
    from io import BytesIO
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    shots: list[tuple[int, Image.Image]] = []
    for k in pick_spread(len(urls), limit):
        got = fetch_cached(urls[k])
        try:
            if got:
                with Image.open(got[0]) as im:
                    im.draft("RGB", (1000, 1000))
                    shots.append((k + 1, ImageOps.exif_transpose(im).convert("RGB")))
        except Exception:  # archivo dañado: se sigue con las demás
            continue
    if not shots:
        return None
    head, gap, area = 34, 6, min(MOSAIC_AREA, PHOTO_AREA * len(shots))
    ratio = [im.width / im.height for _, im in shots]

    def layout(cuts: tuple[int, ...]) -> tuple[float, list[tuple[int, int, float]]]:
        """Filas (desde, hasta, alto) del mismo ancho que aprovechan toda la superficie. Vale por su foto más chica."""
        rows = [(a, b, 1 / sum(ratio[a:b])) for a, b in zip([0, *cuts], [*cuts, len(shots)])]
        tall = sum(h for *_, h in rows)
        width = min((area / tall) ** .5, MOSAIC_SIDE, (MOSAIC_SIDE - head) / tall)
        rows = [(a, b, h * (width - gap * (b - a - 1))) for a, b, h in rows]
        return min(h * h * ratio[k] for a, b, h in rows for k in range(a, b)), rows

    inner = range(1, len(shots))
    _, rows = max((layout(c) for r in range(len(shots)) for c in combinations(inner, r)), key=lambda x: x[0])
    placed, y = [], head
    for a, b, h in rows:
        x = 0
        for k in range(a, b):
            w = max(1, int(h * ratio[k]))
            placed.append((*shots[k], x, y, w, int(h)))
            x += w + gap
        y += int(h) + gap
    used = y - gap - head
    canvas = Image.new("RGB", (max(x + w for _, _, x, _, w, _ in placed), head + used), "white")
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=26)
    draw.text((8, 1), label, fill="black", font=font)
    for n, im, x, y, w, h in placed:
        canvas.paste(im.resize((w, h), Image.LANCZOS), (x, y))
        draw.rectangle((x, y, x + (28 if n < 10 else 42), y + 32), fill="black")
        draw.text((x + 6, y), str(n), fill="white", font=font)
    buf = BytesIO()
    canvas.save(buf, "JPEG", quality=80)
    return buf.getvalue(), [n for n, *_ in placed]


def _is_public_https_url(url: str) -> bool:
    """Valida que una URL externa sea HTTPS y apunte solo a IPs públicas (protección SSRF)."""
    try:
        p = urlparse(url)
    except ValueError:
        return False
    if p.scheme != "https" or not p.hostname:
        return False
    host = p.hostname.lower().strip(".")
    if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal")):
        return False
    try:
        infos = socket.getaddrinfo(host, p.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def fetch_web_image(url: str, *, max_bytes: int = 6 * 1024 * 1024, min_long: int = 240, min_short: int = 60, timeout: float = 7.0) -> tuple[bytes, str] | None:
    """Descarga una imagen pública externa (HTTPS + IP pública) para el buscador de fotos de Mi setup."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    current = url
    try:
        with httpx.Client(headers=HEADERS, timeout=httpx.Timeout(timeout, connect=3.5), follow_redirects=False, verify=_ssl_context()) as client:
            for _ in range(4):
                if not _is_public_https_url(current):
                    return None
                with client.stream("GET", current) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location")
                        if not loc:
                            return None
                        current = urljoin(current, loc)
                        continue
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                    if r.status_code != 200 or ctype not in ("image/jpeg", "image/jpg", "image/png", "image/webp"):
                        return None
                    length = r.headers.get("content-length")
                    if length and int(length) > max_bytes:
                        return None
                    chunks = bytearray()
                    for chunk in r.iter_bytes(64 * 1024):
                        chunks.extend(chunk)
                        if len(chunks) > max_bytes:
                            return None
                    data = bytes(chunks)
                    w, h = size(data)
                    if not (w and h):
                        try:
                            from io import BytesIO
                            from PIL import Image

                            with Image.open(BytesIO(data)) as im:
                                w, h = im.size
                        except Exception:
                            return None
                    if max(w, h) < min_long or min(w, h) < min_short:
                        return None
                    norm_ctype = "image/jpeg" if ctype == "image/jpg" else ctype
                    return data, norm_ctype
    except (httpx.HTTPError, ValueError, OSError):
        return None
    return None


def web_thumb(url: str, side: int = 512) -> bytes | None:
    """Miniatura JPEG para el agente de fotos: funciona tanto con CDNs del Hub como con sitios web públicos."""
    if allowed(url):
        got = thumb(url, side)
        if got:
            return got
    key = _key(url)
    mini = PHOTO_CACHE / "web" / f"{key}-{side}.jpg"
    if mini.exists() and mini.stat().st_size:
        return mini.read_bytes()
    if _is_recently_failed("web:" + key):
        return None
    fetched = fetch_web_image(url)
    if not fetched:
        _mark_failed("web:" + key)
        return None
    raw, _ = fetched
    try:
        from io import BytesIO
        from PIL import Image

        with Image.open(BytesIO(raw)) as im:
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (18, 22, 34))
                rgba = im.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[-1])
                im = bg
            else:
                im = im.convert("RGB")
            im.thumbnail((side, side))
            buf = BytesIO()
            im.save(buf, "JPEG", quality=84)
            data = buf.getvalue()
        mini.parent.mkdir(parents=True, exist_ok=True)
        mini.write_bytes(data)
        return data
    except Exception:
        return None


_BAD_IMG_RE = re.compile(
    r"(?:site-?logo|favicon|apple-touch-icon|avatar|profile|sprite|placeholder|no-?image|default-?og|social-?share|"
    r"badge|button|banner|creativecommons|copyright|icon[-_.]|logo[-_.]|/logos?/|/icons?/|pixel\.gif|spacer\.gif)",
    re.I,
)


def _normalize_web_image_url(raw_url: str, page_url: str) -> str:
    """Limpia y sube a alta resolución URLs de wikis (Fandom/MediaWiki) y tiendas sin romper la ruta."""
    u = urljoin(page_url, str(raw_url or "").strip())
    if not u.startswith("https://"):
        return ""
    if u.lower().split("?", 1)[0].endswith((".svg", ".gif", ".ico")):
        return ""
    # Fandom / Wikia sirve miniaturas recortadas tipo /revision/latest/scale-to-width-down/180?...
    if "wikia.nocookie.net" in u.lower():
        u = re.sub(r"/scale-to-width-down/\d+", "/scale-to-width-down/1000", u)
        u = re.sub(r"/smart/width/\d+/height/\d+", "/scale-to-width-down/1000", u)
        u = re.sub(r"/window-crop/[^?]+", "", u)
    return u


def _source_label_for_host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    if "ibanez.fandom.com" in host or "ibanez" in host:
        return "Ibanez Wiki" if "fandom" in host else "Ibanez"
    if "fandom.com" in host:
        sub = host.split(".")[0].capitalize()
        return f"{sub} Wiki"
    if "wikipedia.org" in host or "wikimedia.org" in host:
        return "Wikipedia"
    if "reverb.com" in host:
        return "Reverb"
    if "sweetwater.com" in host:
        return "Sweetwater"
    if "thomann." in host:
        return "Thomann"
    if "musicstore." in host:
        return "Music Store"
    if "guitarcenter.com" in host:
        return "Guitar Center"
    if "equipboard.com" in host:
        return "Equipboard"
    base = host.split(".")[0] if host else "Web"
    return base.capitalize()


def extract_page_images(page_url: str, *, limit: int = 6, timeout: float = 8.0) -> list[dict]:
    """Extrae fotos reales de producto desde cualquier página oficial, wiki o tienda (JSON-LD, infobox, galería, og:image).

    100 % general y protegido contra SSRF: funciona para cualquier marca/modelo que encuentre el agente investigador.
    """
    import json as _json
    from bs4 import BeautifulSoup

    if not isinstance(page_url, str) or not page_url.startswith("https://"):
        return []
    current = page_url.strip()
    html = ""
    try:
        with httpx.Client(
            headers={**HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
            timeout=httpx.Timeout(timeout, connect=4.0),
            follow_redirects=False,
            verify=_ssl_context(),
        ) as client:
            for _ in range(5):
                if not _is_public_https_url(current):
                    return []
                with client.stream("GET", current) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location")
                        if not loc:
                            return []
                        current = urljoin(current, loc)
                        continue
                    ctype = r.headers.get("content-type", "").lower()
                    if r.status_code != 200 or ("html" not in ctype and "xml" not in ctype):
                        return []
                    chunks = bytearray()
                    for chunk in r.iter_bytes(64 * 1024):
                        chunks.extend(chunk)
                        if len(chunks) >= 1_500_000:
                            break
                    html = chunks.decode("utf-8", errors="replace")
                    break
    except (httpx.HTTPError, ValueError, OSError):
        return []
    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    page_title = ""
    h1 = soup.find("h1")
    if h1:
        page_title = re.sub(r"\s+", " ", h1.get_text(" ", strip=True))[:120]
    if not page_title and soup.title:
        page_title = re.sub(r"\s+", " ", soup.title.get_text(" ", strip=True))[:120]
    src_label = _source_label_for_host(current)

    out: list[dict] = []
    seen: set[str] = set()

    def add(raw_u: str, alt: str = "") -> None:
        if len(out) >= limit:
            return
        u = _normalize_web_image_url(raw_u, current)
        if not u or u in seen or _BAD_IMG_RE.search(u):
            return
        seen.add(u)
        out.append({
            "url": u,
            "source": src_label,
            "title": (re.sub(r"\s+", " ", alt).strip() or page_title or src_label)[:140],
            "page_url": current,
        })

    # 1. Infoboxes y figuras principales (Ibanez Wiki, Wikipedia, páginas de especificaciones)
    for box in soup.select("aside.portable-infobox, table.infobox, .pi-image, figure, .mw-parser-output .thumb, .gallery, [class*='product-image'], [class*='gallery']"):
        for im in box.find_all("img"):
            # En wikis Fandom/MediaWiki el <a href="...static.wikia.nocookie.net.../revision/latest"> trae la foto original sin recorte.
            parent_a = im.find_parent("a")
            parent_href = str(parent_a.get("href") or "").strip() if parent_a else ""
            raw = ""
            if parent_href.startswith("https://") and re.search(r"\.(?:jpe?g|png|webp)(?:/revision/|\?|$)", parent_href, re.I):
                raw = parent_href
            if not raw:
                raw = im.get("data-src") or im.get("data-image-src") or im.get("src") or ""
            if not raw and im.get("srcset"):
                raw = str(im["srcset"]).split(",")[-1].strip().split(" ")[0]
            try:
                w = int(str(im.get("width") or "0").rstrip("px"))
                h = int(str(im.get("height") or "0").rstrip("px"))
                # Las guitarras en infobox horizontal pueden medir 270×75px en el atributo HTML pero escalar a 1000×280px.
                if (w and h) and (max(w, h) < 100 or min(w, h) < 35):
                    continue
            except ValueError:
                pass
            add(raw, str(im.get("alt") or im.get("title") or ""))

    # 2. JSON-LD Schema.org (Product / Article / WebPage — estándar en tiendas y catálogos)
    def walk_ld(obj) -> None:
        if len(out) >= limit:
            return
        if isinstance(obj, list):
            for x in obj:
                walk_ld(x)
            return
        if not isinstance(obj, dict):
            return
        img_val = obj.get("image")
        name = str(obj.get("name") or obj.get("headline") or "")
        if isinstance(img_val, str):
            add(img_val, name)
        elif isinstance(img_val, dict) and isinstance(img_val.get("url"), str):
            add(img_val["url"], name)
        elif isinstance(img_val, list):
            for it in img_val[:4]:
                if isinstance(it, str):
                    add(it, name)
                elif isinstance(it, dict) and isinstance(it.get("url"), str):
                    add(it["url"], name)
        if "@graph" in obj:
            walk_ld(obj["@graph"])

    for sc in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw_json = sc.string or sc.get_text() or ""
        if raw_json.strip():
            try:
                walk_ld(_json.loads(raw_json))
            except ValueError:
                continue

    # 3. OpenGraph / Twitter Card (respaldo universal en páginas oficiales y tiendas)
    for sel in ('meta[property="og:image"]', 'meta[property="og:image:secure_url"]', 'meta[name="twitter:image"]'):
        for m in soup.select(sel):
            add(str(m.get("content") or ""), page_title)

    return out[:limit]


def export_webp_thumb(url: str, side: int = 720) -> tuple[str, str, bytes] | None:
    """Genera una miniatura WebP nítida (~25-60 KB) desde caché local para sincronizar fotos al servidor nube."""
    if not allowed(url):
        return None
    key = _key(url)
    # Solo usa fotos ya cacheadas en el PC para que la sincronización sea instantánea.
    hit = None
    for ctype, ext in EXT.items():
        if ctype == "image/jpg":
            continue
        p = PHOTO_CACHE / (key + ext)
        if p.exists() and p.stat().st_size > 0:
            hit = p
            break
    if not hit:
        return None
    data = webp(hit.read_bytes(), side, quality=78, limit=200_000)
    return (key, "image/webp", data) if data else None


def webp(data: bytes, side: int = 1440, quality: int = 82, limit: int = 380_000) -> bytes | None:
    """La foto achicada para viajar entre el PC y el celular."""
    try:
        from io import BytesIO
        from PIL import Image

        with Image.open(BytesIO(data)) as im:
            im = im.convert("RGB")
            im.thumbnail((side, side))
            buf = BytesIO()
            im.save(buf, "WEBP", quality=quality, method=4)
        return buf.getvalue() if 500 <= buf.tell() <= limit else None
    except Exception:
        return None


def keep(key: str, data: bytes) -> None:
    """Una foto que subiste desde el celular. El disco de la nube se borra en cada reinicio: se guarda en la base, y de ahí la baja tu PC."""
    if config.IS_CLOUD and (small := webp(data)):
        from . import db
        db.save_photo_blobs([(key, "image/webp", small)])


def guess_type(path: Path) -> str:
    try:
        head = path.read_bytes()[:12]
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return "image/webp"
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return "image/png"
        if head[:2] == b"\xff\xd8":
            return "image/jpeg"
    except OSError:
        pass
    return mimetypes.guess_type(path.name)[0] or "image/jpeg"
