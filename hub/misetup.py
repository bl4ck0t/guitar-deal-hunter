"""«Mi setup»: tus guitarras, lo que valen, en cuánto venderlas y cuáles entregarías en permuta.

Se guarda en los ajustes (my_guitars). Tasar usa los mismos agentes que las permutas
(investigador + tasador, con lo ya investigado reutilizado); las cuentas de venta las hace el código.
"""
from __future__ import annotations

import json
import re
import secrets

from . import db, jobs, trade

PERMUTA = ("si", "muy_buena", "no")  # sí / solo por una oferta muy buena / no
EDITABLE = ("marca", "modelo", "estado", "notas", "permuta", "venta", "precio_venta")
VALUED = ("key", "valor_clp", "valor_ejemplar", "certeza", "respaldo", "avisos_chile", "foto", "nombre", "specs", "tasada_at")


def _seed(settings: dict) -> list[dict]:
    """Primera vez: arma el setup con lo que dice tu perfil (YA TENGO y MIS PROPIOS AVISOS). Después lo editas tú."""
    text = settings.get("buyer_profile") or ""
    m = re.search(r"YA TENGO[^:]*:\s*([^\n]+)", text)
    names = [n.strip(" .") for n in re.split(r",| y ", m[1]) if n.strip(" .")] if m else []
    out = []
    for n in names:
        brand, _, model = n.partition(" ")
        g = {"id": secrets.token_hex(4), "marca": brand, "modelo": model or brand, "estado": 8, "notas": "", "permuta": False, "venta": False, "precio_venta": 0}
        ads = re.search(re.escape(model or brand) + r"[^$\n]{0,40}\$\s*([\d.]+)", text.split("MIS PROPIOS AVISOS", 1)[-1]) if "MIS PROPIOS AVISOS" in text else None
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


def sale(g: dict) -> dict:
    """En cuánto venderla, a partir de lo que vale este ejemplar."""
    v = g.get("valor_ejemplar")
    if not v:
        return {}
    r = lambda x: int(round(x / 10000) * 10000)
    out = {"publicar": r(v * 1.08), "rapida": r(v * 0.9), "justo": r(v)}
    p = g.get("precio_venta")
    if g.get("venta") and p:
        d = (p - v) / v
        out["tu_precio"] = {"diff": round(d * 100), "nota": "bien puesto" if -0.05 <= d <= 0.12 else
                            "caro: probablemente se demore o te pidan rebaja" if d > 0.12 else "barato: podrías pedir más"}
    return out


def _photo_dir():
    from .config import DATA_DIR
    return DATA_DIR / "setup"


def save_photo(gid: str, data_url: str) -> dict:
    """Tu propia foto de la guitarra: manda sobre cualquier otra."""
    import base64
    import binascii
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
    for old in folder.glob(f"{gid}.*"):
        old.unlink()
    (folder / f"{gid}{kind[1]}").write_bytes(data)
    g["foto_propia"] = f"{gid}{kind[1]}?v={secrets.token_hex(3)}"
    db.update_settings({"my_guitars": gs})
    return view()


def photo_path(gid: str):
    folder = _photo_dir()
    if not re.fullmatch(r"[0-9a-f]{8}", gid) or not folder.is_dir():
        return None
    return next(iter(folder.glob(f"{gid}.*")), None)


def _candidates(g: dict, log) -> list[dict]:
    """Avisos que podrían ser ese modelo: primero los que ya tiene el Hub (tu propio aviso primero); si hay pocos, se busca en Facebook."""
    from . import scoring
    from .relevance import normalize
    k = scoring.model_key({"brand": g["marca"], "model": g["modelo"], "verdict": "buena"}) or ""
    words = [w for w in re.findall(r"[a-z0-9]+", normalize(g["modelo"])) if len(w) >= 3]
    codes = [w for w in words if re.search(r"\d", w)]
    brand = normalize(g["marca"])

    def fits(title: str, key: str | None) -> bool:
        t = normalize(title)
        if key and (key == k or _same_model(k, key)):
            return True
        flat = t.replace(" ", "").replace("-", "")
        return bool(codes) and any(c in flat for c in codes) or (not codes and brand in t and all(w in t for w in words))

    mine = g.get("precio_venta")
    out = [{**l, "mine": bool(mine and l.get("price") == mine)} for l in db.list_listings(limit=5000)
           if l.get("photos") and fits(l["title"], scoring.model_key(l.get("ai")))]
    out.sort(key=lambda l: (not l["mine"], -(len(l.get("photos") or [])), -(l.get("ai_score") or 0)))
    out = out[:4]
    if len(out) < 2:
        log(f"Fotos: buscando «{g['marca']} {g['modelo']}» en Facebook…")
        try:
            from .scrapers import SCRAPERS
            found = SCRAPERS["facebook"].search(f"{g['marca']} {g['modelo']}", settings=db.get_settings())
            out += [{**x, "mine": False} for x in found if x.get("photos") and fits(x.get("title") or "", None)][:4 - len(out)]
        except Exception as exc:  # Facebook a veces pide iniciar sesión: se sigue con lo que haya
            log(f"Fotos: Facebook no respondió ({str(exc)[:80]}).")
    return out


