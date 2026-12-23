"""Guitar Hub como app de Windows: ventana propia (WebView2) y servidor local en el mismo proceso.

En desarrollo:  python -m hub.desktop      Compilar:  desktop\\build.ps1
"""
from __future__ import annotations

import ctypes
import faulthandler
import os
import socket
import sys
import threading
import time
from pathlib import Path

LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home())
if getattr(sys, "frozen", False):
    # Playwright empaquetado buscaría Chromium dentro del .exe; usamos el que ya está instalado en el PC.
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(LOCAL / "ms-playwright"))

import webview  # noqa: E402

from .config import APP_VERSION, DATA_DIR, HOST, PORT, note  # noqa: E402

TITLE = "Guitar Hub"
URL = f"http://{HOST}:{PORT}"
FRAME_DLL = Path(__file__).with_name("native") / "WindowFrame.dll"  # lo compila desktop/build.ps1
BACKGROUND, BORDER = 0x0A0605, 0x3A2E2A  # colores de Windows: van al revés, azul-verde-rojo
PAGE = """<!DOCTYPE html><html lang="es"><meta charset="utf-8"><title>Guitar Hub</title>
<body style="margin:0;height:100vh;display:grid;place-items:center;background:#05060a;color:#f3f6fc;font:15px 'Segoe UI',sans-serif;background-image:radial-gradient(600px 300px at 50% 0%,rgba(138,180,248,.14),transparent 70%)">
<div style="text-align:center;max-width:520px;padding:24px"><div style="font-size:48px;margin-bottom:10px">✦</div><p style="color:#b4bdd0">__MSG__</p></div>__BAR__</body></html>"""
# La interfaz trae sus propios botones; estos son para la pantalla de inicio y para cuando el servidor no parte.
BAR = """<style>body{app-region:drag;-webkit-user-select:none}#b{position:fixed;top:0;right:0;display:flex;app-region:no-drag}#b button{width:46px;height:40px;border:0;background:none;color:#b4bdd0;font:15px 'Segoe UI'}#b button:hover{background:rgba(255,255,255,.1)}</style>
<div id="b"><button aria-label="Minimizar" onclick="go('minimize')">&#8211;</button><button aria-label="Cerrar" onclick="go('close')">&#10005;</button></div>
<script>function go(a){const f=()=>window.pywebview.api.window_action(a);window.pywebview&&window.pywebview.api&&window.pywebview.api.window_action?f():addEventListener("pywebviewready",f,{once:true})}</script>"""

_server = None
_thread: threading.Thread | None = None
_closing = threading.Lock()


def _open_log(path: Path) -> None:
    """Sin consola: los mensajes van a un archivo. Se conserva lo anterior, para saber por qué se cerró la última vez."""
    if path.exists() and path.stat().st_size > 300_000:
        path.replace(path.with_name("app-anterior.log"))
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)
    faulthandler.enable(sys.stderr)  # si se cae una librería también queda el rastro


_frame = None  # hay que conservarlo: es quien atiende los mensajes de la ventana


class Controls:
    """Lo único que la página puede pedirle a la ventana."""

    _hwnd = None

    def window_action(self, action: str) -> None:
        code = {"minimize": 0xF020, "maximize": 0xF030, "restore": 0xF120, "close": 0xF060}.get(action)
        if action == "close":
            note("botón ✕ de la ventana")
        if code and self._hwnd:  # la misma orden que da el menú de la ventana: conserva animaciones y avisos de cierre
            ctypes.WinDLL("user32").PostMessageW(ctypes.c_void_p(self._hwnd), 0x112, ctypes.c_void_p(code), None)


controls = Controls()


def _page(message: str) -> str:
    return PAGE.replace("__MSG__", message).replace("__BAR__", BAR if FRAME_DLL.exists() else "")


def remove_title_bar(window) -> None:
    """Cambia la barra de Windows por la de la app. Si algo falla queda el marco normal, que siempre sirve."""
    global _frame
    try:
        import clr

        clr.AddReference(str(FRAME_DLL))
        from GuitarHub import WindowFrame

        _frame = WindowFrame(window.native, BACKGROUND, BORDER)
        controls._hwnd = window.native.Handle.ToInt64()
    except Exception as exc:
        print(f"Se usa el marco normal de Windows: {exc!r}")


def _already_open() -> bool:
    """Una sola ventana: si la app ya está abierta, la trae al frente. Si recién la cerraste, espera a que termine y abre igual."""
    k32, u32 = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32")
    k32.CreateMutexW.restype = u32.FindWindowW.restype = ctypes.c_void_p
    for _ in range(24):
        ctypes.set_last_error(0)
        mutex = k32.CreateMutexW(None, False, f"GuitarHub-{PORT}")
        if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            _already_open.mutex = mutex  # vive hasta que se cierra la ventana
            return False
        k32.CloseHandle(ctypes.c_void_p(mutex))
        if hwnd := u32.FindWindowW(None, TITLE):
            if u32.IsIconic(ctypes.c_void_p(hwnd)):
                u32.ShowWindow(ctypes.c_void_p(hwnd), 9)  # SW_RESTORE
            u32.SetForegroundWindow(ctypes.c_void_p(hwnd))
            return True
        time.sleep(0.5)
    return True


def _port_busy() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, PORT)) == 0


def _is_hub() -> bool:
    import httpx

    try:
        return "ranked" in httpx.get(URL + "/api/stats", timeout=5).json()
    except (httpx.HTTPError, ValueError, TypeError):
        return False


