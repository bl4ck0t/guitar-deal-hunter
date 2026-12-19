"""python -m hub  ->  inicia Guitar Hub en http://127.0.0.1:8765"""
import webbrowser
import threading
import sys

import uvicorn

from .config import HOST, PORT

if __name__ == "__main__":
    url = f"http://{HOST}:{PORT}"
    print(f"\n  Guitar Hub -> {url}\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("hub.server:app", host=HOST, port=PORT, log_level="warning")
