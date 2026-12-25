"""Rutas y valores por defecto. Los ajustes editables viven en la base (tabla settings)."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def note(text: str) -> None:
    """Una línea con la hora en el registro: hub-data/app.log en el PC, el del servidor en la nube."""
    print(f"{time.strftime('%d-%m %H:%M:%S')}  {text}", flush=True)


def _data_dir() -> Path:
    if os.environ.get("GUITAR_HUB_DATA"):
        return Path(os.environ["GUITAR_HUB_DATA"])
    if not getattr(sys, "frozen", False):
        return ROOT.parent / "hub-data"
    # App compilada: usa la carpeta hub-data del proyecto si está más arriba; si no, la carpeta del usuario.
    for d in list(Path(sys.executable).resolve().parents)[:3]:
        if (d / "hub-data").is_dir():
            return d / "hub-data"
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Guitar Hub" / "hub-data"


DATA_DIR = _data_dir()
DB_PATH = DATA_DIR / "hub.db"
PHOTO_CACHE = DATA_DIR / "photos"
STATIC_DIR = ROOT / "static"

HOST = os.environ.get("GUITAR_HUB_HOST") or "127.0.0.1"
PORT = int(os.environ.get("PORT") or os.environ.get("GUITAR_HUB_PORT") or 8765)

# Modo de ejecución y banderas de entorno (local = escritorio Windows; cloud = Render/Docker).
APP_MODE = (os.environ.get("GUITAR_HUB_MODE") or "local").strip().lower()
IS_CLOUD = APP_MODE == "cloud"
INTERNATIONAL_ENABLED = os.environ.get("GUITAR_HUB_INTERNATIONAL", "").strip().lower() in ("1", "true", "yes")
APP_VERSION = (
    os.environ.get("RENDER_GIT_COMMIT")
    or os.environ.get("GITHUB_SHA")
    or os.environ.get("GUITAR_HUB_VERSION")
    or "2026.12.24"
)[:12]

# Aliases desde configuraciones antiguas (Anthropic/Codex) hacia slugs de Google Antigravity CLI.
LEGACY_MODEL_MAP = {
    "haiku": "gemini-4-hydrogen-low",
    "sonnet": "gemini-helium-medium",
    "opus": "gemini-4-neon-high",
}

DEFAULT_SETTINGS: dict[str, object] = {
    # Perfil que la IA usa para decidir qué es una buena oferta *para ti*.
    "buyer_profile": (
        "Busco guitarras eléctricas usadas en Chile con buena relación precio/calidad. "
        "Prefiero instrumentos de marcas reconocidas (Fender, Gibson, Ibanez, ESP/LTD, Jackson, "
        "Schecter, PRS, Yamaha, Squier Classic Vibe, Epiphone) en buen estado. "
        "Valoro hardware y pastillas de calidad. Evito réplicas, guitarras con daños estructurales "
        "y avisos sospechosos.\n\n"
        "PRIORIDAD DE MODELOS CONCRETOS: Ibanez RG5170B; cualquier Ibanez J.Custom excepto las versiones con puente ZERO/Edge Zero; ESP M-II antiguas, sean bolt-on o neck-through, idealmente con EMG. "
        "Estas prioridades cuentan como objetivos de compra por sí mismas. Verifica la variante y el puente exactos antes de recomendar un J.Custom; si no se puede confirmar, márcalo como pendiente de verificar."
    ),
    "budget_max_clp": 1500000,
    "auto_explain": 0,  # análisis desarrollados que se escriben solos cada 3 horas; 0 = solo al abrir
    "trade_first": False,  # prefiere conseguirlas en permuta: las que la aceptan suben y las que no, bajan
    "trade_max_clp": 0,  # hasta cuánto llega entregando una guitarra en parte de pago; 0 = no permuta
    "avoid_sellers": "",  # vendedores con los que prefieres no tratar, uno por línea; «Nombre | ⚡» también reconoce, si falta el nombre, los avisos cuyo título empieza así
    "my_guitars": None,
    "my_sales": [],  # lo que vendiste: cuánto recibiste y, si hubo, el instrumento en parte de pago
    "my_roles": None,  # roles que buscas, en orden: cada uno con las guitarras que ya lo cubren y recomendaciones por nivel
    "fb_city": "santiago",
    # "smart" parte con ChatGPT (Codex CLI con tu sesión) y sigue con Gemini, si lo activas en el PC.
    # "google_hybrid" = Google Gemini eficiente para volumen/web/fotos + Claude vía Google para decisiones clave cuando hay cuota.
    # "google"        = 100 % modelos Google Gemini.
    "llm_provider": "google_hybrid",
    "chatgpt_enabled": False,
    "claude_enabled": False,  # último recurso: tu suscripción de Claude mediante la CLI `claude` de este PC
    "cloud_ai_bridge": False,
    "mobile_refresh_enabled": False,
    "prefer_claude_via_google": True,
    "quick_model": "gemini-4-hydrogen-low",  # filtro rápido (texto en lotes) y portadas (miniaturas)
    "observer_model": "gemini-4-hydrogen-medium",  # observador ciego de fotos
    "research_model": "gemini-helium-medium",  # investigador de especificaciones en internet
    "price_model": "gemini-helium-medium",  # tasador internacional en internet
    "claude_model": "gemini-helium-high",  # evaluador, análisis a fondo, contador de cuerdas y recomendaciones
    "final_model": "gemini-4-neon-high",  # orquestador final y juez de permutas (fallback Google si Claude vía Google no tiene cuota)
    "batch_size": 20,
    "parallel": 4,
    "details_per_run": 30,
    "deep_per_day": 12,  # análisis a fondo (internet + fotos) que el piloto hace por día, de la más importante a la menos; 0 = solo al abrirlos
    "auto_refresh_hours": 3,
    "autopilot": True,
    "auto_rank": True,
    "headless": True,
    # Estimador de importación desde EE. UU. a Chile (courier / casilla Miami). Editable por el usuario.
    "import_freight_usd": 220.0,  # flete aéreo estimado Miami → Chile (peso volumétrico ~40 lb)
    "import_us_shipping_usd": 45.0,  # envío interno EE. UU. hacia casilla (Reverb suele cobrar; SW/GC suelen ser $0)
    "import_insurance_pct": 2.0,  # seguro aduanero / courier sobre el valor de la guitarra
    "import_courier_fee_usd": 25.0,  # manejo / desaduanaje courier
    "import_customs_broker_clp": 0,  # honorarios agente de aduanas opcional (aplica para FOB > US$1.000)
    "import_tlc_usa": True,  # TLC Chile–EE. UU.: 0 % ad valorem para guitarras fabricadas en EE. UU. con declaración de origen
    "import_other_clp": 0,  # otros gastos locales en Chile (despacho a domicilio, bodegaje, etc.)
    # Sincronización bidireccional PC ↔ Nube (Render + Supabase)
    "cloud_url": "",
    "cloud_sync_token": "",
    "cloud_auto_sync": True,
    "cloud_last_sync": "",
}

DEFAULT_SEARCHES = [
    {"query": "guitarra eléctrica", "sources": ["facebook", "mercadolibre"]},
    {"query": "fender stratocaster", "sources": ["facebook", "mercadolibre"]},
    {"query": "ibanez", "sources": ["facebook", "mercadolibre"]},
    {"query": "Ibanez RG5170B", "sources": ["facebook", "mercadolibre"]},
    {"query": "Ibanez J.Custom RG", "sources": ["facebook", "mercadolibre"]},
    {"query": "ESP M-II", "sources": ["facebook", "mercadolibre"]},
]

# Hosts desde los que el proxy de imágenes puede descargar (evita usarlo como proxy abierto).
IMAGE_HOSTS = (
    "fbcdn.net",
    "mlstatic.com",
    "facebook.com",
    "images.reverb.com",
    "rvb-img.reverb.com",
    "reverb-res.cloudinary.com",
    "media.sweetwater.com",
    "media.guitarcenter.com",
    "static.guitarcenter.com",
    "static-thomann.de",
    "thumbs.static-thomann.de",
    "images.static-thomann.de",
    "i.ebayimg.com",
    "digimart.net",
    "c.digimart.net",
    "img.digimart.net",
    "ishibashi-music.jp",
    "store.ishibashi.co.jp",
    "cdn.andertons.co.uk",
    "andertons.co.uk",
    "musicstore.de",
    "static.musicstore.de",
)
