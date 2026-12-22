"""Ventana de Mercado Libre dentro de la app.

Mercado Libre no atiende búsquedas automáticas: pide iniciar sesión. Aquí navega el usuario, con su
cuenta, y el Hub guarda los avisos de cada página que él abre. No hace clics, no pasa páginas solo y
no lee nada en las pantallas de acceso.
"""
from __future__ import annotations

import json
import threading
from urllib.parse import urlparse

from . import db, jobs
from .config import DATA_DIR
from .scrapers import mercadolibre as ml

TITLE = "Mercado Libre · Guitar Hub"
DEBUG_FILE = DATA_DIR / "ml-ultima-pagina.html"

_lock = threading.Lock()
_window = None
last_capture_at: str | None = None

# Barra al pie y enlaces en la misma ventana (ML abre los avisos en pestañas nuevas).
BAR_JS = """(() => {
  if (!window.__hub) {
    window.__hub = 1;
    document.addEventListener('click', (e) => { const a = e.target.closest && e.target.closest('a[target]'); if (a) a.target = '_self'; }, true);
  }
  document.getElementById('guitar-hub-bar')?.remove();
  const bar = document.createElement('div');
  bar.id = 'guitar-hub-bar';
  bar.style.cssText = 'position:fixed;z-index:2147483647;left:50%;bottom:18px;transform:translateX(-50%);display:flex;gap:16px;align-items:center;max-width:92vw;padding:12px 18px;border-radius:14px;background:#17140f;color:#f3eee4;font:600 15px "Segoe UI",sans-serif;box-shadow:0 10px 40px rgba(0,0,0,.45)';
  const text = document.createElement('span');
  text.textContent = '🎸 ' + __TEXT__;
  bar.append(text);
  // En la última página ML deja «Siguiente» en el HTML, pero oculto o apagado. El enlace suele venir con href vacío: navega al pulsarlo.
  const offset = (u) => Number((u.match(/_Desde_(\\d+)/) || [])[1] || 1);
  const pager = document.querySelector('.andes-pagination');
  const li = pager && pager.querySelector('.andes-pagination__button--next');
  const link = li && li.querySelector('a, button');
  const next = link && !/disabled/.test(li.className) && link.getAttribute('aria-disabled') !== 'true' && !link.disabled
    && link.getClientRects().length && (!link.getAttribute('href') || offset(link.href) > offset(location.href)) ? link : null;
  if (__LIST__) {
    const pages = pager ? [...pager.querySelectorAll('li')].map((x) => Number(x.textContent)).filter(Boolean) : [];
    const now = pager && Number(pager.querySelector('.andes-pagination__button--current')?.textContent);
    if (next) text.textContent += now ? ` Página ${now} de ${Math.max(...pages)}.` : '';
    else text.textContent += pager ? ' Última página: ya puedes cerrar esta ventana.' : ' No hay más páginas en esta búsqueda.';
  }
  if (__LIST__ && next) {
    const b = document.createElement('button');
    b.id = 'guitar-hub-next'; b.type = 'button'; b.textContent = 'Siguiente página →';
    b.style.cssText = 'padding:9px 16px;border:0;border-radius:10px;background:#f2a93b;color:#17140f;font:inherit;cursor:pointer;white-space:nowrap';
    b.onclick = () => { b.textContent = 'Abriendo…'; next.click(); };
    bar.append(b);
  }
  if (__STALE_URL__) {
    const b = document.createElement('a');
    b.href = __STALE_URL__; b.textContent = __STALE_LABEL__;
    b.style.cssText = 'padding:9px 14px;border-radius:10px;background:#8ab4f8;color:#070a12;text-decoration:none;white-space:nowrap';
    bar.append(b);
  }
  document.body.append(bar);
  return !!next;
})()"""


def allowed(url: str) -> bool:
    p = urlparse(url)
    return p.scheme == "https" and (p.hostname or "").endswith(".mercadolibre.cl")


def page_kind(url: str) -> str | None:
    """'lista', 'aviso', 'acceso' (hay que iniciar sesión) o None (no se toca)."""
    if not allowed(url):
        return None
    if "account-verification" in url:
        return "acceso"
    if urlparse(url).hostname.startswith("listado."):
        return "lista"
    return "aviso" if ml.is_item_page(url) else None