def has_auto_photo(guitar: dict) -> bool:
    """Un intento fallido queda registrado, pero no cuenta como una foto disponible."""
    photo = guitar.get("foto_auto")
    return isinstance(photo, dict) and bool(photo.get("url"))


def find_photos(ids: list[str] | None, log) -> dict:
    """El agente de fotos: junta avisos candidatos y Sonnet elige la foto que de verdad es ese modelo."""
    from . import ranker
    todo = [g for g in guitars() if not g.get("foto_propia") and (g["id"] in ids if ids else not has_auto_photo(g))]
    done = 0
    for n, g in enumerate(todo, 1):
        jobs.check_cancel()
        jobs.progress(n - 1, len(todo))
        cands = _candidates(g, log)
        got = ranker.pick_setup_photo(g, cands, db.get_settings()) if cands else None
        cur = guitars()
        for x in cur:
            if x["id"] == g["id"]:
                x["foto_auto"] = {**got, "at": db.now()} if got else {"url": None, "at": db.now()}
        db.update_settings({"my_guitars": cur})
        done += bool(got)
        log(f"{g['marca']} {g['modelo']}: " + (("foto de tu aviso" if got["tuya"] else f"foto de «{got['de'][:40]}»") if got else "no encontré una foto de ese modelo"))
    return {"fotos": done, "de": len(todo)}


def view() -> dict:
    gs = guitars()
    s = db.get_settings()
    total = sum(g.get("valor_ejemplar") or 0 for g in gs)
    offer = sum(g.get("valor_ejemplar") or 0 for g in gs if g.get("permuta") in (True, "si"))
    return {"guitars": [{**g, "venta_sugerida": sale(g)} for g in gs], "total": total, "en_permuta": offer, "roles": _roles_view(gs),
            "presupuesto": s.get("budget_max_clp") or 0, "alcance_permuta": s.get("trade_max_clp") or 0, "sin_tasar": sum(not g.get("valor_ejemplar") for g in gs)}


def save(items: list[dict]) -> dict:
    """Guarda lo que editaste. La tasación la conserva el programa; si cambias marca o modelo, se borra para volver a tasar."""
    old = {g["id"]: g for g in guitars()}
    out = []
    for it in items[:40]:
        prev = old.get(it.get("id") or "", {})
        g = {"id": prev.get("id") or it.get("id") if prev else secrets.token_hex(4)}
        for k in EDITABLE:
            g[k] = it.get(k, prev.get(k))
        g["marca"], g["modelo"] = str(g["marca"] or "").strip()[:60], str(g["modelo"] or "").strip()[:80]
        if not g["marca"] or not g["modelo"]:
            raise ValueError("Cada guitarra necesita marca y modelo.")
        g["estado"] = max(1, min(10, int(g["estado"] or 8)))
        g["notas"] = str(g["notas"] or "")[:500]
        g["permuta"] = {True: "si", False: "no"}.get(g["permuta"], g["permuta"]) if g["permuta"] in (True, False, *PERMUTA) else "no"
        g["venta"] = bool(g["venta"])
        g["precio_venta"] = max(0, int(g["precio_venta"] or 0))
        if prev.get("foto_propia"):
            g["foto_propia"] = prev["foto_propia"]
        same = prev and (prev["marca"], prev["modelo"]) == (g["marca"], g["modelo"])
        if same:
            g.update({k: prev[k] for k in (*VALUED, "foto_auto") if k in prev})
            if prev.get("estado") != g["estado"] and prev.get("valor_clp"):
                from .scoring import fair_price
                g["valor_ejemplar"] = fair_price(prev["valor_clp"], float(g["estado"]))
        out.append(g)
    db.update_settings({"my_guitars": out})
    jobs.recompute()  # el alcance con permuta cambia el indicador de presupuesto
    return view()


def value(ids: list[str] | None, log) -> dict:
    """Tasa tus guitarras (todas las sin tasar, o las que pidas) con los mismos agentes de las permutas."""
    todo = [g for g in guitars() if (g["id"] in ids if ids else not g.get("valor_ejemplar"))]
    settings, done = db.get_settings(), 0
    for n, g in enumerate(todo, 1):
        jobs.check_cancel()
        jobs.progress(n - 1, len(todo))
        c = trade.card({"marca": g["marca"], "modelo": g["modelo"], "estado": g["estado"], "detalles": g.get("notas") or ""}, settings, log)
        f = c.get("ficha") or {}
        specs = [f.get("cuerdas") and f"{f['cuerdas']} cuerdas", f.get("escala") and f"escala {f['escala']}", f.get("mastil") and f"mástil {f['mastil']}",
                 f.get("puente"), f.get("pastillas"), f.get("origen")]
        got = {"key": c.get("key"), "valor_clp": c.get("valor_clp"), "valor_ejemplar": c.get("valor_ejemplar"), "certeza": c.get("certeza"),
               "respaldo": c.get("respaldo"), "avisos_chile": c.get("avisos_chile"), "foto": c.get("foto"), "nombre": f.get("nombre"),
               "specs": [x for x in specs if x], "tasada_at": db.now()}
        cur = guitars()  # lo editaste mientras tasaba: solo se actualiza esta guitarra
        for x in cur:
            if x["id"] == g["id"] and (x["marca"], x["modelo"]) == (g["marca"], g["modelo"]):
                x.update(got)
                done += bool(got["valor_ejemplar"])
        db.update_settings({"my_guitars": cur})
        log(f"{g['marca']} {g['modelo']}: " + (f"vale unos ${got['valor_ejemplar']:,}".replace(",", ".") if got["valor_ejemplar"] else c.get("error") or "sin precios suficientes"))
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