def _configure_webview(window) -> None:
    """Optimiza WinForms/WebView2: concede notificaciones y desconecta hooks de pywebview que traban el arrastre y las fotos."""
    from Microsoft.Web.WebView2.Core import (
        CoreWebView2PermissionKind as Kind,
        CoreWebView2PermissionState as State,
        CoreWebView2ProcessFailedKind as Failed,
        CoreWebView2WebResourceContext as ResCtx,
    )
    from System import Action

    def on_request(_, args):
        if args.PermissionKind == Kind.Notifications and str(args.Uri).startswith(URL + "/"):
            args.State = State.Allow

    def on_failed(sender, args):
        note(f"falló el navegador interno: {args.ProcessFailedKind} ({args.Reason})")
        if args.ProcessFailedKind == Failed.RenderProcessExited:  # la pantalla quedaría en blanco: el servidor sigue vivo, basta con cargarla de nuevo
            sender.Reload()

    def attach():
        form = window.native
        browser = getattr(form, "browser", None)
        core = getattr(getattr(form, "webview", None), "CoreWebView2", None)
        if core is not None:
            if _frame:
                core.Settings.IsNonClientRegionSupportEnabled = True  # el encabezado mueve la ventana (CSS app-region)
                core.AddScriptToExecuteOnDocumentCreatedAsync("window.ghFrame = true")
            core.PermissionRequested += on_request
            core.ProcessFailed += on_failed
            # pywebview 6 intercepta CADA request/response en el hilo UI de WinForms vía Pythonnet + GIL.
            # Guitar Hub no usa esos eventos; desconectarlos deja la UI y las fotos a velocidad nativa Chromium.
            if browser is not None:
                try:
                    core.WebResourceRequested -= browser.on_web_resource_request
                except Exception:
                    pass
                try:
                    core.WebResourceResponseReceived -= browser.on_web_resource_response
                except Exception:
                    pass
            try:
                core.RemoveWebResourceRequestedFilter("*", ResCtx.All)
            except Exception:
                pass
        # Evita round-trips Python/GIL en cada píxel al mover o redimensionar la ventana de Windows.
        try:
            form.Move -= form.on_move
        except Exception:
            pass
        try:
            form.Resize -= form.on_resize
        except Exception:
            pass

    window.native.Invoke(Action(attach))


def _boot(window) -> None:
    """Corre con la ventana ya visible: levanta el servidor y carga la interfaz."""
    global _server, _thread
    try:
        if _port_busy():
            if not _is_hub():
                window.load_html(_page(f"Otro programa está usando el puerto {PORT}. Ciérralo y vuelve a abrir Guitar Hub."))
                return
        else:
            import uvicorn

            from . import ml_window, server

            server.open_ml = ml_window.open_window

            _server = uvicorn.Server(uvicorn.Config(server.app, host=HOST, port=PORT, log_level="warning", log_config=None))
            _thread = threading.Thread(target=_server.run, daemon=True, name="server")
            _thread.start()
            while not _server.started:
                if not _thread.is_alive():
                    raise RuntimeError("el servidor interno no partió")
                time.sleep(0.05)
        try:
            window.events.loaded.wait(10)
            _configure_webview(window)
        except Exception as exc:  # si falla la optimización la app sirve igual
            print(f"Configuración WebView2 parcial: {exc!r}")
        window.load_url(URL)
    except Exception as exc:
        import traceback

        traceback.print_exc()
        window.load_html(_page(f"Guitar Hub no pudo iniciar ({type(exc).__name__}). El detalle quedó en app.log, en la carpeta hub-data."))


def _quit() -> None:
    """Al cerrar la ventana principal termina todo, aunque siga abierta la de Mercado Libre."""
    _closing.acquire()  # la ventana avisa dos veces: trabaja la primera y la otra espera a que termine el proceso
    try:
        from . import ml_window

        note("se cierra la ventana")
        threading.Thread(target=ml_window.close, daemon=True).start()  # sin esperar: podría trabarse con una página cargando
        _shutdown()
    except Exception:
        import traceback

        traceback.print_exc()
    finally:
        os._exit(0)  # no esperar hilos en segundo plano


def _shutdown() -> None:
    if not _server:
        return
    from . import jobs, sync

    jobs.cancel()  # lo avanzado ya está guardado
    _server.should_exit = True
    end = time.time() + 6
    while time.time() < end and (jobs.busy() or _thread.is_alive()):
        time.sleep(0.1)
    # Ya se puede abrir de nuevo. Mientras, sin ventana, lo último que cambió sale al celular.
    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(_already_open.mutex))
    last = threading.Thread(target=sync.send_new, args=(True,), daemon=True)
    last.start()
    last.join(30)


def main() -> None:
    if _already_open():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if getattr(sys, "frozen", False):
        _open_log(DATA_DIR / "app.log")
    note(f"se abre {APP_VERSION}")
    webview.settings["ALLOW_DOWNLOADS"] = True  # botón Exportar
    window = webview.create_window(TITLE, html=_page("Iniciando Guitar Hub…"), width=1360, height=900, min_size=(900, 600),
                                   background_color="#05060a", text_select=True, js_api=controls)
    from .ml_window import center

    window.events.before_show += remove_title_bar
    window.events.before_show += center
    window.events.closed += _quit
    profile = DATA_DIR / "webview" if os.environ.get("GUITAR_HUB_DATA") else LOCAL / "Guitar Hub" / "webview"
    webview.start(_boot, window, gui="edgechromium", private_mode=False, storage_path=str(profile))
    _quit()


if __name__ == "__main__":
    main()