def save_page(url: str, html: str) -> tuple[int, int, str | None]:
    """Guarda todos los avisos de una página. Devuelve (leídos, nuevos, nota_cambio_precio)."""
    global last_capture_at
    price_note: str | None = None
    if page_kind(url) == "aviso":
        # Los enlaces /up/MLCU… no traen el número de aviso: se reconoce por la dirección ya guardada.
        known = db.find_by_path(ml.SOURCE, urlparse(url).path)
        item = ml.parse_item_html(html, url, known and known["external_id"])
        items = [item] if item else []
    else:
        items = ml.parse_page(url, html)
    new = 0
    changed_prices = 0
    for i in items:
        lid = f"{i['source']}:{i['external_id']}"
        before = db.get_listing(lid)
        row, created = db.upsert_listing(i)
        new += int(created)
        if before and not created and row and i.get("price") and before.get("price") and row["price"] != before["price"]:
            changed_prices += 1
            if len(items) == 1:
                a = f"${before['price']:,}".replace(",", ".")
                b = f"${row['price']:,}".replace(",", ".")
                price_note = f"Precio actualizado: {a} → {b}"
    if changed_prices and not price_note:
        price_note = f"{changed_prices} precio{'s' if changed_prices > 1 else ''} actualizado{'s' if changed_prices > 1 else ''}"
    if items:
        jobs.recompute()  # recalcula nota y veredicto si cambió algún precio (sin cuota IA)
        last_capture_at = db.now()
    return len(items), new, price_note


def _capture() -> None:
    win = _window
    if win is None:
        return
    url = win.get_current_url() or ""
    kind = page_kind(url)
    if kind is None:
        return
    found = 0
    if kind == "acceso":
        text = "Entra con tu cuenta de Mercado Libre. Tu clave queda entre tú y ML; el Hub no la ve."
    else:
        html = win.evaluate_js("document.documentElement.outerHTML") or ""
        found, new, price_note = save_page(url, html)
        if kind == "aviso":
            if found:
                text = f"{price_note}. Listo." if price_note else "Aviso actualizado con precio, descripción y fotos."
            else:
                text = "No pude leer este aviso."
        elif found:
            text = f"{found} avisos guardados, {new} nuevos" + (f" ({price_note})." if price_note else ".")
        else:
            text = "No encontré avisos en esta página."
        if not found:
            DEBUG_FILE.write_text(html, encoding="utf-8")  # solo local, para poder ajustar la lectura
        if new or kind == "aviso" and found:
            _rank()
    stale_url = ""
    stale_label = ""
    if kind != "acceso":
        stale = [r for r in db.stale_ml_listings(max_age_hours=24, limit=25) if r.get("url") and r["url"] != url]
        if stale:
            stale_url = stale[0]["url"]
            stale_label = f"Siguiente por actualizar ({len(stale)}) →"
    js = (BAR_JS
          .replace("__TEXT__", json.dumps(text))
          .replace("__LIST__", "true" if kind == "lista" and found else "false")
          .replace("__STALE_URL__", json.dumps(stale_url))
          .replace("__STALE_LABEL__", json.dumps(stale_label)))
    win.evaluate_js(js)


def _rank() -> None:
    """Guitar Hub puntúa en paralelo mientras el usuario sigue navegando."""
    if not db.get_settings().get("auto_rank", True) or not db.stats()["pending"]:
        return

    def work(log) -> dict:
        total = 0
        while n := jobs.rank_pending(log)["ranked"]:  # incluye las páginas guardadas mientras trabajaba
            total += n
            if not db.stats()["pending"]:
                break
        return {"ranked": total}

    try:
        jobs.start("rank", "Analizando avisos de Mercado Libre", work)
    except RuntimeError:
        pass  # hay otra tarea en curso: se retoma en la próxima página o al cerrar la ventana


def _on_loaded() -> None:
    try:
        _capture()
    except Exception as exc:  # la ventana pudo cerrarse a mitad de camino
        print(f"Mercado Libre: {exc!r}")


def _on_closed() -> None:
    global _window
    _window = None
    _rank()


def open_window(url: str | None = None) -> None:
    import webview

    global _window
    if url == "__stale__":
        stale = db.stale_ml_listings(max_age_hours=24, limit=1)
        url = stale[0]["url"] if stale else ml.CATEGORY_URL
    url = url or ml.CATEGORY_URL
    if not allowed(url):
        raise ValueError("Solo se abren páginas de Mercado Libre Chile.")
    with _lock:
        if _window is not None:
            _window.restore()
            _window.show()
            _window.load_url(url)
            return
        win = webview.create_window(TITLE, url, width=1240, height=860, min_size=(800, 600))
        win.events.before_show += center
        win.events.loaded += _on_loaded
        win.events.closed += _on_closed
        _window = win


def center(window) -> None:
    """pywebview pide centrar cuando Windows ya ubicó la ventana y queda a la izquierda. Se centra justo antes de mostrarla."""
    try:
        from System.Drawing import Point, Size
        from System.Windows.Forms import Cursor, Screen

        form, area = window.native, Screen.FromPoint(Cursor.Position).WorkingArea
        width, height = min(form.Width, area.Width), min(form.Height, area.Height)
        form.Size = Size(width, height)
        form.Location = Point(area.X + (area.Width - width) // 2, area.Y + (area.Height - height) // 2)
    except Exception as exc:  # sin centrar la ventana sirve igual
        print(f"No se pudo centrar la ventana: {exc!r}")


def close() -> None:
    if _window is not None:
        _window.destroy()
