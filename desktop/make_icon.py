"""Genera icon.ico desde icon.svg con el Chromium de Playwright (solo si cambias el dibujo)."""
import struct
from pathlib import Path

from playwright.sync_api import sync_playwright

here = Path(__file__).resolve().parent
svg = (here / "icon.svg").read_text(encoding="utf-8")
sizes, pngs = [16, 24, 32, 48, 64, 128, 256], []
with sync_playwright() as pw:
    b = pw.chromium.launch()
    for n in sizes:
        p = b.new_page(viewport={"width": n, "height": n})
        p.set_content(f"<style>*{{margin:0}}svg{{display:block;width:{n}px;height:{n}px}}</style>{svg}")
        pngs.append(p.screenshot(omit_background=True))
    b.close()
out, offset = struct.pack("<HHH", 0, 1, len(sizes)), 6 + 16 * len(sizes)
for n, data in zip(sizes, pngs):
    out += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), offset)
    offset += len(data)
(here / "icon.ico").write_bytes(out + b"".join(pngs))
