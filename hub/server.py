"""API + interfaz web de Guitar Hub.  Ejecutar:  python -m hub"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import math
import re
import sys
import time
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, cambios, cloud_store, config, db, deal, imports, jobs, market_study, misetup, photos, provider_balances, ranker, sync, trade
from . import ai_bridge, mobile, scout
from .config import PORT, STATIC_DIR
from .scrapers import parse_capture

# Leer la base suelta y vuelve a pedir el turno de Python en cada fila. Con el reparto normal (5 ms), basta una tarea de fondo calculando
# para que la lista de guitarras pase de 0,02 s a más de 15 s y la app parezca pegada. Con turnos cortos ambas avanzan.
sys.setswitchinterval(.0005)

app = FastAPI(title="Guitar Hub", docs_url=None if config.IS_CLOUD else "/api/docs")
# La extensión del navegador envía capturas desde su propio origen chrome-extension://
app.add_middleware(CORSMiddleware, allow_origin_regex=r"^(chrome-extension|moz-extension)://.*$",
                   allow_methods=["*"], allow_headers=["*"])
# Compresión GZip para JSON grandes (/api/listings baja ~85 % de peso en móvil/4G).
app.add_middleware(GZipMiddleware, minimum_size=1024)

_PUBLIC_API_PATHS = {"/api/auth/login", "/api/auth/logout", "/api/auth/me", "/api/app/apk/info"}
_SYNC_API_PATHS = {"/api/sync/pull", "/api/sync/push", "/api/sync/photo", "/api/app/apk",
                   "/api/sync/worker/poll", "/api/sync/worker/answer", "/api/sync/worker/report"}
_CACHEABLE_API_PATHS = {"/api/listings", "/api/stats", "/api/setup", "/api/trades", "/api/searches", "/api/settings", "/api/models"}


def _photo_cache_headers() -> dict[str, str]:
    cc = "private, max-age=2592000, immutable" if auth.auth_required() else "public, max-age=2592000, immutable"
    return {"Cache-Control": cc}


@app.middleware("http")
async def protect_api_and_auth(request: Request, call_next):
    """Protege la API local contra accesos externos y exige login/sync-token en modo nube."""
    path = request.url.path
    if path == "/healthz":
        return await call_next(request)

    async def _serve_with_etag() -> Response:
        start = time.monotonic()
        resp = await _answer()
        if request.method == "GET" and (took := time.monotonic() - start) > 5:  # queda en app.log: si la app se siente pegada, ahí está el motivo
            config.note(f"respuesta lenta: {path} tardó {took:.0f} s")
        return resp

    async def _answer() -> Response:
        if request.method == "GET" and path in _CACHEABLE_API_PATHS:
            # El mismo estado de SQLite sirve consultas diferentes por mercado y filtro.
            from . import radar_cache

            etag = radar_cache.etag(radar_cache.resource_id(request), db.data_revision())
            if request.headers.get("if-none-match") == etag:
                return Response(
                    status_code=304,
                    headers={"ETag": etag, "Cache-Control": "private, no-cache", "Vary": "Accept-Encoding, X-Radar-Delta"},
                )
            resp = await call_next(request)
            if resp.status_code == 200:
                if "no-store" not in resp.headers.get("Cache-Control", ""):
                    resp.headers.setdefault("ETag", etag)
                resp.headers.setdefault("Cache-Control", "private, no-cache")
                resp.headers.setdefault("Vary", "Accept-Encoding")
            return resp
        resp = await call_next(request)
        if request.method == "GET" and path.startswith("/static/") and resp.status_code == 200:
            resp.headers.setdefault("Cache-Control", "public, max-age=3600")
        return resp

    # Modo nube / autenticación activa: fail-closed con cookie firmada o X-Hub-Sync-Token.
    if auth.auth_required():
        if path in _SYNC_API_PATHS:
            if not auth.verify_sync_token(request.headers.get("x-hub-sync-token")):
                return JSONResponse({"detail": "Token de sincronización inválido."}, status_code=401)
            return await call_next(request)
        if path in _PUBLIC_API_PATHS:
            return await call_next(request)
        if path.startswith("/api/") or path == "/img" or path.startswith("/download/"):
            user = auth.verify_session_token(request.cookies.get(auth.COOKIE_NAME))
            if not user:
                return JSONResponse({"detail": "Inicia sesión para continuar."}, status_code=401)
            # Protección CSRF en escrituras: si viene Origin, debe coincidir con el Host.
            origin = request.headers.get("origin")
            if request.method in {"POST", "PUT", "PATCH", "DELETE"} and origin:
                orig_host = (urlparse(origin).netloc or "").lower()
                req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").lower()
                if orig_host and req_host and orig_host != req_host:
                    return JSONResponse({"detail": "Origen no permitido."}, status_code=403)
        return await _serve_with_etag()

    # Modo local (PC): solo permite host local + mismo origen (o extensión Chrome autorizada).
    if not path.startswith("/api/"):
        return await _serve_with_etag()
    host = (request.headers.get("host") or "").lower()
    host_name = host.split(":", 1)[0]
    if host_name not in ("127.0.0.1", "localhost", "testserver"):
        return Response("Host local no permitido", status_code=403, media_type="text/plain")
    origin = request.headers.get("origin")
    local_origins = {f"http://{host}", f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
    is_extension = bool(origin and re.fullmatch(r"(?:chrome-extension|moz-extension)://[^/]+", origin))
    if is_extension:
        capture_allowed = path in ("/api/capture", "/api/import/capture") and request.method in ("POST", "OPTIONS")
        status_allowed = path == "/api/stats" and request.method == "GET"
        if not (capture_allowed or status_allowed):
            return Response("La extensión solo puede consultar el estado y enviar capturas", status_code=403, media_type="text/plain")
    elif origin and origin not in local_origins:
        return Response("Origen no permitido", status_code=403, media_type="text/plain")
    elif request.method in {"POST", "PUT", "PATCH", "DELETE"} and origin not in local_origins and host_name != "testserver":
        return Response("Origen local requerido", status_code=403, media_type="text/plain")
    return await _serve_with_etag()


@app.on_event("startup")
def _startup() -> None:
    db.conn()
    try:
        jobs.scrub_all()  # textos viejos que contradicen lo comprobado
    except Exception as exc:
        print("limpieza de textos:", exc)
    try:
        jobs.recompute()  # mantiene precios justos y veredictos (locales e internacionales) al día sin cuota IA
    except Exception as exc:
        print("recálculo inicial:", exc)
    for t in db.list_trades():  # permutas evaluadas antes de que existiera esto: su guitarra también entra a la búsqueda
        full = db.get_trade(t["id"])
        if full and full.get("status") == "listo" and "en_busqueda" not in full:
            try:
                trade.to_search(t["id"], full)
            except Exception as exc:
                print("permuta a la búsqueda:", exc)
    jobs.start_scheduler()
    mobile.start()


@app.on_event("shutdown")
def _shutdown() -> None:
    mobile.stop()
    cloud_store.save_now()


@app.get("/healthz")
def healthz() -> dict:
    st = cloud_store.status()
    return {
        "ok": True,
        "mode": config.APP_MODE,
        "version": config.APP_VERSION,
        "cloud_db": st["enabled"],
        "cloud_db_ok": st["ok"],
        "cloud_db_restored": st["restored"],
        "cloud_db_last_saved": st["last_saved_at"],
        "cloud_db_error": st["last_error"],
    }


@app.get("/api/app/apk/info")
def apk_info() -> dict:
    """Estado del instalador Android (.apk) publicado en el servidor."""
    meta = cloud_store.artifact_info("guitar-hub.apk")
    if not meta:
        return {"available": False}
    return {
        "available": True,
        "version": meta.get("version") or "",
        "size_bytes": int(meta.get("size_bytes") or 0),
        "updated_at": meta.get("updated_at") or "",
        "download_url": "/download/guitar-hub.apk",
    }


@app.post("/api/app/apk")
async def upload_apk(request: Request) -> dict:
    """Recibe el GuitarHub.apk compilado desde GitHub Actions (autenticado con X-Hub-Sync-Token)."""
    data = await request.body()
    if len(data) < 1024 or len(data) > 25_000_000:
        raise HTTPException(400, "Tamaño de APK inválido (debe ser entre 1 KB y 25 MB).")
    if not data.startswith(b"PK\x03\x04"):
        raise HTTPException(400, "El archivo no corresponde a un paquete APK/ZIP válido.")
    version = (request.headers.get("x-app-version") or config.APP_VERSION or "").strip()[:60]
    meta = cloud_store.save_artifact("guitar-hub.apk", data, version=version)
    return {"ok": True, **meta}


@app.get("/download/guitar-hub.apk")
def download_apk():
    """Descarga directa del instalador Android oficial de tu instancia (requiere login en nube)."""
    loaded = cloud_store.load_artifact("guitar-hub.apk")
    if not loaded:
        raise HTTPException(404, "Todavía no se ha publicado un APK en este servidor.")
    data, meta = loaded
    headers = {
        "Content-Disposition": 'attachment; filename="GuitarHub.apk"',
        "Cache-Control": "no-store",
        "X-App-Version": str(meta.get("version") or ""),
    }
    return Response(content=data, media_type="application/vnd.android.package-archive", headers=headers)


@app.get("/download/guitar-hub.mobileconfig")
def download_ios_profile(request: Request):
    """Genera un perfil Apple Web Clip (.mobileconfig) en pantalla completa para instalar Guitar Hub en iPhone."""
    import plistlib

    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    app_url = f"{proto}://{host}/" if host else "https://guitar-hub-rn7d.onrender.com/"
    icon_path = STATIC_DIR / "icon-512.png"
    icon_bytes = icon_path.read_bytes() if icon_path.is_file() else b""

    webclip: dict[str, Any] = {
        "FullScreen": True,
        "IgnoreManifestScope": False,
        "IsRemovable": True,
        "Label": "Guitar Hub",
        "PayloadDescription": "Instala Guitar Hub en pantalla completa en tu iPhone.",
        "PayloadDisplayName": "Guitar Hub",
        "PayloadIdentifier": "cl.bl4ck0t.guitarhub.webclip",
        "PayloadType": "com.apple.webClip.managed",
        "PayloadUUID": "7A1C4E90-4F2B-4B9E-8C2D-11A2B3C4D5E6",
        "PayloadVersion": 1,
        "Precomposed": True,
        "URL": app_url,
    }
    if icon_bytes:
        webclip["Icon"] = icon_bytes

    profile = {
        "PayloadContent": [webclip],
        "PayloadDescription": "Acceso directo en pantalla completa a tu instancia privada de Guitar Hub.",
        "PayloadDisplayName": "Guitar Hub (iPhone App)",
        "PayloadIdentifier": "cl.bl4ck0t.guitarhub.profile",
        "PayloadOrganization": "Guitar Hub",
        "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration",
        "PayloadUUID": "3D9E8A11-92F0-4E1A-A6B4-99F8E7D6C5B4",
        "PayloadVersion": 1,
    }
    xml_bytes = plistlib.dumps(profile, fmt=plistlib.FMT_XML)
    return Response(
        content=xml_bytes,
        media_type="application/x-apple-aspen-config",
        headers={
            "Content-Disposition": 'attachment; filename="GuitarHub.mobileconfig"',
            "Cache-Control": "no-store",
        },
    )


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)
    remember: bool = True


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict:
    req = auth.auth_required()
    user = auth.verify_session_token(request.cookies.get(auth.COOKIE_NAME)) if req else auth.configured_username()
    return {
        "auth_required": req,
        "authenticated": bool(user) or not req,
        "username": user or "",
        "cloud": config.IS_CLOUD,
        "version": config.APP_VERSION,
    }


@app.post("/api/auth/login")
def auth_login(body: LoginBody, request: Request):
    client_ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (request.client.host if request.client else "")
    if not auth.check_rate_limit(client_ip):
        raise HTTPException(429, "Demasiados intentos. Espera unos minutos antes de volver a probar.")
    if not auth.verify_credentials(body.username, body.password):
        raise HTTPException(401, "Usuario o contraseña incorrectos.")
    auth.clear_rate_limit(client_ip)
    token, ttl = auth.create_session_token(auth.configured_username(), remember=body.remember)
    is_https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    res = JSONResponse({"ok": True, "username": auth.configured_username()})
    res.set_cookie(
        key=auth.COOKIE_NAME,
        value=token,
        max_age=ttl,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return res


@app.post("/api/auth/logout")
def auth_logout():
    res = JSONResponse({"ok": True})
    res.delete_cookie(key=auth.COOKIE_NAME, path="/")
    return res


@app.get("/api/sync/pull")
def api_sync_pull() -> dict:
    return sync.export_pull_payload()


@app.post("/api/sync/push")
async def api_sync_push(request: Request) -> dict:
    # En otro hilo: guardar y respaldar toma varios segundos, y mientras tanto el celular quedaba esperando.
    return await run_in_threadpool(_receive, await request.body(), request.headers.get("content-encoding", ""))


def _receive(raw: bytes, encoding: str) -> dict:
    if encoding.lower() == "gzip" or raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except OSError as exc:
            raise HTTPException(400, f"Payload gzip inválido: {exc}")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, f"JSON inválido: {exc}")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Se esperaba un objeto JSON.")
    return sync.apply_push_payload(payload)


@app.get("/api/sync/photo")
def api_sync_photo(key: str) -> Response:
    """Una foto que subiste desde el celular a Mi setup o a una permuta, para que también quede en tu PC."""
    blob = db.get_photo_blob(key) if key.startswith(("setup:", "permuta:")) else None
    if not blob:
        raise HTTPException(404, "Foto no encontrada")
    return Response(blob[0], media_type=blob[1])


@app.post("/api/sync/now")
def api_sync_now() -> dict:
    if config.IS_CLOUD:
        raise HTTPException(400, "La sincronización se inicia desde tu PC.")
    url, tok = sync.cloud_configured()
    if not url or not tok:
        raise HTTPException(400, "Configura primero la URL de producción y el Sync Token en Ajustes → Sincronización Nube.")
    return _start("sync", "Sincronizar con nube", lambda log: sync.sync_with_cloud(log))


# ------------------------------------------------------------------ listings
@app.get("/api/stats", response_model=dict)
def stats(request: Request, scope: Literal["", "local", "international", "import"] = "") -> Response:
    from . import radar_cache

    return radar_cache.read_stats(request, scope)


@app.get("/api/provider-balances")
def provider_balance_status(refresh: bool = False) -> dict:
    return provider_balances.get_provider_balances(force=refresh)


@app.get("/api/analysis-status")
def analysis_status() -> dict:
    """Avance del análisis gradual y uso de cada agente. Solo tiene sentido en el PC, que es donde corre."""
    if config.IS_CLOUD:
        raise HTTPException(404, "El análisis automático corre en tu PC.")
    from . import cola
    return cola.status(db.get_settings())


@app.get("/api/listings", response_model=list[dict] | dict)
def listings(request: Request, q: str = "", source: str = "", scope: Literal["", "local", "international", "import"] = "",
             region: str = "", brand: str = "", sort: str = "score", hidden: bool = False, favorites: bool = False,
             verdict: str = "", min_price: int | None = None, max_price: int | None = None,
             discarded: bool = False, stage: str = "", dropped: bool = False, limit: int = Query(5000, ge=1, le=5000)) -> Response:
    from . import radar_cache

    return radar_cache.read_listings(
        request, q=q, source=source, scope=scope, region=region, brand=brand, sort=sort, show_hidden=hidden, favorites=favorites,
        verdict=verdict, min_price=min_price, max_price=max_price, limit=limit, discarded=discarded, stage=stage, dropped=dropped,
    )


IMPORT_CONFIG_KEYS = (
    "import_freight_usd",
    "import_us_shipping_usd",
    "import_insurance_pct",
    "import_courier_fee_usd",
    "import_customs_broker_clp",
    "import_tlc_usa",
    "import_other_clp",
)


@app.get("/api/imports")
def imported_guitars() -> list[dict]:
    return imports.list_with_comparison()


@app.get("/api/imports/config")
def get_import_config() -> dict:
    from . import fichas
    settings = db.get_settings()
    estimate = imports.estimate(0, settings=settings)
    euro_clp = fichas.euro()
    return {
        "settings": {key: settings[key] for key in IMPORT_CONFIG_KEYS},
        "rate_clp": estimate["rate_clp"],
        "euro_clp": euro_clp,
        "rates_to_usd": imports.currency_rates_to_usd(estimate["rate_clp"], euro_clp),
    }


@app.post("/api/imports/config")
def update_import_config(body: dict[str, Any]) -> dict:
    values: dict[str, Any] = {}
    for key in IMPORT_CONFIG_KEYS:
        if key not in body:
            continue
        value = body[key]
        if key == "import_tlc_usa":
            values[key] = bool(value)
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise HTTPException(400, "Los costos deben ser números finitos iguales o mayores que cero.")
            values[key] = value
    settings = db.update_settings(values)
    result = imports.recalculate(settings)
    jobs.recompute()
    return {**result, "settings": {key: settings[key] for key in IMPORT_CONFIG_KEYS}}


IMPORT_SOURCE_LITERAL = Literal[
    "reverb", "sweetwater", "guitarcenter", "thomann", "ebay",
    "digimart", "ishibashi", "andertons", "musicstore", "international",
]


class ImportManualBody(BaseModel):
    title: str = Field(min_length=3, max_length=220)
    price_usd: float = Field(gt=0, le=50_000_000)
    currency: Literal["USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CHF"] = "USD"
    url: str = Field(min_length=10, max_length=2000)
    source: IMPORT_SOURCE_LITERAL | None = None
    condition: str | None = Field(None, max_length=60)
    us_shipping_usd: float | None = Field(None, ge=0, le=500_000)
    direct_shipping_usd: float | None = Field(None, ge=0, le=500_000)
    origin: Literal["usa", "other"] | None = None
    seller_country: str | None = Field(None, max_length=4)
    photo_url: str | None = Field(None, max_length=2000)
    description: str | None = Field(None, max_length=2000)


@app.post("/api/imports/manual")
def add_import_manual(body: ImportManualBody) -> dict:
    try:
        return imports.add_manual(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class ImportDiscoverBody(BaseModel):
    query: str = Field(min_length=2, max_length=120)
    min_usd: float = Field(0, ge=0, le=50000)
    max_usd: float = Field(3500, gt=0, le=100000)
    region: str = Field("", max_length=16)


@app.post("/api/imports/discover")
def discover_imports(body: ImportDiscoverBody) -> dict:
    try:
        return imports.discover(body.query, body.min_usd, body.max_usd, region=body.region)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class ImportOriginBody(BaseModel):
    origin: Literal["usa", "other"]


@app.patch("/api/imports/{lid}/origin")
def patch_import_origin(lid: str, body: ImportOriginBody) -> dict:
    try:
        imports.set_item_origin(lid, body.origin)
        jobs.recompute()
        row = db.get_listing(lid)
        return {**row, "ficha": jobs.ficha_of(row.get("ai"))} if row else {}
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/imports/{lid}")
def delete_import_item(lid: str) -> dict:
    row = db.get_listing(lid)
    if not row or db.is_local_source(row["source"]):
        raise HTTPException(404, "Guitarra internacional no encontrada")
    db.delete_listing(lid)
    return {"ok": True}


@app.post("/api/imports/rank")
def rank_imports() -> dict:
    ids = [row["id"] for row in db.listings_to_rank(limit=5000, scope="international")]
    if not ids:
        return {"ranked": 0}
    return _start("rank", "Rankear guitarras internacionales", lambda log: jobs.rank_pending(log, ids, scope="international"))


@app.post("/api/imports/recheck")
def recheck_imports() -> dict:
    return _start("recheck", "Actualizar precios internacionales", lambda log: imports.recheck_all_reverb(log))


def _detail(row: dict) -> dict:
    """El aviso con todo lo que muestra su ficha: modelo investigado, cómo conseguirla y a cuánto comprarla."""
    ficha = jobs.ficha_of(row.get("ai"))
    return {**row, "trato": deal.of(row, db.get_settings()), "ficha": ficha, "buy_plan": market_study.buying_strategy(row, ficha)}


@app.get("/api/listings/{lid}")
def listing(lid: str) -> dict:
    row = db.get_listing(lid)
    if not row:
        raise HTTPException(404, "Aviso no encontrado")
    return _detail(row)


class ListingPatch(BaseModel):
    favorite: bool | None = None
    hidden: bool | None = None
    hidden_why: Literal["no_interesa", "vendido", "no_resulto"] | None = None  # motivo al descartarlo; se borra al recuperarlo
    notes: str | None = None
    stage: Literal["", "interesa", "contactado", "negociando", "visita", "comprada"] | None = None
    is_guitar: bool | None = None  # corrección manual del filtro
    price: int | None = Field(None, ge=1, le=500_000_000)


@app.patch("/api/listings/{lid}")
def patch_listing(lid: str, body: ListingPatch) -> dict:
    if not db.get_listing(lid):
        raise HTTPException(404, "Aviso no encontrado")
    fields = body.model_dump(exclude_none=True)
    new_price = fields.pop("price", None)
    why = fields.pop("hidden_why", None)
    if "hidden" in fields:
        fields["hidden_why"] = why if fields["hidden"] else None
    if "stage" in fields:
        fields["stage"] = fields["stage"] or None
    if "is_guitar" in fields:
        fields["kind_user"] = "guitarra" if fields.pop("is_guitar") else "otro"
    if new_price is not None:
        db.update_price(lid, new_price)
        jobs.recompute()
    if fields:
        db.update_listing(lid, **fields)
        db.mark(*(f"l:{lid}:{k}" for k in cambios.FIELDS if k in fields))
    return _detail(db.get_listing(lid))


@app.post("/api/listings/{lid}/reprice")
def reprice_listing_endpoint(lid: str) -> dict:
    """Economista + Tasador: fuerza búsqueda fresca de ventas usadas y precio nueva en tienda para este aviso."""
    if config.IS_CLOUD:
        raise HTTPException(403, "La re-tasación web corre desde tu PC local y luego se sincroniza a la nube.")
    if not db.get_listing(lid):
        raise HTTPException(404, "Aviso no encontrado")
    return _start("reprice", "Economista: tasar modelo", lambda log: jobs.reprice_listing(lid, log))


@app.post("/api/listings/{lid}/analyze")
def analyze_listing(lid: str) -> dict:
    row = db.get_listing(lid)
    if not row:
        raise HTTPException(404, "Aviso no encontrado")

    def work(log):
        return {"id": lid, "score": jobs.verify_one(lid, log)["ai_score"]}

    return _start("verify", "Investigar y verificar", work)


@app.post("/api/listings/{lid}/recheck")
def recheck_listing(lid: str) -> dict:
    """Vuelve a abrir el aviso: precio actual, descripción y si se vendió."""
    if config.IS_CLOUD:
        raise HTTPException(400, "La revisión en vivo de Facebook/Mercado Libre corre en tu PC y se sincroniza automáticamente.")
    row = db.get_listing(lid)
    if not row:
        raise HTTPException(404, "Aviso no encontrado")
    if row["source"] == "mercadolibre":
        import webbrowser
        webbrowser.open(row["url"])
        return {"opened_ml": True, "message": "Abriendo el aviso en Chrome: envíalo con la extensión del Hub o usa «✎ Precio»."}
    if row["source"] == "reverb":
        def work_reverb(log):
            log(f"Consultando Reverb en vivo para «{row['title'][:60]}»…")
            res = imports.recheck_reverb(row)
            if not res.get("ok"):
                raise RuntimeError(res.get("message") or "No pude consultar Reverb.")
            jobs.recompute()
            log(res["message"])
            return {"id": lid, "message": res["message"]}
        return _start("recheck", "Revisar precio en Reverb", work_reverb)
    if row["source"] != "facebook":
        raise HTTPException(400, "Usa «✎ Precio» para actualizar el precio de esta tienda o vuelve a importarla.")

    def work(log):
        log(f"Revisando «{row['title'][:60]}»…")
        if not jobs.read_details(log, row["source"], [row]):
            raise RuntimeError("No pude leer el aviso: puede estar eliminado o pedir login. Ábrelo en tu navegador.")
        jobs.recompute()
        now = db.get_listing(lid)
        sold = bool((now["attributes"] or {}).get("Vendido"))
        msg = "Figura como vendido." if sold else (
            f"Cambió de precio: ${row['price']:,} → ${now['price']:,}".replace(",", ".") if row["price"] and now["price"] != row["price"]
            else "Sigue publicado al mismo precio.")
        log(msg)
        return {"id": lid, "message": msg}

    return _start("recheck", "Revisar aviso", work)


@app.post("/api/listings/{lid}/message")
def listing_message(lid: str) -> dict:
    """Borrador para el vendedor. El Hub nunca envía mensajes."""
    row = db.get_listing(lid)
    if not row:
        raise HTTPException(404, "Aviso no encontrado")
    try:
        return {"text": ranker.seller_message(row, db.get_settings())}
    except ranker.ClaudeError as exc:
        raise HTTPException(502, str(exc))


class NoteCreateBody(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    rescore: bool = True


class RescoreBody(BaseModel):
    text: str | None = Field(None, max_length=1200)


@app.post("/api/listings/{lid}/notes")
def add_listing_note(lid: str, body: NoteCreateBody) -> dict:
    if not db.get_listing(lid):
        raise HTTPException(404, "Aviso no encontrado")
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Escribe una nota antes de publicar.")
    row, entry = db.add_note_entry(lid, "user", text)
    if not row:
        raise HTTPException(404, "Aviso no encontrado")
    if body.rescore:
        try:
            row = jobs.rescore(lid, reply_to=entry.get("id"))
        except ranker.ClaudeError as exc:
            raise HTTPException(502, str(exc))
    elif (row.get("ai") or {}).get("analysis"):  # guardada sin IA: al menos se avisa que el análisis no la conoce
        db.update_listing(lid, ai={**row["ai"], "analysis_old": True})
        row = db.get_listing(lid)
    return {**row, "ficha": jobs.ficha_of(row.get("ai"))}


@app.delete("/api/listings/{lid}/notes/{note_id}")
def delete_listing_note(lid: str, note_id: str) -> dict:
    row = jobs.delete_note(lid, note_id)
    if not row:
        raise HTTPException(404, "Aviso no encontrado")
    return {**row, "ficha": jobs.ficha_of(row.get("ai"))}


@app.post("/api/listings/{lid}/rescore")
def rescore_listing(lid: str, body: RescoreBody | None = None) -> dict:
    if not db.get_listing(lid):
        raise HTTPException(404, "Aviso no encontrado")
    reply_to = None
    if body and body.text and body.text.strip():
        _, entry = db.add_note_entry(lid, "user", body.text.strip())
        reply_to = entry.get("id")
    try:
        row = jobs.rescore(lid, reply_to=reply_to)
        return {**row, "ficha": jobs.ficha_of(row.get("ai"))}
    except ranker.ClaudeError as exc:
        raise HTTPException(502, str(exc))


@app.post("/api/listings/{lid}/explain")
def explain_listing(lid: str, force: bool = False) -> dict:
    row = db.get_listing(lid)
    if not row:
        raise HTTPException(404, "Aviso no encontrado")
    if not row.get("ai"):
        raise HTTPException(400, "Este aviso aún no tiene puntaje.")
    try:
        jobs.explain_one(lid, force)
        return listing(lid)
    except ranker.ClaudeError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/listings/{lid}/explain")
def explain_progress(lid: str) -> dict:
    return {"text": jobs.explain_live.get(lid, "")}


class AskBody(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    ids: list[str] | None = Field(None, max_length=10)  # vacío = todas las guitarras del mercado activo
    scope: Literal["", "local", "international", "import"] = ""
    brand: str = Field("", max_length=60)


@app.post("/api/ask")
def ask(body: AskBody) -> dict:
    rows = [r for r in map(db.get_listing, body.ids) if r] if body.ids else db.list_listings(scope=body.scope, brand=body.brand, limit=150)
    if not rows:
        raise HTTPException(400, f"No hay avisos de {body.brand} guardados en esta pestaña." if body.brand else "Todavía no hay avisos guardados en esta pestaña.")
    try:
        return ranker.ask(body.question, rows, db.get_settings())
    except ranker.ClaudeError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/export.csv")
def export_csv(scope: Literal["", "local", "international", "import"] = "", brand: str = "") -> Response:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["puntaje", "veredicto", "titulo", "precio", "precio_justo", "marca", "modelo", "origen", "ubicacion",
                "seguimiento", "favorito", "notas", "resumen", "url"])
    for l in db.list_listings(scope=scope, brand=brand, limit=5000):
        ai = l.get("ai") or {}
        row = [ai.get("score"), ai.get("verdict"), l["title"], l["price"], ai.get("fair_price_clp"), l.get("brand") or ai.get("brand"), ai.get("model"),
               ai.get("origin"), l["location"], l["stage"], "sí" if l["favorite"] else "", l["notes"], ai.get("headline"), l["url"]]
        # Excel ejecuta como fórmula lo que parte con estos caracteres, y los títulos los escriben terceros.
        w.writerow(["'" + v if isinstance(v, str) and v[:1] in "=+-@\t" and v else v for v in row])
    suffix = "-local" if scope == "local" else "-internacional" if scope in ("international", "import") else ""
    if brand:
        slug = re.sub(r"[^a-z0-9]+", "-", brand.lower()).strip("-")
        if slug:
            suffix += f"-{slug}"
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=guitar-hub{suffix}.csv"})


# ------------------------------------------------------------------ jobs
@app.post("/api/job/cancel")
def cancel_job() -> dict:
    if (jobs.current() or {}).get("kind") == "catalogo" and jobs.busy():
        jobs.catalogo.stop()  # detenerla es no seguir: si no, el piloto la retomaría
    return {"cancelled": jobs.cancel()}


class CatalogBody(BaseModel):
    modo: Literal["light", "opus", "astra", "parar", "corrido", "pausado"]


@app.get("/api/catalog")
def catalog_status() -> dict:
    now = jobs.current() if jobs.busy() else None  # mientras corre otra tarea, el catálogo espera su turno
    return {**jobs.catalogo.status(), "espera": now["label"] if now and now["kind"] != "catalogo" else ""}


@app.post("/api/catalog")
def catalog(body: CatalogBody) -> dict:
    """Pasa todo el catálogo por la IA. En pausa sigue solo; «parar» lo deja donde va."""
    if config.IS_CLOUD:
        raise HTTPException(400, "El catálogo se actualiza en tu PC y luego se sincroniza aquí.")
    if body.modo in ("corrido", "pausado"):
        jobs.catalogo.pace(body.modo == "corrido")
        return jobs.catalogo.status()
    if body.modo == "parar":
        jobs.catalogo.stop()
        if (jobs.current() or {}).get("kind") == "catalogo":
            jobs.cancel()
        return jobs.catalogo.status()
    if jobs.busy():
        raise HTTPException(409, "Ya hay una tarea en curso.")
    jobs.catalogo.begin(body.modo)
    _start("catalogo", jobs.catalogo.MODES[body.modo], jobs.catalogo.run)
    return jobs.catalogo.status()


class VerifyTopBody(BaseModel):
    limit: int = Field(5, ge=1, le=15)
    scope: Literal["", "local", "international", "import"] = ""


@app.post("/api/verify-top")
def verify_top(body: VerifyTopBody) -> dict:
    sc = "international" if body.scope == "import" else body.scope
    tag = " (Local)" if sc == "local" else " (Internacional)" if sc == "international" else ""
    return _start(
        "verify",
        f"Analizar las más importantes{tag}",
        lambda log: {
            "judged": jobs.vara.run(log),
            "appraised": jobs.tasacion.run(log),
            "upgrades": jobs.mejoras.run(log),
            "looked": jobs.revision.look(log, 2 * body.limit) if sc != "international" else 0,
            "verified": jobs.analyze_top(log, body.limit, scope=sc),
            "priced": jobs.equipo.price_top(log, scope=sc),
            "decided": jobs.equipo.decide_top(log, scope=sc),
        },
    )


class RefreshBody(BaseModel):
    search_ids: list[int] | None = None
    rank: bool | None = None


@app.post("/api/refresh")
def refresh(body: RefreshBody) -> dict:
    if config.IS_CLOUD:
        raise HTTPException(400, "Las búsquedas automáticas corren en tu PC y luego se sincronizan aquí.")
    return _start("refresh", "Buscar y rankear", lambda log: jobs.refresh(log, body.search_ids, body.rank))


class FreshnessBody(BaseModel):
    scope: Literal["", "local", "international", "import"] = ""
    limit: int = Field(40, ge=5, le=100)


@app.post("/api/sync-freshness")
def sync_freshness(body: FreshnessBody) -> dict:
    if config.IS_CLOUD:
        raise HTTPException(400, "La revisión de precios/vendidos corre en tu PC y luego se sincroniza aquí.")
    sc = "international" if body.scope == "import" else body.scope
    inc_fb = sc != "international"
    inc_rv = sc != "local"
    label = "Revisar precios y vendidos (Local)" if sc == "local" else "Actualizar precios internacionales" if sc == "international" else "Revisar precios y vendidos"
    return _start(
        "recheck",
        label,
        lambda log: jobs.sync_freshness(log, fb_limit=body.limit, include_fb=inc_fb, include_reverb=inc_rv, reverb_hours=0 if sc == "international" else 6),
    )


@app.post("/api/scout")
def identify_deals() -> dict:
    if config.IS_CLOUD:
        raise HTTPException(400, "Solicita la revisión desde el control móvil.")
    return _start("identify", "Investigar oportunidades", lambda log: scout.investigate(log, 6))


def _require_cloud() -> None:
    if not config.IS_CLOUD:
        raise HTTPException(404, "Solo disponible en el servidor móvil.")


class MobileRequest(BaseModel):
    kind: Literal["refresh", "recheck", "identify", "cancel"]


@app.post("/api/mobile/request")
def mobile_request(body: MobileRequest) -> dict:
    _require_cloud()
    try:
        return mobile.cancel() if body.kind == "cancel" else mobile.enqueue(body.kind)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))


class WorkerPoll(BaseModel):
    ai: bool = False
    search: bool = False
    idle: bool = False


class WorkerReport(BaseModel):
    lease: str = Field(min_length=1, max_length=64)
    state: Literal["running", "done", "error", "blocked", "partial"]
    counts: dict[str, int] = Field(default_factory=dict)


class WorkerAnswer(BaseModel):
    job_id: str = Field(min_length=1, max_length=64)
    text: str = Field("", max_length=200_000)
    model: str = Field("", max_length=96)


@app.post("/api/sync/worker/poll")
def worker_poll(body: WorkerPoll) -> Response:
    _require_cloud()
    return JSONResponse(mobile.poll(search=body.search, ai=body.ai, idle=body.idle),
                        headers={"Cache-Control": "no-store, private"})


@app.post("/api/sync/worker/report")
def worker_report(body: WorkerReport) -> dict:
    _require_cloud()
    return {"ok": mobile.report(body.lease, body.state, body.counts)}


@app.post("/api/sync/worker/answer")
def worker_answer(body: WorkerAnswer) -> dict:
    _require_cloud()
    return {"ok": ai_bridge.finish(body.job_id, body.text, body.model)}


class RankBody(BaseModel):
    ids: list[str] | None = None
    all: bool = False  # re-analizar todo, no solo lo pendiente
    scope: Literal["", "local", "international", "import"] = ""


@app.post("/api/rank")
def rank(body: RankBody) -> dict:
    sc = "international" if body.scope == "import" else body.scope
    if body.all:
        for l in db.list_listings(scope=sc, limit=5000):
            fields = {"ai": {k: v for k, v in l["ai"].items() if k != "verified"}} if (l["ai"] or {}).get("verified") else {}
            db.update_listing(l["id"], ai_stale=True, **fields)
    tag = " (Local)" if sc == "local" else " (Internacional)" if sc == "international" else ""
    return _start("rank", f"Rankear avisos{tag}", lambda log: jobs.rank_pending(log, body.ids, scope=sc))


@app.get("/api/market-study")
def get_market_study() -> dict:
    """Devuelve el estudio de mercado global combinado con telemetría local en vivo por segmento."""
    return market_study.get_study()


@app.post("/api/market-study/run")
def run_market_study() -> dict:
    """Lanza el agente de estudio de mercado global (WebSearch) y recalcula precios justos."""
    if config.IS_CLOUD:
        raise HTTPException(403, "El estudio de mercado IA corre desde tu PC local y luego se sincroniza a la nube.")
    return _start("market_study", "Estudio de mercado global", jobs.run_market_study_job)


@app.get("/api/job")
def job() -> dict:
    result = {"current": jobs.current(), "history": jobs.history()}
    if config.IS_CLOUD:
        result["mobile"] = mobile.status()
        result["ai_bridge_online"] = ai_bridge.online()
    return result


def _start(kind, label, fn) -> dict:
    try:
        return jobs.start(kind, label, fn)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))


class Facts(BaseModel):
    cuerdas: int | None = Field(None, ge=4, le=12)
    puente: Literal["fijo", "trémolo"] | None = None
    mastil: Literal["apernado", "pasante", "encolado"] | None = None


@app.post("/api/listings/{lid}/facts")
def correct_facts(lid: str, body: Facts) -> dict:
    """Lo que el usuario corrige es definitivo; luego se vuelve a evaluar con eso (gasta un poco de cuota)."""
    row = db.get_listing(lid)
    if not row:
        raise HTTPException(404, "Aviso no encontrado")
    facts = body.model_dump(exclude_none=True)
    db.update_listing(lid, seen={**(row.get("seen") or {}), **facts, "revisado": 1, "por_ti": 1})
    db.mark(f"l:{lid}:seen")
    return _start("verify", "Evaluar con tu corrección", lambda log: {"id": lid, "score": jobs.verify_one(lid, log)["ai_score"]})


# ------------------------------------------------------------------ permutas
class TradeMsg(BaseModel):
    text: str = Field("", max_length=2000)
    images: list[str] = Field(default_factory=list, max_length=8)  # data URL de cada foto


def _trade_or_404(tid: int) -> dict:
    t = db.get_trade(tid)
    if not t:
        raise HTTPException(404, "Permuta no encontrada")
    if t.get("status") == "trabajando" and tid not in trade._running:  # la app se cerró a mitad de camino
        t.update(status="error", error="Se interrumpió al cerrar la app. Escribe de nuevo para retomarla.")
        db.save_trade(tid, t)
    return {**t, "id": tid}


@app.get("/api/trades")
def trades() -> list[dict]:
    return db.list_trades()


@app.get("/api/trades/{tid}")
def get_trade(tid: int) -> dict:
    return _trade_or_404(tid)


def _send(tid: int | None, body: TradeMsg) -> dict:
    try:
        return trade.send(tid, body.text, body.images)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/trades")
def new_trade(body: TradeMsg) -> dict:
    return _send(None, body)


@app.get("/api/trades/{tid}/fotos/{name}")
def trade_photo(tid: int, name: str):
    p = trade.photo_path(tid, name)
    if not p:
        raise HTTPException(404, "Foto no encontrada")
    return FileResponse(p, media_type=photos.guess_type(p), headers=_photo_cache_headers())


@app.post("/api/trades/{tid}/messages")
def trade_message(tid: int, body: TradeMsg) -> dict:
    _trade_or_404(tid)
    return _send(tid, body)


@app.delete("/api/trades/{tid}")
def delete_trade(tid: int) -> dict:
    trade.remove(tid)
    db.mark(f"t:{tid}", gone=True)
    return {"ok": True}


# ------------------------------------------------------------------ mi setup
@app.get("/api/setup")
def setup_view() -> dict:
    return misetup.view()


class SetupBody(BaseModel):
    guitars: list[dict] = Field(default_factory=list, max_length=40)


@app.put("/api/setup")
def setup_save(body: SetupBody) -> dict:
    try:
        return misetup.save(body.guitars)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


class SetupValue(BaseModel):
    ids: list[str] | None = None


class PhotoBody(BaseModel):
    image: str = Field(max_length=12_000_000)
    make_cover: bool = True


class SetupCoverBody(BaseModel):
    own_name: str | None = Field(None, max_length=60)
    url: str | None = Field(None, max_length=2000)
    preview_token: str | None = Field(None, max_length=40)
    source: str = Field("", max_length=80)
    title: str = Field("", max_length=160)
    mine: bool = False


@app.patch("/api/setup/{gid}")
def setup_patch_guitar(gid: str, body: dict[str, Any]) -> dict:
    try:
        return misetup.update_guitar(gid, body)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/setup/{gid}")
def setup_delete_guitar(gid: str) -> dict:
    try:
        return misetup.delete_guitar(gid)
    except LookupError as exc:
        raise HTTPException(404, str(exc))


class Received(BaseModel):
    tipo: str = "guitarra"
    marca: str = Field(min_length=1, max_length=60)
    modelo: str = Field(min_length=1, max_length=80)
    estado: int = Field(8, ge=1, le=10)
    valor_manual: int = Field(0, ge=0, lt=1_000_000_000)
    permuta: str = "no"


class SaleBody(BaseModel):
    monto: int = Field(0, ge=0, lt=1_000_000_000)
    sumar: bool = True
    recibido: Received | None = None


@app.post("/api/setup/{gid}/vender")
def setup_sell(gid: str, body: SaleBody) -> dict:
    try:
        return misetup.sell(gid, body.monto, sumar=body.sumar, recibido=body.recibido and body.recibido.model_dump())
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/setup/ventas/{sid}/deshacer")
def setup_undo_sale(sid: str) -> dict:
    try:
        return misetup.undo_sale(sid)
    except LookupError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/setup/{gid}/foto")
def setup_photo(gid: str, body: PhotoBody) -> dict:
    try:
        return misetup.save_photo(gid, body.image, make_cover=body.make_cover)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/setup/{gid}/foto")
def setup_photo_file(gid: str):
    p = misetup.photo_path(gid)
    if not p:
        raise HTTPException(404, "Sin foto")
    return FileResponse(p, media_type=photos.guess_type(p), headers={"Cache-Control": "private, max-age=300"})


@app.get("/api/setup/{gid}/foto/{name}")
def setup_photo_named(gid: str, name: str):
    p = misetup.photo_path(gid, name)
    if not p:
        raise HTTPException(404, "Sin foto")
    return FileResponse(p, media_type=photos.guess_type(p), headers=_photo_cache_headers())


@app.delete("/api/setup/{gid}/foto/{name}")
def setup_photo_delete(gid: str, name: str) -> dict:
    try:
        return misetup.delete_photo(gid, name)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.put("/api/setup/{gid}/foto-cover")
def setup_photo_cover(gid: str, body: SetupCoverBody) -> dict:
    try:
        return misetup.set_cover_photo(
            gid,
            own_name=body.own_name,
            url=body.url,
            preview_token=body.preview_token,
            source=body.source,
            title=body.title,
            mine=body.mine,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/setup/photo-preview/{token}")
def setup_photo_preview(token: str):
    data = misetup.preview_bytes(token)
    if not data:
        raise HTTPException(404, "Vista previa no disponible")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/setup/{gid}/photo-candidates")
def setup_photo_candidates(gid: str, q: str = "") -> dict:
    try:
        return misetup.photo_candidates(gid, query=q)
    except LookupError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/setup/fotos")
def setup_find_photos(body: SetupValue) -> dict:
    if body.ids:
        n = len([g for g in misetup.guitars() if g["id"] in body.ids])
    else:
        n = len([g for g in misetup.guitars() if not misetup._own_photo_names(g) and not misetup.has_auto_photo(g)])
    if not n:
        raise HTTPException(400, "Todas tus guitarras ya tienen foto. Abre cualquier guitarra para buscar o elegir otra.")
    return _start("setup", f"Buscando fotos de {n} guitarra{'s' if n > 1 else ''} de tu setup", lambda log: misetup.find_photos(body.ids, log))


class RolesBody(BaseModel):
    roles: list[dict] = Field(default_factory=list, max_length=20)


@app.put("/api/setup/roles")
def setup_roles(body: RolesBody) -> dict:
    try:
        return misetup.save_roles(body.roles)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/setup/recomendar")
def setup_recommend(body: SetupValue) -> dict:
    n = len([r for r in misetup.roles() if (r["id"] in body.ids if body.ids else not r.get("recomendaciones") or r["recomendaciones"].get("desactualizada"))])
    if not n:
        raise HTTPException(400, "Todos los roles ya tienen recomendaciones al día.")
    return _start("setup", f"Recomendando guitarras para {n} rol{'es' if n > 1 else ''}", lambda log: misetup.recommend(body.ids, log))


@app.post("/api/setup/tasar")
def setup_value(body: SetupValue) -> dict:
    n = len([g for g in misetup.guitars() if not misetup.gear(g) and (g["id"] in body.ids if body.ids else not g.get("valor_ejemplar"))])
    if not n:
        raise HTTPException(400, "No hay guitarras por tasar. El valor de un equipo lo pones tú en su ficha.")
    return _start("setup", f"Tasando {n} guitarra{'s' if n > 1 else ''} de tu setup", lambda log: misetup.value(body.ids, log))


# ------------------------------------------------------------------ searches
class SearchBody(BaseModel):
    query: str = Field(min_length=2)
    sources: list[str] = ["facebook", "mercadolibre"]
    enabled: bool = True


@app.get("/api/searches")
def searches() -> list[dict]:
    return db.list_searches()


@app.post("/api/searches")
def create_search(body: SearchBody) -> dict:
    db.mark(f"q:{cambios.query_key(body.query)}")
    return db.save_search(body.model_dump())


@app.put("/api/searches/{sid}")
def update_search(sid: int, body: SearchBody) -> dict:
    old = db.get_search(sid)
    if not old:
        raise HTTPException(404)
    if cambios.query_key(old["query"]) != cambios.query_key(body.query):
        db.mark(f"q:{cambios.query_key(old['query'])}", gone=True)
    db.mark(f"q:{cambios.query_key(body.query)}")
    return db.save_search(body.model_dump(), sid)


@app.delete("/api/searches/{sid}")
def delete_search(sid: int) -> dict:
    if old := db.get_search(sid):
        db.mark(f"q:{cambios.query_key(old['query'])}", gone=True)
    db.delete_search(sid)
    return {"ok": True}


# ------------------------------------------------------------------ settings
@app.get("/api/models")
def api_models() -> dict:
    return {
        "stats": db.model_cache_stats(),
        "prefs": db.list_models(only_prefs=True, limit=100),
        "top": db.list_models(limit=25),
    }


@app.delete("/api/models/{key:path}/preference")
def api_clear_model_preference(key: str) -> dict:
    return jobs.clear_model_preference(key)


@app.get("/api/settings")
def get_settings() -> dict:
    return _settings_view(db.get_settings())


def _settings_view(s: dict) -> dict:
    """Los ajustes como los ve la pantalla: con lo que entregas en permuta y, en la nube, sin el token."""
    return {**s, "entregas": deal.offers(s), **({"cloud_sync_token": ""} if config.IS_CLOUD else {})}


@app.put("/api/settings")
def put_settings(values: dict[str, Any]) -> dict:
    # El formulario manda todo: se guarda y se marca solo lo que cambiaste, así al sincronizar no pisa lo que editaste en el otro equipo.
    old = db.get_settings()
    clean = {k: v for k, v in values.items() if k in config.DEFAULT_SETTINGS and not sync.same(v, old.get(k)) and not (config.IS_CLOUD and k in sync._LOCAL_ONLY_SETTINGS)}
    out = db.update_settings(clean)
    db.mark(*(f"s:{k}" for k in clean if k not in sync._LOCAL_ONLY_SETTINGS))
    jobs.recompute()  # el efectivo máximo y la prioridad a las permutas influyen en la nota
    return _settings_view(out)


@app.get("/api/ai/status")
def ai_status() -> dict:
    st = ranker.agy_status()
    return {**st, "provider": "Google Gemini API" if st.get("cloud_api") else "Google Antigravity"}


@app.get("/api/ai/check")
def ai_check() -> dict:
    return ranker.check()


@app.post("/api/ai/login")
def ai_login(request: Request) -> dict:
    if config.IS_CLOUD:
        raise HTTPException(400, "En la nube la IA usa GEMINI_API_KEY en las variables de entorno de Render.")
    if request.headers.get("origin") != f"http://{request.headers.get('host')}":
        raise HTTPException(403, "Origen no permitido")
    try:
        ranker.open_agy_login()
    except (ranker.ClaudeError, OSError) as exc:
        raise HTTPException(500, str(exc))
    return {"ok": True}


@app.get("/api/codex/status")
def codex_status() -> dict:
    return ranker.codex_status()


@app.post("/api/codex/login")
def codex_login(request: Request) -> dict:
    if request.headers.get("origin") != f"http://{request.headers.get('host')}":
        raise HTTPException(403, "Origen no permitido")
    try:
        ranker.open_codex_login()
    except (ranker.ClaudeError, OSError) as exc:
        raise HTTPException(500, str(exc))
    return {"ok": True}


@app.get("/api/claude/check")
def claude_check() -> dict:
    return {**ranker.check(), "has_token": bool(ranker._oauth_token())}


@app.post("/api/claude/login")
def claude_login(request: Request) -> dict:
    # Abre una ventana en este PC: solo se acepta desde la propia interfaz del Hub.
    if request.headers.get("origin") != f"http://{request.headers.get('host')}":
        raise HTTPException(403, "Origen no permitido")
    try:
        ranker.open_login()
    except (ranker.ClaudeError, OSError) as exc:
        raise HTTPException(500, str(exc))
    return {"ok": True}


class TokenBody(BaseModel):
    token: str = ""


@app.post("/api/claude/token")
def claude_token(body: TokenBody) -> dict:
    """Guarda (o borra, si viene vacío) el token de `claude setup-token` en hub-data/."""
    from .config import DATA_DIR

    f = DATA_DIR / "claude_token.txt"
    tok = body.token.strip()
    if tok:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        f.write_text(tok, encoding="utf-8")
    elif f.exists():
        f.unlink()
    return {"has_token": bool(tok)}


# ------------------------------------------------------------------ captura (extensión)
class CapturePage(BaseModel):
    url: str
    html: str


class CaptureBody(BaseModel):
    pages: list[CapturePage]
    query: str | None = None


@app.post("/api/capture")
def capture(body: CaptureBody) -> dict:
    found, new, errors = 0, 0, []
    for p in body.pages:
        try:
            items = parse_capture(p.url, p.html)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        for it in items:
            _, is_new = db.upsert_listing(it, body.query)
            found += 1
            new += int(is_new)
    if found:
        from . import ml_window
        jobs.recompute()
        ml_window.last_capture_at = db.now()
    return {"found": found, "new": new, "errors": errors[:5]}


class ImportItem(BaseModel):
    title: str = Field(min_length=3, max_length=220)
    price_usd: float = Field(gt=0, le=50_000_000)
    currency: Literal["USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CHF"] = "USD"
    url: str = Field(min_length=10, max_length=2000)
    photo_url: str | None = Field(None, max_length=2000)
    condition: str | None = Field(None, max_length=60)
    us_shipping_usd: float | None = Field(None, ge=0, le=500_000)
    description: str | None = Field(None, max_length=2000)
    origin: Literal["usa", "other"] | None = None
    seller_country: str | None = Field(None, max_length=4)


class ImportCaptureBody(BaseModel):
    source: Literal["reverb", "sweetwater", "guitarcenter", "thomann", "ebay", "digimart", "ishibashi", "andertons", "musicstore"]
    page_url: str = Field(min_length=10, max_length=2000)
    items: list[ImportItem] = Field(max_length=250)


@app.post("/api/import/capture")
def capture_import(body: ImportCaptureBody) -> dict:
    try:
        return imports.capture(body.source, body.page_url, [item.model_dump() for item in body.items])
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# ------------------------------------------------------------------ ventana de Mercado Libre (solo en la app)
open_ml = None  # la app de escritorio pone aquí ml_window.open_window


@app.get("/api/app")
def app_info() -> dict:
    from . import ml_window
    s = db.get_settings()
    c_url, c_tok = sync.cloud_configured(s)
    return {
        "desktop": open_ml is not None,
        "cloud": config.IS_CLOUD,
        "international_enabled": config.INTERNATIONAL_ENABLED,
        "auth_required": auth.auth_required(),
        "version": config.APP_VERSION,
        "cloud_configured": bool(c_url and c_tok),
        "ai_bridge_online": config.IS_CLOUD and ai_bridge.online(),
        "cloud_last_sync": s.get("cloud_last_sync") or "",
        "cloud_db": cloud_store.status(),
        "ml_last_capture": ml_window.last_capture_at,
    }


class MlBody(BaseModel):
    url: str | None = None


@app.get("/api/ml/next-stale")
def ml_next_stale() -> dict:
    stale = db.stale_ml_listings(max_age_hours=12, limit=50)
    if not stale:
        stale = db.stale_ml_listings(max_age_hours=1, limit=50)
    return {
        "url": stale[0]["url"] if stale else "https://listado.mercadolibre.cl/instrumentos/guitarras/electricas/usado/",
        "remaining": len(stale),
    }


@app.post("/api/ml/open")
def ml_open(body: MlBody, request: Request) -> dict:
    if config.IS_CLOUD:
        raise HTTPException(400, "La captura de Mercado Libre se usa desde Chrome en tu PC.")
    if request.headers.get("origin") != f"http://{request.headers.get('host')}":
        raise HTTPException(403, "Origen no permitido")
    import webbrowser
    from . import ml_window
    target = body.url
    if target == "__stale__":
        stale = db.stale_ml_listings(max_age_hours=12, limit=1) or db.stale_ml_listings(max_age_hours=1, limit=1)
        target = stale[0]["url"] if stale else "https://listado.mercadolibre.cl/instrumentos/guitarras/electricas/usado/"
    elif not target:
        target = "https://listado.mercadolibre.cl/instrumentos/guitarras/electricas/usado/"
    elif not ml_window.allowed(target):
        raise HTTPException(400, "Solo se abre Mercado Libre Chile.")
    if open_ml is not None:  # la ventana de la app guarda sola cada página; Chrome necesita la extensión
        open_ml(target)
    else:
        webbrowser.open(target)
    return {"ok": True, "url": target}


# ------------------------------------------------------------------ fotos
@app.get("/img")
def img(u: str):
    try:
        got = photos.fetch_soon(u)
    except Exception:
        got = None
    if got:
        path, ctype = got
        return FileResponse(path, media_type=ctype, headers=_photo_cache_headers())
    if photos.allowed(u):
        return RedirectResponse(u)
    raise HTTPException(404)


# ------------------------------------------------------------------ PWA y UI
def _frontend_version() -> str:
    """La versión de la app puede repetirse en compilaciones de escritorio distintas."""
    digest = hashlib.sha256()
    for asset in sorted(STATIC_DIR.iterdir()):
        if asset.suffix in {".css", ".js", ".html", ".webmanifest", ".png"}:
            digest.update(asset.name.encode())
            digest.update(asset.read_bytes())
    version = re.sub(r"[^a-zA-Z0-9_.-]", "-", config.APP_VERSION)
    return f"{version}-{digest.hexdigest()[:16]}"


_UI_VERSION = _frontend_version()
_UI_ROOT = f"/static/{_UI_VERSION}/"


@app.get("/manifest.webmanifest")
@app.get(f"{_UI_ROOT}manifest.webmanifest")
def pwa_manifest():
    raw = (STATIC_DIR / "manifest.webmanifest").read_text(encoding="utf-8")
    return Response(raw.replace("/static/", _UI_ROOT), media_type="application/manifest+json")


@app.get("/sw.js")
def pwa_sw():
    raw = (STATIC_DIR / "sw.js").read_text(encoding="utf-8")
    body = raw.replace("__APP_VERSION__", _UI_VERSION)
    return Response(body, media_type="application/javascript", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/")
@app.get(f"{_UI_ROOT}index.html")
def index():
    raw = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    body = raw.replace("/static/", _UI_ROOT).replace('"/manifest.webmanifest"', f'"{_UI_ROOT}manifest.webmanifest"')
    return Response(body, media_type="text/html", headers={"Cache-Control": "no-cache"})


# Los imports relativos de app.js heredan la misma revisión que el documento y las hojas de estilo.
app.mount(_UI_ROOT.rstrip("/"), StaticFiles(directory=STATIC_DIR), name="frontend")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
