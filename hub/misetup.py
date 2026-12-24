"""«Mi setup»: tus guitarras, ficha técnica, galería de fotos, tasación y roles.

Se guarda en los ajustes (my_guitars). Tasar usa los mismos agentes que las permutas
(investigador + tasador, con lo ya investigado reutilizado); la búsqueda visual de fotos
combina tus avisos del Hub con la API pública oficial de Reverb (0 cuota IA).
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
from pathlib import Path
from typing import Any

import httpx

from . import config, db, deal, fichas, jobs, photos, trade

PERMUTA = ("si", "muy_buena", "no")  # sí / solo por una oferta muy buena / no
TIPOS = ("guitarra", "equipo")  # un equipo (pedalera, amplificador) sirve para permutar: no cubre roles ni se investiga como guitarra
EDITABLE = (
    "tipo",
    "marca",
    "modelo",
    "anio",
    "acabado",
    "origen",
    "cuerdas",
    "puente",
    "pastillas",
    "estuche",
    "serial",
    "estado",
    "notas",
    "permuta",
    "valor_manual",
    "valor_permuta",
    "venta",
    "precio_venta",
)
VALUED = (
    "key",
    "valor_clp",
    "valor_ejemplar",
    "certeza",
    "respaldo",
    "avisos_chile",
    "foto",
    "nombre",
    "specs",
    "tasada_at",
)
_OWN_PHOTO_RE = re.compile(r"^[0-9a-f]{8}(?:_[0-9a-f]{6})?\.(?:jpg|png|webp)$")
_PARTS_EXCLUDE = re.compile(
    r"\b(?:neck only|body only|pickups? only|humbucker|case only|gig ?bag|bridge only|tremolo arm|pickguard|knob|strap|"
    r"bass guitar|acoustic|manual|catalog|brochure|poster|t-shirt|shirt|collection|wall of|lot of|bundle|headstock only|"
    r"fretboard only|truss rod|tuner|tuning keys|wiring|potentiometer)\b",
    re.I,
)
_QUERY_FILLER = re.compile(
    r"\b(?:bar[ií]tona?s?|el[eé]ctricas?|guitarras?|negras?|blancas?|rojas?|azules?|usadas?|nuevas?)\b",
    re.I,
)
_PREFERRED_DOMAINS = (
    "wikia.nocookie.net", "fandom.com", "ibanez.com", "gibson.com", "fender.com",
    "images.reverb.com", "rvb-img.reverb.com", "sweetwater.com", "thomann.de",
    "guitarcenter.com", "andertons.co.uk", "musicstore.de", "wikimedia.org",
)
_PREVIEW_LOCK = __import__("threading").Lock()
_PREVIEW_URLS: dict[str, str] = {}


def _register_preview(url: str) -> str:
    tok = __import__("hashlib").sha1(url.encode("utf-8")).hexdigest()[:16]
    with _PREVIEW_LOCK:
        if len(_PREVIEW_URLS) > 300:
            for k in list(_PREVIEW_URLS)[:100]:
                _PREVIEW_URLS.pop(k, None)
        _PREVIEW_URLS[tok] = url
    return tok


def preview_bytes(token: str) -> bytes | None:
    if not re.fullmatch(r"[0-9a-f]{16}", token or ""):
        return None
    with _PREVIEW_LOCK:
        url = _PREVIEW_URLS.get(token)
    if not url:
        return None
    return photos.web_thumb(url, 480)


def _title_matches_guitar(title: str, marca: str, modelo: str, query: str = "") -> bool:
    """Filtro estricto de relevancia: descarta modelos ajenos, cajas huecas al azar o partes sueltas."""
    from .relevance import normalize

    t = normalize(title or "")
    if not t or _PARTS_EXCLUDE.search(title or ""):
        return False
    flat = t.replace(" ", "").replace("-", "")

    target = normalize(query or f"{marca} {modelo}")
    target = re.sub(r"\s+", " ", _QUERY_FILLER.sub("", target)).strip()
    brand = normalize(marca or "").split(" ")[0] if marca else ""

    raw_tokens = [w for w in re.findall(r"[a-z0-9]+", target) if len(w) >= 2]
    model_tokens = [w for w in raw_tokens if w != brand and w not in ("electric", "guitar", "series", "std")]
    codes = [w for w in model_tokens if re.search(r"\d", w) and len(w) >= 3]

    if brand and len(brand) >= 3 and brand not in t:
        return False

    if codes:
        for code in codes:
            stem = re.sub(r"^([a-z]{1,5}\d{2,4})[a-z0-9]*$", r"\1", code)
            if code in flat or (len(stem) >= 4 and stem in flat):
                return True
        return False

    sig = [w for w in model_tokens if len(w) >= 3]
    if not sig:
        return True
    return all(w in t for w in sig[:3])


def _seed(settings: dict) -> list[dict]:
    """Primera vez: arma el setup con lo que dice tu perfil (YA TENGO y MIS PROPIOS AVISOS). Después lo editas tú."""
    text = settings.get("buyer_profile") or ""
    m = re.search(r"YA TENGO[^:]*:\s*([^\n]+)", text)
    names = [n.strip(" .") for n in re.split(r",| y ", m[1]) if n.strip(" .")] if m else []
    out = []
    for n in names:
        brand, _, model = n.partition(" ")
        g = {
            "id": secrets.token_hex(4),
            "marca": brand,
            "modelo": model or brand,
            "estado": 8,
            "notas": "",
            "permuta": "no",
            "venta": False,
            "precio_venta": 0,
        }
        ads = (
            re.search(re.escape(model or brand) + r"[^$\n]{0,40}\$\s*([\d.]+)", text.split("MIS PROPIOS AVISOS", 1)[-1])
            if "MIS PROPIOS AVISOS" in text
            else None
        )
        if ads:
            g.update(venta=True, precio_venta=int(ads[1].replace(".", "")))
        out.append(g)
    return out


def guitars() -> list[dict]:
    s = db.get_settings()
    if s.get("my_guitars") is None:
        db.update_settings({"my_guitars": _seed(s)})
        s = db.get_settings()
    return s["my_guitars"]


PHOTO_FIELDS = ("fotos_propias", "foto_propia", "cover_mode", "foto_auto")


def _store(gs: list[dict], *, yours: bool = True) -> None:
    """Guarda tu setup. Lo que cambiaste tú queda marcado con su hora, para que al sincronizar gane lo más nuevo.
    En la nube todo cambio parte de algo que tocaste en el celular; en el PC, los agentes no marcan (`yours=False`)."""
    def told(g: dict) -> list:
        return [g.get(k) or None for k in (*EDITABLE, *PHOTO_FIELDS)]
    old = {g["id"]: g for g in db.get_settings().get("my_guitars") or []}
    if not yours:  # una tarea larga no revive lo que vendiste o borraste mientras corría, ni pisa lo que agregaste
        have = {g["id"] for g in gs}
        gs = [g for g in gs if g["id"] in old] + [g for i, g in old.items() if i not in have]
    db.update_settings({"my_guitars": gs})
    if yours or config.IS_CLOUD:
        db.mark(*(f"g:{g['id']}" for g in gs if g["id"] not in old or told(g) != told(old[g["id"]])))
        db.mark(*(f"g:{i}" for i in old.keys() - {g["id"] for g in gs}), gone=True)


def adopt(theirs: list[dict], changed: set[str], gone: set[str]) -> None:
    """Trae al PC lo que hiciste con tu setup en el celular. Las tasaciones y fichas de este PC se conservan."""
    mine, new, out = guitars(), {g["id"]: g for g in theirs if g.get("id") in changed}, []
    for g in [*mine, *(x for i, x in new.items() if i not in {m["id"] for m in mine})]:
        if g["id"] in gone:
            continue
        if it := new.get(g["id"]):
            newer = str(it.get("tasada_at") or "") > str(g.get("tasada_at") or "")
            fresh = _normalize_guitar(it, {**g, **({k: it[k] for k in VALUED if k in it} if newer else {})})
            g = {**{k: v for k, v in fresh.items() if k not in PHOTO_FIELDS}, **{k: it[k] for k in PHOTO_FIELDS if k in it}}
        out.append(g)
    db.update_settings({"my_guitars": out, "my_roles": [{**r, "guitarras": [x for x in r.get("guitarras") or [] if x not in gone]} for r in roles()]})


def gear(g: dict) -> bool:
    return g.get("tipo") == "equipo"


def effective_value(g: dict) -> int:
    """Valor vigente de la guitarra: tasación del Hub si existe; si no, valor manual ingresado por el usuario."""
    return int(g.get("valor_ejemplar") or g.get("valor_manual") or 0)


def trade_value(g: dict) -> int:
    """Valor en permuta (manual si lo definiste, si no el valor vigente)."""
    return int(g.get("valor_permuta") or effective_value(g) or 0)


def sale(g: dict, study: dict | None = None) -> dict:
    """Estrategias comerciales de publicación (rápida, óptima, paciente máx. profit, permuta) calibradas con el Estudio de Mercado."""
    from . import market_study
    from .scoring import fair_price

    v = effective_value(g)
    if gear(g):  # el estudio de mercado es de guitarras: solo se compara tu precio con el valor que le pusiste
        return {"publicar": int(round(v * 1.08, -4)), "rapida": int(round(v * .9, -4)), "justo": int(round(v, -4)), "estimada_segmento": False} if v else {}
    mk = f"{g.get('marca') or ''} {g.get('modelo') or ''}".strip().lower()
    ficha_hint = {"nombre": f"{g.get('marca') or ''} {g.get('modelo') or ''}".strip(), "origen": g.get("origen"), "anios": g.get("anio")}
    seg_ctx = market_study.segment_context(ficha_hint, mk, study, title=f"{g.get('marca') or ''} {g.get('modelo') or ''} {g.get('anio') or ''}") if (v or study is not None) else None

    estimada_segmento = False
    if not v:
        # Si aún no está tasada ni tiene valor manual, usa la mediana del segmento en Chile ajustada por estado como referencia preliminar.
        if seg_ctx and seg_ctx.get("peer_mid"):
            v = fair_price(int(seg_ctx["peer_mid"]), float(g.get("estado") or 8))
            estimada_segmento = True
        else:
            return {}

    r = lambda x: int(round(x / 10000) * 10000)
    out: dict[str, Any] = {"publicar": r(v * 1.08), "rapida": r(v * 0.9), "justo": r(v), "estimada_segmento": estimada_segmento}
    p = g.get("precio_venta")
    if g.get("venta") and p:
        d = (p - v) / v
        out["tu_precio"] = {
            "diff": round(d * 100),
            "nota": (
                "bien puesto"
                if -0.05 <= d <= 0.12
                else "caro: probablemente se demore o te pidan rebaja"
                if d > 0.12
                else "barato: podrías pedir más"
            ),
        }
    respaldo = g.get("respaldo") if isinstance(g.get("respaldo"), dict) else {}
    strat = market_study.selling_strategies(
        v,
        seg_ctx,
        nueva_clp=respaldo.get("nueva_clp"),
        current_ask=p,
        on_sale=bool(g.get("venta")),
    )
    out.update(strat)
    return out


def _photo_dir() -> Path:
    from .config import DATA_DIR

    return DATA_DIR / "setup"


def _own_photo_names(g: dict) -> list[str]:
    """Lista limpia de archivos locales propios de esta guitarra (compatibilidad con `foto_propia` simple)."""
    names: list[str] = []
    for raw in g.get("fotos_propias") or []:
        clean = str(raw).split("?", 1)[0]
        if _OWN_PHOTO_RE.fullmatch(clean) and clean not in names:
            names.append(clean)
    legacy = str(g.get("foto_propia") or "").split("?", 1)[0]
    if legacy and _OWN_PHOTO_RE.fullmatch(legacy) and legacy not in names:
        names.insert(0, legacy)
    return names


def _sync_own_fields(g: dict, names: list[str]) -> None:
    g["fotos_propias"] = names[:10]
    if names:
        g["foto_propia"] = f"{names[0]}?v={secrets.token_hex(3)}"
    else:
        g.pop("foto_propia", None)


def save_photo(gid: str, data_url: str, *, make_cover: bool = True) -> dict:
    """Agrega una foto propia a la guitarra (soporta múltiples fotos por instrumento)."""
    from .photos import size
    from .trade import KINDS

    gs = guitars()
    g = next((x for x in gs if x["id"] == gid), None)
    if not g:
        raise LookupError("Guitarra no encontrada.")
    try:
        data = base64.b64decode(data_url.split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("La foto no se pudo leer.")
    kind = KINDS.get(data[:2])
    if not kind or len(data) > 8_000_000 or min(size(data)) < 1:
        raise ValueError("Solo fotos JPEG, PNG o WebP de hasta 8 MB.")
    folder = _photo_dir()
    folder.mkdir(parents=True, exist_ok=True)
    fname = f"{gid}_{secrets.token_hex(3)}{kind[1]}"
    (folder / fname).write_bytes(data)
    names = _own_photo_names(g)
    if make_cover or not names:
        names.insert(0, fname)
        g["cover_mode"] = "own"
    else:
        names.append(fname)
    # Limita a 10 fotos propias borrando las sobrantes del disco.
    for extra in names[10:]:
        (folder / extra).unlink(missing_ok=True)
    _sync_own_fields(g, names[:10])
    photos.keep(f"setup:{fname}", data)
    _store(gs)
    return view()


def _save_web_image_locally(gid: str, url: str) -> str | None:
    """Descarga y guarda una foto web verificada en `hub-data/setup/` para carga instantánea y sync móvil."""
    fetched = photos.fetch_web_image(url)
    if not fetched:
        return None
    raw, ctype = fetched
    ext = photos.EXT.get(ctype, ".jpg")
    folder = _photo_dir()
    folder.mkdir(parents=True, exist_ok=True)
    fname = f"{gid}_{secrets.token_hex(3)}{ext}"
    (folder / fname).write_bytes(raw)
    photos.keep(f"setup:{fname}", raw)
    return fname


def _ficha_for_guitar(g: dict) -> tuple[str | None, dict | None]:
    """Busca la ficha investigada de esta guitarra (clave guardada, clave del modelo o misma familia)."""
    from . import scoring

    key = scoring.model_key({"brand": g["marca"], "model": g["modelo"], "verdict": "buena"})
    cand_keys = [k for k in (g.get("key"), key) if k]
    if cand_keys:
        found = db.get_fichas(cand_keys)
        for k in cand_keys:
            if (found.get(k) or {}).get("ok"):
                return k, found[k]
    if key:
        for fk, sheet in db.get_fichas().items():
            if fk.startswith("_") or not isinstance(sheet, dict) or not sheet.get("ok"):
                continue
            if _same_model(key, fk):
                return fk, sheet
        return key, db.get_fichas([key]).get(key)
    return None, None


def _ficha_photo_candidates(g: dict, *, allow_research: bool = False, log=None) -> tuple[list[dict], dict | None, str | None]:
    """Coopera con el Agente Investigador: obtiene fotos oficiales desde `ficha["src"]` y `precios` (o investiga el modelo)."""
    from . import ranker

    fkey, sheet = _ficha_for_guitar(g)
    if allow_research and fkey and (not fichas.fresh(sheet) or not (sheet or {}).get("src")):
        if log:
            log(f"Agente investigador: buscando ficha y páginas oficiales de «{g['marca']} {g['modelo']}» en Google…")
        try:
            extra = " ".join(str(x).strip() for x in (g.get("anio"), g.get("acabado")) if x and str(x).strip())
            got = ranker.research(
                [{"m": 0, "marca": g["marca"], "modelo": g["modelo"], "titulos": [f"{g['marca']} {g['modelo']} {extra}".strip()[:120]]}],
                db.get_settings(),
            ).get(0)
            if got:
                db.merge_ficha(fkey, got)
                sheet = db.get_fichas([fkey]).get(fkey)
        except Exception as exc:
            if log:
                log(f"Agente investigador no respondió ({str(exc)[:80]}).")
    if not fkey or not sheet:
        return [], sheet, fkey
    imgs: list[dict] = []
    if sheet.get("imagenes") or sheet.get("src") or sheet.get("precios"):
        try:
            imgs = fichas.enrich_ficha_images(fkey, sheet, limit=6)
        except Exception:
            imgs = []
    out: list[dict] = []
    seen: set[str] = set()
    default_title = sheet.get("nombre") or f"{g['marca']} {g['modelo']}"
    for im in imgs:
        if not isinstance(im, dict):
            continue
        u = str(im.get("url") or "").strip()
        if not u.startswith("https://") or u in seen:
            continue
        seen.add(u)
        item: dict[str, Any] = {
            "url": u,
            "source": str(im.get("source") or "Ficha oficial"),
            "title": str(im.get("title") or default_title)[:140],
            "mine": False,
        }
        if not photos.allowed(u):
            item["preview_token"] = _register_preview(u)
        out.append(item)
    return out, sheet, fkey


def _backfill_from_ficha(x: dict, f: dict | None) -> None:
    """Completa campos técnicos vacíos desde la ficha oficial sin sobreescribir jamás lo editado por el usuario."""
    if not isinstance(f, dict) or not f.get("ok"):
        return
    if not str(x.get("origen") or "").strip() and f.get("origen"):
        x["origen"] = str(f["origen"]).strip()[:40]
    if not x.get("cuerdas") and f.get("cuerdas"):
        try:
            c_int = int(f["cuerdas"])
            if 4 <= c_int <= 12:
                x["cuerdas"] = c_int
        except (ValueError, TypeError):
            pass
    if not str(x.get("puente") or "").strip() and f.get("puente"):
        x["puente"] = str(f["puente"]).strip()[:80]
    if not str(x.get("pastillas") or "").strip() and f.get("pastillas"):
        x["pastillas"] = str(f["pastillas"]).strip()[:120]
    if not str(x.get("anio") or "").strip() and f.get("anios"):
        raw_y = str(f["anios"]).strip()
        if re.fullmatch(r"(?:19|20)\d{2}", raw_y):
            x["anio"] = raw_y


def _specs_for_guitar(x: dict, f: dict | None) -> list[str]:
    """Especificaciones complementarias de la ficha sin duplicar campos estructurados ya presentes en la guitarra."""
    if not isinstance(f, dict):
        return []
    out: list[str] = []
    if f.get("escala"):
        out.append(f"escala {f['escala']}")
    if f.get("mastil"):
        out.append(f"mástil {f['mastil']}")
    if f.get("anios") and not str(x.get("anio") or "").strip():
        out.append(f"producción {f['anios']}")
    if not x.get("cuerdas") and f.get("cuerdas"):
        out.append(f"{f['cuerdas']} cuerdas")
    if not str(x.get("puente") or "").strip() and f.get("puente"):
        out.append(str(f["puente"]))
    if not str(x.get("pastillas") or "").strip() and f.get("pastillas"):
        out.append(str(f["pastillas"]))
    if not str(x.get("origen") or "").strip() and f.get("origen"):
        out.append(str(f["origen"]))
    return [s for s in out if s]


def delete_photo(gid: str, name: str) -> dict:
    """Elimina una foto propia o limpia la foto de referencia (`name='auto'`)."""
    gs = guitars()
    g = next((x for x in gs if x["id"] == gid), None)
    if not g:
        raise LookupError("Guitarra no encontrada.")
    if name == "auto":
        g.pop("foto_auto", None)
        g.pop("foto", None)
        if _own_photo_names(g):
            g["cover_mode"] = "own"
        else:
            g.pop("cover_mode", None)
    else:
        clean = str(name or "").split("?", 1)[0]
        if not _OWN_PHOTO_RE.fullmatch(clean) or not clean.startswith(gid):
            raise ValueError("Nombre de foto inválido.")
        names = [n for n in _own_photo_names(g) if n != clean]
        (_photo_dir() / clean).unlink(missing_ok=True)
        _sync_own_fields(g, names)
        if (g.get("foto_auto") or {}).get("local") == clean:
            g.pop("foto_auto", None)
        if not names and g.get("cover_mode") == "own":
            g["cover_mode"] = "auto"
    _store(gs)
    return view()


def set_cover_photo(
    gid: str,
    *,
    own_name: str | None = None,
    url: str | None = None,
    preview_token: str | None = None,
    source: str = "",
    title: str = "",
    mine: bool = False,
) -> dict:
    """Fija como portada una de tus fotos subidas o una foto elegida de Reverb / Web / Hub."""
    gs = guitars()
    g = next((x for x in gs if x["id"] == gid), None)
    if not g:
        raise LookupError("Guitarra no encontrada.")
    if preview_token and not url:
        with _PREVIEW_LOCK:
            url = _PREVIEW_URLS.get(preview_token)
    if own_name:
        clean = str(own_name).split("?", 1)[0]
        names = _own_photo_names(g)
        if clean not in names:
            raise LookupError("Foto propia no encontrada.")
        names = [clean] + [n for n in names if n != clean]
        _sync_own_fields(g, names)
        g["cover_mode"] = "own"
    elif url:
        clean_url = str(url).strip()
        if photos.allowed(clean_url):
            g["foto_auto"] = {
                "url": clean_url,
                "de": (title or source or "Referencia web")[:120],
                "fuente": source or "Referencia",
                "tuya": bool(mine),
                "por_que": f"Elegida por ti ({source or 'referencia'})",
                "at": db.now(),
            }
            g["cover_mode"] = "auto"
        else:
            fname = _save_web_image_locally(gid, clean_url)
            if not fname:
                raise ValueError("No se pudo descargar esa foto web. Prueba con otra o súbela desde tu equipo.")
            names = [fname] + _own_photo_names(g)
            for extra in names[10:]:
                (_photo_dir() / extra).unlink(missing_ok=True)
            _sync_own_fields(g, names[:10])
            g["cover_mode"] = "own"
            g["foto_auto"] = {
                "url": clean_url,
                "local": fname,
                "de": (title or source or "Referencia web")[:120],
                "fuente": source or "Web",
                "tuya": bool(mine),
                "por_que": f"Elegida por ti ({source or 'referencia'})",
                "at": db.now(),
            }
    else:
        raise ValueError("Debes indicar una foto propia o una URL de referencia.")
    _store(gs)
    return view()


def _materialize_setup_blob(fname: str) -> Path | None:
    """En modo nube (Render), restaura una foto de Mi setup desde `photo_blobs` (Supabase) a disco local."""
    if not _OWN_PHOTO_RE.fullmatch(fname):
        return None
    blob = db.get_photo_blob(f"setup:{fname}")
    if not blob:
        return None
    data, _ctype = blob
    folder = _photo_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / fname
    try:
        dest.write_bytes(data)
        return dest if dest.is_file() else None
    except OSError:
        return None


def photo_path(gid: str, name: str | None = None) -> Path | None:
    folder = _photo_dir()
    if not re.fullmatch(r"[0-9a-f]{8}", gid):
        return None
    if name:
        clean = str(name).split("?", 1)[0]
        if not _OWN_PHOTO_RE.fullmatch(clean) or not clean.startswith(gid):
            return None
        p = folder / clean
        if p.is_file():
            return p
        return _materialize_setup_blob(clean)
    g = next((x for x in guitars() if x["id"] == gid), None)
    if g:
        for fn in _own_photo_names(g):
            p = folder / fn
            if p.is_file():
                return p
            restored = _materialize_setup_blob(fn)
            if restored:
                return restored
    return next(iter(sorted(folder.glob(f"{gid}*.*"))), None) if folder.is_dir() else None


def _is_tiny_fb_thumb(url: str) -> bool:
    return "fbcdn.net" in url and bool(re.search(r"p(?:200|240|261|320)x", url))


def _reverb_photo_candidates(query: str, *, marca: str = "", modelo: str = "", limit: int = 10) -> list[dict]:
    """Busca fotos limpias en Reverb filtradas ESTRICTAMENTE por marca y modelo (sin resultados basura)."""
    q = re.sub(r"\s+", " ", query or "").strip()
    if len(q) < 2:
        return []
    headers = {"Accept": "application/hal+json", "Accept-Version": "3.0", "User-Agent": "GuitarHub/2.1"}
    out: list[dict] = []
    seen: set[str] = set()

    def fetch(term: str, state: str | None = None) -> None:
        if len(out) >= limit:
            return
        params: dict[str, Any] = {"query": term, "per_page": 24}
        if state:
            params["state"] = state
        try:
            r = httpx.get(
                "https://api.reverb.com/api/listings/all",
                params=params,
                headers=headers,
                timeout=httpx.Timeout(9.0, connect=4.0),
                verify=photos._ssl_context(),
            )
            if r.status_code != 200:
                return
            data = r.json()
        except (httpx.HTTPError, ValueError, OSError):
            return
        for it in data.get("listings") or []:
            if not isinstance(it, dict):
                continue
            title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()[:140]
            if not title or not _title_matches_guitar(title, marca, modelo, query):
                continue
            cats = " ".join(
                str(c.get("full_name") or c.get("name") or "") for c in (it.get("categories") or []) if isinstance(c, dict)
            ).lower()
            if cats and not any(k in cats for k in ("electric guitar", "solid body", "semi-hollow", "hollow body")):
                continue
            for ph in (it.get("photos") or [])[:1]:
                links = (ph.get("_links") or {}) if isinstance(ph, dict) else {}
                u = (links.get("large_crop") or links.get("full") or {}).get("href")
                if not u or not photos.allowed(u) or u in seen:
                    continue
                seen.add(u)
                out.append({"url": u, "source": "Reverb", "title": title, "mine": False})
            if len(out) >= limit:
                return

    fetch(q)
    if len(out) < 5:
        fetch(q, state="sold")
    relaxed = re.sub(r"\s+", " ", _QUERY_FILLER.sub("", q)).strip()
    if len(out) < 5 and relaxed and relaxed.lower() != q.lower():
        fetch(relaxed)
        if len(out) < 5:
            fetch(relaxed, state="sold")
    base_code = re.sub(r"\b([a-z]{2,5}\d{3,4})[a-z0-9-]{1,4}\b", r"\1", relaxed or q, flags=re.I)
    if len(out) < 4 and base_code and base_code.lower() not in (q.lower(), relaxed.lower()):
        fetch(base_code, state="sold")
    return out[:limit]


def _ddg_photo_candidates(query: str, *, marca: str = "", modelo: str = "", limit: int = 10) -> list[dict]:
    """Busca fotos web reales (Ibanez Wiki, tiendas, fabricantes) vía DuckDuckGo Images filtradas estrictamente."""
    q = re.sub(r"\s+", " ", query or "").strip()
    if len(q) < 2:
        return []
    try:
        from duckduckgo_search import DDGS
    except ImportError:
        return []

    raw_rows: list[dict] = []
    try:
        with DDGS(timeout=10) as ddgs:
            raw_rows = list(ddgs.images(f"{q} electric guitar", max_results=24) or [])
    except Exception:
        return []

    out: list[dict] = []
    seen: set[str] = set()
    for it in raw_rows:
        if not isinstance(it, dict):
            continue
        u = str(it.get("image") or "").strip()
        title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()[:140]
        w = int(it.get("width") or 0)
        h = int(it.get("height") or 0)
        if not u.startswith("https://") or u in seen:
            continue
        if (w and h) and (max(w, h) < 300 or min(w, h) < 90):
            continue
        if not _title_matches_guitar(title or u, marca, modelo, query):
            continue
        seen.add(u)
        host = (__import__("urllib.parse").urlparse(u).hostname or "").lower()
        pref = 0 if any(d in host for d in _PREFERRED_DOMAINS) else 1
        src_name = "Ibanez Wiki" if "wikia.nocookie.net" in host or "fandom.com" in host else ("Reverb" if "reverb.com" in host else "Web")
        item: dict[str, Any] = {
            "url": u,
            "source": src_name,
            "title": title or q,
            "mine": False,
            "_pref": pref,
        }
        if not photos.allowed(u):
            item["preview_token"] = _register_preview(u)
        out.append(item)
    out.sort(key=lambda x: x["_pref"])
    for x in out:
        x.pop("_pref", None)
    return out[:limit]


def _hub_photo_candidates(g: dict, query: str = "", *, limit: int = 8) -> list[dict]:
    """Fotos de avisos ya guardados en el Hub que coincidan con esta guitarra (priorizando tu propio aviso)."""
    from . import scoring
    from .relevance import normalize

    model_str = query.strip() if query.strip() else f"{g['marca']} {g['modelo']}"
    clean_model = re.sub(r"\s+", " ", _QUERY_FILLER.sub("", g["modelo"])).strip() or g["modelo"]
    k = scoring.model_key({"brand": g["marca"], "model": clean_model, "verdict": "buena"}) or ""
    words = [w for w in re.findall(r"[a-z0-9]+", normalize(query or clean_model)) if len(w) >= 3]
    codes = [w for w in words if re.search(r"\d", w)]
    brand = normalize(g["marca"])

    def fits(title: str, key: str | None) -> bool:
        t = normalize(title)
        if not query and key and (key == k or _same_model(k, key)):
            return True
        flat = t.replace(" ", "").replace("-", "")
        if codes:
            return any(c in flat for c in codes) and (not brand or brand in t or bool(query))
        return bool(words) and (not brand or brand in t) and all(w in t for w in words)

    mine_price = g.get("precio_venta")
    matched = [
        {**l, "mine": bool(mine_price and l.get("price") == mine_price)}
        for l in db.list_listings(limit=5000)
        if l.get("photos") and fits(l["title"], scoring.model_key(l.get("ai")))
    ]
    matched.sort(key=lambda l: (not l["mine"], -(len(l.get("photos") or [])), -(l.get("ai_score") or 0)))

    out: list[dict] = []
    seen: set[str] = set()
    for l in matched[:6]:
        # Prefiere fotos de alta resolución sobre miniaturas 261x260 de Facebook.
        plist = sorted(l.get("photos") or [], key=lambda u: _is_tiny_fb_thumb(u))
        for u in plist[:2]:
            if not photos.allowed(u) or u in seen:
                continue
            seen.add(u)
            src_label = "Tu aviso" if l["mine"] else ("Mercado Libre" if l["source"] == "mercadolibre" else "Facebook")
            out.append({"url": u, "source": src_label, "title": str(l.get("title") or "")[:120], "mine": bool(l["mine"])})
            if len(out) >= limit:
                return out
    return out


def photo_candidates(gid: str, query: str = "") -> dict:
    """Devuelve galería filtrada estrictamente por modelo (tus avisos + páginas oficiales de la ficha + Web/Wiki + Reverb) con 0 cuota IA."""
    g = next((x for x in guitars() if x["id"] == gid), None)
    if not g:
        raise LookupError("Guitarra no encontrada.")
    default_q = f"{g['marca']} {g['modelo']}"
    if g.get("acabado"):
        default_q = f"{default_q} {g['acabado']}"
    search_q = (query or "").strip() or default_q
    use_ficha = not (query or "").strip() or _title_matches_guitar(query, g["marca"], g["modelo"])
    ficha_cands = _ficha_photo_candidates(g, allow_research=False)[0] if use_ficha else []
    hub_cands = _hub_photo_candidates(g, query=query.strip(), limit=6)
    reverb_cands = _reverb_photo_candidates(search_q, marca=g["marca"], modelo=g["modelo"], limit=8)
    ddg_cands = _ddg_photo_candidates(search_q, marca=g["marca"], modelo=g["modelo"], limit=10)

    merged: list[dict] = []
    seen: set[str] = set()
    # Prioridad: tu propio aviso → páginas oficiales/wiki de la ficha → Web/Wiki & Reverb estricto → otros avisos locales.
    for item in [
        *(x for x in hub_cands if x["mine"]),
        *ficha_cands,
        *ddg_cands[:6],
        *reverb_cands,
        *ddg_cands[6:],
        *(x for x in hub_cands if not x["mine"]),
    ]:
        if item["url"] not in seen:
            seen.add(item["url"])
            merged.append(item)
    if g.get("foto") and g["foto"] not in seen and photos.allowed(g["foto"]):
        merged.append({"url": g["foto"], "source": "Tasación", "title": g.get("nombre") or default_q, "mine": False})
    return {"query": search_q, "candidates": merged[:15]}


def _candidates(g: dict, log) -> list[dict]:
    """Candidatos estrictos cooperativos para el agente de fotos: Ficha/Google Search → Hub → Web/Reverb → Google páginas → FB."""
    from . import ranker

    out: list[dict] = []
    seen_urls: set[str] = set()

    def add_group(title: str, source: str, urls: list[str], mine: bool = False) -> None:
        fresh_urls = [u for u in urls if u and u not in seen_urls]
        if not fresh_urls:
            return
        seen_urls.update(fresh_urls)
        out.append({"title": title[:140], "source": source, "photos": fresh_urls[:3], "mine": mine})

    # 1. Tus propios avisos primero (si la tienes publicada en Chile)
    hub_list = _hub_photo_candidates(g, limit=6)
    by_title_mine: dict[str, dict] = {}
    by_title_other: dict[str, dict] = {}
    for c in hub_list:
        bucket = by_title_mine if c["mine"] else by_title_other
        row = bucket.setdefault(c["title"], {"title": c["title"], "source": c["source"], "photos": [], "mine": c["mine"]})
        row["photos"].append(c["url"])
    for r in by_title_mine.values():
        add_group(r["title"], r["source"], r["photos"], mine=True)

    # 2. Cooperación con el Agente Investigador: fotos de producto directo desde wiki / catálogo oficial (`ficha["src"]`)
    ficha_cands, _sheet, fkey = ([], None, None) if gear(g) else _ficha_photo_candidates(g, allow_research=True, log=log)
    if ficha_cands:
        log(f"Agente de fotos: {len(ficha_cands)} fotos oficiales extraídas de la ficha ({ficha_cands[0]['source']}).")
        for c in ficha_cands[:5]:
            add_group(c["title"], c["source"], [c["url"]], mine=False)

    # 3. Agente buscador web (Google WebSearch vía `agy`): si la ficha no trajo fotos oficiales, busca páginas autorizadas del modelo
    if not ficha_cands:
        log(f"Agente buscador web: buscando páginas oficiales/wiki de «{g['marca']} {g['modelo']}» en Google…")
        try:
            pages = ranker.find_model_photo_pages(g, db.get_settings())
        except Exception as exc:
            log(f"Agente buscador web no respondió ({str(exc)[:80]}).")
            pages = []
        web_imgs: list[dict] = []
        for p in pages[:4]:
            for im in photos.extract_page_images(p["url"], limit=3):
                u = im.get("url")
                if u and u not in seen_urls:
                    web_imgs.append(im)
                    add_group(im.get("title") or p.get("title") or f"{g['marca']} {g['modelo']}", im.get("source") or "Web oficial", [u], mine=False)
                if len(web_imgs) >= 5:
                    break
            if len(web_imgs) >= 5:
                break
        if web_imgs and fkey:
            try:
                db.merge_ficha(fkey, {"imagenes": web_imgs[:6]})
            except Exception:
                pass

    # 4. Web images (DDG), Reverb API estricta y otros avisos locales
    q = f"{g['marca']} {g['modelo']}"
    if g.get("acabado"):
        q = f"{q} {g['acabado']}"
    if len(out) < 6:
        log(f"Agente de fotos: complementando «{q}» en Reverb y buscador web…")
        for c in _ddg_photo_candidates(q, marca=g["marca"], modelo=g["modelo"], limit=5):
            add_group(c["title"], c["source"], [c["url"]], mine=False)
        for c in _reverb_photo_candidates(q, marca=g["marca"], modelo=g["modelo"], limit=5):
            add_group(c["title"], c["source"], [c["url"]], mine=False)
    for r in by_title_other.values():
        add_group(r["title"], r["source"], r["photos"], mine=False)

    # 5. Facebook Marketplace solo como último recurso si aún hay menos de 2 candidatas
    if len(out) < 2:
        log(f"Agente de fotos: buscando «{g['marca']} {g['modelo']}» en Facebook…")
        try:
            from .scrapers import SCRAPERS

            found = SCRAPERS["facebook"].search(f"{g['marca']} {g['modelo']}", settings=db.get_settings())
            for x in found:
                if x.get("photos") and _title_matches_guitar(x.get("title") or "", g["marca"], g["modelo"]):
                    add_group(x.get("title") or q, "Facebook", x.get("photos") or [], mine=False)
                if len(out) >= 4:
                    break
        except Exception as exc:
            log(f"Agente de fotos: Facebook no respondió ({str(exc)[:80]}).")
    return out[:10]


def has_auto_photo(guitar: dict) -> bool:
    """Un intento fallido queda registrado, pero no cuenta como una foto disponible."""
    photo = guitar.get("foto_auto")
    return isinstance(photo, dict) and bool(photo.get("url"))


def find_photos(ids: list[str] | None, log) -> dict:
    """Agente de fotos con visión: coopera con Investigador/Google Search/Reverb, inspecciona y guarda la mejor foto completa."""
    from . import ranker

    if ids:
        todo = [g for g in guitars() if g["id"] in ids]
    else:
        todo = [g for g in guitars() if not _own_photo_names(g) and not has_auto_photo(g)]
    done = 0
    for n, g in enumerate(todo, 1):
        jobs.check_cancel()
        jobs.progress(n - 1, len(todo))
        current_url = (g.get("foto_auto") or {}).get("url")
        cands = _candidates(g, log)
        if ids and current_url:
            filtered = []
            for c in cands:
                rest = [u for u in (c.get("photos") or []) if u != current_url]
                if rest:
                    filtered.append({**c, "photos": rest})
            if filtered:
                cands = filtered
        got = None
        if cands:
            log(f"Agente de fotos: revisando {len(cands)} candidatas de «{g['marca']} {g['modelo']}» con visión…")
            try:
                got = ranker.pick_setup_photo(g, cands, db.get_settings())
            except Exception as exc:
                log(f"Agente de fotos: error de visión ({str(exc)[:80]}).")
        saved_local_name = None
        if got and got.get("url") and not photos.allowed(got["url"]):
            saved_local_name = _save_web_image_locally(g["id"], got["url"])
        _, sheet = _ficha_for_guitar(g)
        cur = guitars()
        for x in cur:
            if x["id"] == g["id"]:
                _backfill_from_ficha(x, sheet)
                if sheet and sheet.get("ok") and not x.get("specs"):
                    x["specs"] = _specs_for_guitar(x, sheet)
                if saved_local_name:
                    names = [saved_local_name] + _own_photo_names(x)
                    for extra in names[10:]:
                        (_photo_dir() / extra).unlink(missing_ok=True)
                    _sync_own_fields(x, names[:10])
                    x["cover_mode"] = "own"
                    x["foto_auto"] = {**got, "local": saved_local_name, "at": db.now()}
                elif got and photos.allowed(got["url"]):
                    x["foto_auto"] = {**got, "at": db.now()}
                    if ids or not _own_photo_names(x):
                        x["cover_mode"] = "auto"
                else:
                    x["foto_auto"] = {"url": None, "at": db.now()}
        _store(cur, yours=False)
        ok_saved = bool(saved_local_name or (got and photos.allowed(got.get("url") or "")))
        done += ok_saved
        log(
            f"{g['marca']} {g['modelo']}: "
            + (
                f"elegida por IA ({got.get('fuente') or 'web'}): {got.get('por_que') or got.get('de', '')[:60]}"
                if ok_saved and got
                else "ninguna foto candidata calzó con el modelo exacto"
            )
        )
    return {"fotos": done, "de": len(todo)}


def _normalize_guitar(it: dict, prev: dict) -> dict:
    g: dict[str, Any] = {"id": prev["id"] if prev else secrets.token_hex(4)}
    for k in EDITABLE:
        g[k] = it.get(k, prev.get(k))
    g["marca"] = str(g.get("marca") or "").strip()[:60]
    g["modelo"] = str(g.get("modelo") or "").strip()[:80]
    if not g["marca"] or not g["modelo"]:
        raise ValueError("Falta la marca o el modelo.")
    g["tipo"] = g["tipo"] if g.get("tipo") in TIPOS else "guitarra"
    g["anio"] = str(g.get("anio") or "").strip()[:12]
    g["acabado"] = str(g.get("acabado") or "").strip()[:60]
    g["origen"] = str(g.get("origen") or "").strip()[:40]
    raw_c = g.get("cuerdas")
    try:
        c_int = int(raw_c) if raw_c not in (None, "", 0, "0") else None
    except (ValueError, TypeError):
        c_int = None
    g["cuerdas"] = c_int if c_int and 4 <= c_int <= 12 else None
    g["puente"] = str(g.get("puente") or "").strip()[:80]
    g["pastillas"] = str(g.get("pastillas") or "").strip()[:120]
    g["estuche"] = str(g.get("estuche") or "").strip()[:80]
    g["serial"] = str(g.get("serial") or "").strip()[:60]
    g["estado"] = max(1, min(10, int(g.get("estado") or 8)))
    g["notas"] = str(g.get("notas") or "").strip()[:1500]
    g["permuta"] = {True: "si", False: "no"}.get(g["permuta"], g["permuta"]) if g["permuta"] in (True, False, *PERMUTA) else "no"
    g["valor_manual"] = max(0, int(g.get("valor_manual") or 0))
    g["valor_permuta"] = max(0, int(g.get("valor_permuta") or 0))
    g["venta"] = bool(g.get("venta"))
    g["precio_venta"] = max(0, int(g.get("precio_venta") or 0))

    own_names = _own_photo_names(prev)
    if own_names:
        g["fotos_propias"] = own_names
        if prev.get("foto_propia"):
            g["foto_propia"] = prev["foto_propia"]
        else:
            g["foto_propia"] = f"{own_names[0]}?v={secrets.token_hex(3)}"
    if prev.get("cover_mode") in ("own", "auto"):
        g["cover_mode"] = prev["cover_mode"]

    same = prev and (prev.get("marca"), prev.get("modelo")) == (g["marca"], g["modelo"])
    if same:
        g.update({k: prev[k] for k in (*VALUED, "foto_auto") if k in prev})
        if prev.get("estado") != g["estado"] and prev.get("valor_clp"):
            from .scoring import fair_price

            g["valor_ejemplar"] = fair_price(prev["valor_clp"], float(g["estado"]))
    return g


def _enrich_guitar(g: dict, study: dict | None = None) -> dict:
    own = _own_photo_names(g)
    return {
        **g,
        "fotos_propias": own,
        "valor_efectivo": effective_value(g),
        "valor_permuta_efectivo": trade_value(g),
        "venta_sugerida": sale(g, study=study),
    }


def view() -> dict:
    from . import market_study

    gs = guitars()
    s = db.get_settings()
    study = market_study.get_study()
    total = sum(effective_value(g) for g in gs)
    return {
        "guitars": [_enrich_guitar(g, study=study) for g in gs],
        "total": total,
        "entregas": deal.offers(s),
        "roles": _roles_view(gs),
        "presupuesto": s.get("budget_max_clp") or 0,
        "alcance_permuta": s.get("trade_max_clp") or 0,
        "ventas": [{k: v for k, v in x.items() if k not in ("guitarra", "roles")} for x in reversed(s.get("my_sales") or [])],
        "sin_tasar": sum(not g.get("valor_ejemplar") for g in gs if not gear(g)),
    }


def save(items: list[dict]) -> dict:
    """Guarda la lista completa del setup. Conserva fotos y tasación si marca y modelo no cambiaron."""
    old = {g["id"]: g for g in guitars()}
    out = [_normalize_guitar(it, old.get(it.get("id") or "", {})) for it in items[:40]]
    _store(out)
    jobs.recompute()  # el alcance con permuta cambia el indicador de presupuesto
    return view()


def update_guitar(gid: str, patch: dict) -> dict:
    """Actualiza una sola guitarra del setup sin pisar el resto ni perder foco."""
    gs = guitars()
    idx = next((i for i, g in enumerate(gs) if g["id"] == gid), None)
    if idx is None:
        raise LookupError("Guitarra no encontrada.")
    prev = gs[idx]
    merged = {**prev, **patch, "id": gid}
    gs[idx] = _normalize_guitar(merged, prev)
    _store(gs)
    jobs.recompute()
    return view()


def delete_guitar(gid: str) -> dict:
    """Elimina una guitarra, sus fotos locales y su asignación en roles."""
    gs = guitars()
    target = next((g for g in gs if g["id"] == gid), None)
    if not target:
        raise LookupError("Guitarra no encontrada.")
    folder = _photo_dir()
    for fn in _own_photo_names(target):
        (folder / fn).unlink(missing_ok=True)
    new_gs = [g for g in gs if g["id"] != gid]
    new_roles = [{**r, "guitarras": [x for x in (r.get("guitarras") or []) if x != gid]} for r in roles()]
    _store(new_gs)
    db.update_settings({"my_roles": new_roles})
    jobs.recompute()
    return view()


def sell(gid: str, monto: int, *, sumar: bool = True, recibido: dict | None = None) -> dict:
    """La vendiste: sale de tu setup y de sus roles, la plata se suma a tu presupuesto y entra lo que recibiste en parte de pago.
    Queda guardada completa en tus ventas, con sus fotos, para poder deshacerlo."""
    gs, s = guitars(), db.get_settings()
    g = next((x for x in gs if x["id"] == gid), None)
    if not g:
        raise LookupError("Ya no está en tu setup.")
    if not monto and not recibido:
        raise ValueError("Anota cuánta plata recibiste o qué instrumento te dieron.")
    name = f"{g['marca']} {g['modelo']}"
    got = _normalize_guitar({**recibido, "venta": False, "notas": f"La recibí en parte de pago por mi {name}."}, {}) if recibido else None
    rs = roles()
    it = {"id": secrets.token_hex(4), "at": db.now(), "nombre": name, "monto": monto, "sumado": bool(sumar and monto),
          "recibido": got and {"id": got["id"], "nombre": f"{got['marca']} {got['modelo']}", "valor": got["valor_manual"]},
          "guitarra": g, "roles": [r["id"] for r in rs if gid in (r.get("guitarras") or [])]}
    _store([x for x in gs if x["id"] != gid] + ([got] if got else []))
    _settle(s, [*(s.get("my_sales") or []), it], monto if it["sumado"] else 0,
            [{**r, "guitarras": [x for x in r.get("guitarras") or [] if x != gid]} for r in rs] if it["roles"] else None)
    db.mark(f"v:{it['id']}")
    jobs.recompute()
    return view()


def undo_sale(sid: str) -> dict:
    """Deshace una venta: vuelve tu guitarra, sale lo que entró por ella y se descuenta la plata que se había sumado."""
    s = db.get_settings()
    it = next((x for x in s.get("my_sales") or [] if x["id"] == sid), None)
    if not it:
        raise LookupError("Esa venta ya no está.")
    g, got = it["guitarra"], (it.get("recibido") or {}).get("id")
    _store([x for x in guitars() if x["id"] not in (g["id"], got)] + [g])
    rs = [{**r, "guitarras": [x for x in r.get("guitarras") or [] if x not in (g["id"], got)] + ([g["id"]] if r["id"] in it["roles"] else [])} for r in roles()]
    _settle(s, [x for x in s["my_sales"] if x["id"] != sid], -it["monto"] if it["sumado"] else 0, rs if rs != roles() else None)
    db.mark(f"v:{sid}", gone=True)
    jobs.recompute()
    return view()


def _settle(s: dict, sales: list[dict], cash: int, rs: list[dict] | None) -> None:
    """Guarda las ventas, mueve tu presupuesto y ajusta los roles, marcando lo que cambió."""
    new: dict[str, Any] = {"my_sales": sales}
    if cash:
        new["budget_max_clp"] = max(0, int(s.get("budget_max_clp") or 0) + cash)
    if rs is not None:
        new["my_roles"] = rs
    db.update_settings(new)
    db.mark(*(f"s:{k}" for k in new if k != "my_sales"))


def value(ids: list[str] | None, log) -> dict:
    """Tasa tus guitarras (todas las sin tasar, o las que pidas) con los mismos agentes de las permutas."""
    todo = [g for g in guitars() if not gear(g) and (g["id"] in ids if ids else not g.get("valor_ejemplar"))]
    if ids and not todo:
        raise ValueError("Los equipos no se tasan solos: ponle tú su valor.")
    settings, done = db.get_settings(), 0
    for n, g in enumerate(todo, 1):
        jobs.check_cancel()
        jobs.progress(n - 1, len(todo), f"{g['marca']} {g['modelo']}")
        log(f"[{n}/{len(todo)}] Tasando «{g['marca']} {g['modelo']}» (estado {g.get('estado') or 8}/10)…")
        extra_bits = [g.get("anio"), g.get("acabado"), g.get("pastillas"), g.get("puente"), g.get("notas")]
        details = " · ".join(str(x).strip() for x in extra_bits if x and str(x).strip())
        c = trade.card(
            {"marca": g["marca"], "modelo": g["modelo"], "estado": g["estado"], "detalles": details},
            settings,
            log,
            force_reprice=bool(ids),
        )
        f = c.get("ficha") or {}
        got = {
            "key": c.get("key"),
            "valor_clp": c.get("valor_clp"),
            "valor_ejemplar": c.get("valor_ejemplar"),
            "certeza": c.get("certeza"),
            "respaldo": c.get("respaldo"),
            "avisos_chile": c.get("avisos_chile"),
            "foto": c.get("foto"),
            "nombre": f.get("nombre"),
            "tasada_at": db.now(),
        }
        cur = guitars()  # lo editaste mientras tasaba: solo se actualiza esta guitarra
        for x in cur:
            if x["id"] == g["id"] and (x["marca"], x["modelo"]) == (g["marca"], g["modelo"]):
                x.update(got)
                _backfill_from_ficha(x, f)
                x["specs"] = _specs_for_guitar(x, f)
                # Si aún no tenía foto, aprovecha la foto oficial extraída de la ficha (wiki/catálogo) o Reverb con 0 cuota extra.
                if not _own_photo_names(x) and not has_auto_photo(x) and not got.get("foto"):
                    ficha_imgs = [im for im in (f.get("imagenes") or []) if isinstance(im, dict) and im.get("url")]
                    attached = False
                    for im in ficha_imgs[:3]:
                        im_url = str(im["url"])
                        if photos.allowed(im_url):
                            x["foto_auto"] = {
                                "url": im_url,
                                "de": str(im.get("title") or f.get("nombre") or f"{x['marca']} {x['modelo']}")[:120],
                                "fuente": str(im.get("source") or "Ficha oficial"),
                                "tuya": False,
                                "por_que": f"Foto oficial ({im.get('source') or 'ficha'})",
                                "at": db.now(),
                            }
                            attached = True
                            break
                        fname = _save_web_image_locally(x["id"], im_url)
                        if fname:
                            names = [fname] + _own_photo_names(x)
                            _sync_own_fields(x, names[:10])
                            x["cover_mode"] = "own"
                            x["foto_auto"] = {
                                "url": im_url,
                                "local": fname,
                                "de": str(im.get("title") or f.get("nombre") or f"{x['marca']} {x['modelo']}")[:120],
                                "fuente": str(im.get("source") or "Ficha oficial"),
                                "tuya": False,
                                "por_que": f"Foto oficial ({im.get('source') or 'ficha'})",
                                "at": db.now(),
                            }
                            attached = True
                            break
                    if not attached:
                        rv = _reverb_photo_candidates(f"{x['marca']} {x['modelo']}", marca=x["marca"], modelo=x["modelo"], limit=3)
                        if rv:
                            x["foto_auto"] = {
                                "url": rv[0]["url"],
                                "de": rv[0]["title"],
                                "fuente": "Reverb",
                                "tuya": False,
                                "por_que": "Foto de referencia (Reverb)",
                                "at": db.now(),
                            }
                done += bool(got["valor_ejemplar"])
        _store(cur, yours=False)
        log(
            f"{g['marca']} {g['modelo']}: "
            + (f"vale unos ${got['valor_ejemplar']:,}".replace(",", ".") if got["valor_ejemplar"] else c.get("error") or "sin precios suficientes")
        )
    jobs.recompute()
    return {"tasadas": done, "de": len(todo)}


# ---------------------------------------------------------------- roles
LEVELS = ("Entrada", "Intermedio", "Alto", "Tope")

RECO_SYSTEM = """Eres un asesor experto en guitarras eléctricas y en el mercado de usadas de Chile (Facebook Marketplace, Mercado Libre).
Recomienda guitarras para UN rol del comprador, en cuatro niveles de calidad: Entrada, Intermedio, Alto y Tope (lo mejor que existe para ese rol, boutique incluida).
Usa su perfil y su setup: respeta lo que dice que le gusta y lo que descarta (marcas, modelos, mástil apernado o pasante, escala, puente, pastillas),
no recomiendes lo que ya tiene, y prefiere modelos que de verdad aparecen usados en Chile. No pienses en su presupuesto: la calidad y el gusto mandan.
Para cada nivel, 2 a 4 modelos concretos (marca y modelo exactos, como se publican). por_que: una frase corta de por qué calza con el rol y con su gusto.
usado_clp: precio típico usado en Chile hoy, en CLP (tu mejor estimación; el programa lo reemplaza por datos reales cuando los tiene).
buscar: palabras para buscarla en Marketplace (ej. "ibanez rg8527").
nota: una frase sobre qué mirar al comprar para este rol (ej. confirmar la escala). Escribe en español de Chile, simple."""

RECO_SCHEMA = {
    "type": "object",
    "properties": {
        "niveles": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "nivel": {"type": "string", "enum": list(LEVELS)},
                    "modelos": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "marca": {"type": "string"},
                                "modelo": {"type": "string"},
                                "por_que": {"type": "string"},
                                "usado_clp": {"type": "integer"},
                                "buscar": {"type": "string"},
                            },
                            "required": ["marca", "modelo", "por_que", "usado_clp", "buscar"],
                        },
                    },
                },
                "required": ["nivel", "modelos"],
            },
        },
        "nota": {"type": "string"},
    },
    "required": ["niveles", "nota"],
}


def roles() -> list[dict]:
    return db.get_settings().get("my_roles") or []


def save_roles(items: list[dict], *, synced: bool = False) -> dict:
    """Crear, editar, ordenar y borrar roles: llega la lista completa en su orden. Las recomendaciones se conservan;
    si cambiaste el nombre o la descripción quedan marcadas como desactualizadas. `synced`: los editaste en el celular."""
    old = {r["id"]: r for r in roles()}
    ids = {g["id"] for g in guitars()}
    out = []
    for it in items[:20]:
        prev = old.get(it.get("id") or "")
        r = {
            "id": prev["id"] if prev else str(it["id"]) if synced and re.fullmatch(r"[0-9a-f]{8}", str(it.get("id"))) else secrets.token_hex(4),
            "nombre": str(it.get("nombre") or "").strip()[:80],
            "descripcion": str(it.get("descripcion") or "").strip()[:600],
            "guitarras": [x for x in dict.fromkeys(it.get("guitarras") or []) if x in ids],
        }
        if not r["nombre"]:
            raise ValueError("Cada rol necesita un nombre.")
        if synced and isinstance(rec := it.get("recomendaciones"), dict) and str(rec.get("at") or "") > str(((prev or {}).get("recomendaciones") or {}).get("at") or ""):
            r["recomendaciones"] = rec
        elif prev and prev.get("recomendaciones"):
            r["recomendaciones"] = {
                **prev["recomendaciones"],
                "desactualizada": prev["recomendaciones"].get("desactualizada")
                or (prev["nombre"], prev.get("descripcion")) != (r["nombre"], r["descripcion"]),
            }
        out.append(r)
    db.update_settings({"my_roles": out})
    if not synced:
        db.mark("s:my_roles")
    return view()


def _codes(key: str) -> tuple[str, str]:
    brand, _, rest = (key or "").partition(" ")
    return brand, rest


def _same_model(a: str, b: str) -> bool:
    """«ibanez rg1570» y «ibanez rg1570z» son la misma familia; distinta marca, nunca."""
    (ba, ra), (bb, rb) = _codes(a), _codes(b)
    if not ra or not rb or ba != bb:
        return False
    digits = lambda x: any(c.isdigit() for c in x)
    return ra == rb or (digits(ra) and digits(rb) and (ra.startswith(rb) or rb.startswith(ra)))


def _roles_view(gs: list[dict]) -> list[dict]:
    from . import scoring

    rs = roles()
    if not rs:
        return []
    names = {g["id"]: g for g in gs}
    live = []
    for l in db.list_listings(limit=5000):
        k = scoring.model_key(l.get("ai"))
        if k and l.get("price") and not l.get("hidden"):
            live.append((k, l))
    values: dict[str, dict | None] = {}
    out = []
    for r in rs:
        rec = r.get("recomendaciones")
        if rec:
            levels = []
            for lv in rec.get("niveles") or []:
                models = []
                for mo in lv.get("modelos") or []:
                    k = scoring.model_key({"brand": mo["marca"], "model": mo["modelo"], "verdict": "buena"}) or ""
                    if k and k not in values:
                        values[k] = jobs.market_value(k).get("value")
                    val = values.get(k)
                    ads = sorted((l for lk, l in live if _same_model(k, lk)), key=lambda l: -(l.get("ai_score") or 0))[:3]
                    models.append({
                        **mo,
                        "key": k,
                        "valor": val and val.get("valor"),
                        "certeza": val and val.get("certeza"),
                        "publicadas": [
                            {"id": l["id"], "title": l["title"], "price": l["price"], "score": l.get("ai_score")} for l in ads
                        ],
                    })
                levels.append({**lv, "modelos": models})
            rec = {**rec, "niveles": levels}
        tienes = []
        for x in r.get("guitarras") or []:
            if x not in names:
                continue
            gx = names[x]
            own = _own_photo_names(gx)
            foto_ref = (gx.get("foto_auto") or {}).get("url") or gx.get("foto")
            tienes.append({
                "id": x,
                "nombre": gx.get("nombre") or f"{gx['marca']} {gx['modelo']}",
                "valor": effective_value(gx) or None,
                "foto": foto_ref,
                "foto_propia": own[0] if own and gx.get("cover_mode") != "auto" else None,
            })
        out.append({**r, "tienes": tienes, "recomendaciones": rec})
    return out


def recommend(ids: list[str] | None, log) -> dict:
    """Recomendaciones por nivel para cada rol (sin búsqueda web: los precios reales los pone el programa con lo que ya sabe)."""
    from . import ranker

    settings = db.get_settings()
    todo = [r for r in roles() if (r["id"] in ids if ids else not r.get("recomendaciones") or r["recomendaciones"].get("desactualizada"))]
    names = {g["id"]: f"{g['marca']} {g['modelo']}" for g in guitars()}
    done = 0
    for n, r in enumerate(todo, 1):
        jobs.check_cancel()
        jobs.progress(n - 1, len(todo))
        log(f"Recomendando para «{r['nombre']}»…")
        ask = {
            "perfil": ranker.profile(settings),
            "rol": {
                "nombre": r["nombre"],
                "descripcion": r.get("descripcion"),
                "ya_lo_cubre": [names[x] for x in r.get("guitarras") or [] if x in names],
            },
        }
        res = ranker._call(
            json.dumps(ask, ensure_ascii=False),
            model=settings.get("claude_model") or "gemini-helium-high",
            system=RECO_SYSTEM,
            schema=RECO_SCHEMA,
            thinking=True,
            effort="medium",
            timeout=600,
            task="reco",
        )
        got = ranker._structured(res)
        got["niveles"] = sorted(
            (lv for lv in got.get("niveles") or [] if lv.get("nivel") in LEVELS),
            key=lambda lv: LEVELS.index(lv["nivel"]),
        )
        cur = roles()
        for x in cur:
            if x["id"] == r["id"]:
                x["recomendaciones"] = {**got, "at": db.now(), "desactualizada": False}
                done += 1
        db.update_settings({"my_roles": cur})
        if config.IS_CLOUD:
            db.mark("s:my_roles")
    return {"roles": done}