RECO_SCHEMA = {"type": "object", "properties": {
    "niveles": {"type": "array", "items": {"type": "object", "properties": {
        "nivel": {"type": "string", "enum": list(LEVELS)},
        "modelos": {"type": "array", "items": {"type": "object", "properties": {
            "marca": {"type": "string"}, "modelo": {"type": "string"}, "por_que": {"type": "string"}, "usado_clp": {"type": "integer"}, "buscar": {"type": "string"}},
            "required": ["marca", "modelo", "por_que", "usado_clp", "buscar"]}}}, "required": ["nivel", "modelos"]}},
    "nota": {"type": "string"}}, "required": ["niveles", "nota"]}


def roles() -> list[dict]:
    return db.get_settings().get("my_roles") or []


def save_roles(items: list[dict]) -> dict:
    """Crear, editar, ordenar y borrar roles: llega la lista completa en su orden. Las recomendaciones se conservan;
    si cambiaste el nombre o la descripción quedan marcadas como desactualizadas."""
    old = {r["id"]: r for r in roles()}
    ids = {g["id"] for g in guitars()}
    out = []
    for it in items[:20]:
        prev = old.get(it.get("id") or "")
        r = {"id": prev["id"] if prev else secrets.token_hex(4),
             "nombre": str(it.get("nombre") or "").strip()[:80], "descripcion": str(it.get("descripcion") or "").strip()[:600],
             "guitarras": [x for x in dict.fromkeys(it.get("guitarras") or []) if x in ids]}
        if not r["nombre"]:
            raise ValueError("Cada rol necesita un nombre.")
        if prev and prev.get("recomendaciones"):
            r["recomendaciones"] = {**prev["recomendaciones"], "desactualizada": prev["recomendaciones"].get("desactualizada")
                                    or (prev["nombre"], prev.get("descripcion")) != (r["nombre"], r["descripcion"])}
        out.append(r)
    db.update_settings({"my_roles": out})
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
                    models.append({**mo, "key": k, "valor": val and val.get("valor"), "certeza": val and val.get("certeza"),
                                   "publicadas": [{"id": l["id"], "title": l["title"], "price": l["price"], "score": l.get("ai_score")} for l in ads]})
                levels.append({**lv, "modelos": models})
            rec = {**rec, "niveles": levels}
        out.append({**r, "tienes": [{"id": x, "nombre": names[x].get("nombre") or f"{names[x]['marca']} {names[x]['modelo']}",
                                     "valor": names[x].get("valor_ejemplar"), "foto": names[x].get("foto")} for x in r.get("guitarras") or [] if x in names],
                    "recomendaciones": rec})
    return out


def recommend(ids: list[str] | None, log) -> dict:
    """Recomendaciones por nivel para cada rol (Sonnet, sin búsqueda web: los precios reales los pone el programa con lo que ya sabe)."""
    from . import ranker
    settings = db.get_settings()
    todo = [r for r in roles() if (r["id"] in ids if ids else not r.get("recomendaciones") or r["recomendaciones"].get("desactualizada"))]
    names = {g["id"]: f"{g['marca']} {g['modelo']}" for g in guitars()}
    done = 0
    for n, r in enumerate(todo, 1):
        jobs.check_cancel()
        jobs.progress(n - 1, len(todo))
        log(f"Recomendando para «{r['nombre']}»…")
        ask = {"perfil": ranker.profile(settings), "rol": {"nombre": r["nombre"], "descripcion": r.get("descripcion"),
                                                            "ya_lo_cubre": [names[x] for x in r.get("guitarras") or [] if x in names]}}
        res = ranker._call(json.dumps(ask, ensure_ascii=False), model=settings.get("claude_model") or "gemini-helium-high", system=RECO_SYSTEM, schema=RECO_SCHEMA,
                           thinking=True, effort="medium", timeout=600, task="reco")
        got = ranker._structured(res)
        got["niveles"] = sorted((lv for lv in got.get("niveles") or [] if lv.get("nivel") in LEVELS), key=lambda lv: LEVELS.index(lv["nivel"]))
        cur = roles()
        for x in cur:
            if x["id"] == r["id"]:
                x["recomendaciones"] = {**got, "at": db.now(), "desactualizada": False}
                done += 1
        db.update_settings({"my_roles": cur})
    return {"roles": done}

