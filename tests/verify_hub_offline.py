"""Suite del servidor con datos temporales y tipos de cambio simulados. Ejecutar como script."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    blocked = []

    def guard(event, args):
        if event in {
            "socket.getaddrinfo", "socket.gethostbyname", "socket.connect", "socket.sendto",
            "subprocess.Popen", "os.startfile", "os.system",
        }:
            if event == "socket.connect" and args[1][0] in ("127.0.0.1", "::1"):
                return
            blocked.append(event)
            raise OSError("Se intentó usar un recurso externo durante la prueba local")

    sys.addaudithook(guard)
    with tempfile.TemporaryDirectory(prefix="guitar-hub-suite-") as tmp:
        os.environ["GUITAR_HUB_DATA"] = tmp
        suite = unittest.defaultTestLoader.discover(str(root / "tests"), pattern="test_hub_*.py")
        from hub import db

        try:
            with patch("hub.fichas.dollar", return_value=1000.0), patch("hub.fichas.euro", return_value=None):
                result = unittest.TextTestRunner().run(suite)
        finally:
            if db._conn is not None:
                db._conn.close()
                db._conn = None
    if blocked:
        print("Operaciones externas bloqueadas durante las pruebas", sorted(set(blocked)))
    return int(bool(blocked) or not result.wasSuccessful() or not result.testsRun)


if __name__ == "__main__":
    raise SystemExit(main())
