"""Run once while the container image is built: fetch the models homr and the OCR download on first use.

A Lambda container's files are read-only at run time, so anything downloaded then would fail (or be re-downloaded on
every cold start). Running each tool once on a blank staff page here bakes its models into the image.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from meetthemusic.config import get_settings  # noqa: E402


def staff_page() -> Image.Image:
    img = Image.new("RGB", (1400, 1000), "white")
    d = ImageDraw.Draw(img)
    for top in range(150, 850, 200):
        for i in range(5):
            d.line([(100, top + i * 16), (1300, top + i * 16)], fill="black", width=2)
        d.line([(100, top), (100, top + 64)], fill="black", width=3)
        d.line([(1300, top), (1300, top + 64)], fill="black", width=3)
    d.text((560, 60), "Warm-up page", fill="black")
    return img


def main() -> None:
    from meetthemusic import prepare  # noqa: PLC0415

    page = staff_page()
    prepare.prepare(page)  # loads (and downloads) the OCR models
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "warm.png"
        page.save(path)
        launcher = Path(__file__).resolve().parent.parent / "meetthemusic" / "homr_run.py"
        result = subprocess.run([sys.executable, str(launcher), str(path)], capture_output=True, text=True, timeout=900)
        print(result.stdout[-500:], result.stderr[-1500:])
    # The reader may find nothing on a blank page; what matters is that its model files are now on disk.
    print("homr:", get_settings().homr_bin)
    # homr's reader on the starts of the staves (meetthemusic/starts.py): the image must not ship if it can't run there.
    from meetthemusic import starts  # noqa: PLC0415

    seen = starts.look(page, None, get_settings())
    if not seen:
        raise SystemExit("the starts of the staves couldn't be read")
    print("starts read:", len(seen))


if __name__ == "__main__":
    main()
