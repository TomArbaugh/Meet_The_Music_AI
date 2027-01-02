"""Steps 1 and 2 measured: the same line starts read by homr and by Claude from four kinds of picture.  compare_pictures.py <song> <looks by Claude>
  original   cut from the full-size photo, between the lines
  plain      the page as the app has it (1800 wide), enlarged the usual way
  svg        that same page traced to an SVG, and the SVG enlarged
  old_cut    the app's own straight cuts (recheck.start_pictures): Claude only"""
import asyncio
import io
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
os.chdir(ROOT)
sys.path[:0] = [str(ROOT), str(HERE)]
os.environ |= {"MT_LOG_DIR": str(ROOT / ".data/left_side_round2/app/compare"), "MT_EMBEDDINGS": "off"}
import crops  # noqa: E402
import numpy as np  # noqa: E402
import pillow_heif  # noqa: E402
import reader  # noqa: E402
import svg  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402
from round2 import OUT, PHOTOS, SIZES, TRUTH  # noqa: E402

from meetthemusic import main as app_main  # noqa: E402
from meetthemusic import recheck  # noqa: E402
from meetthemusic.validation import to_jpeg_bytes  # noqa: E402

pillow_heif.register_heif_opener()
song, looks = sys.argv[1], int(sys.argv[2])
photo, truth = TRUTH[song]
full = ImageOps.exif_transpose(Image.open(PHOTOS / photo)).convert("RGB")
page = full.copy()
page.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
gray = np.asarray(page.convert("L"))
staves, llm = crops.find(gray), app_main.get_llm()
t = time.time()
outlines = svg.trace(gray)
drawn = svg.draw(outlines, page.size, full.width / page.width)
svg_s = time.time() - t
sources = {"original": np.asarray(full.convert("L")), "plain": np.asarray(page.convert("L").resize(full.size, Image.Resampling.LANCZOS)), "svg": drawn}
(OUT / "compare").mkdir(exist_ok=True)


def right(c, k, t, want):
    return [c == want[0], (k == want[1]) if want[0] else None, t == want[2]]


async def main():
    for kind in (*sources, "old_cut"):
        out = {"song": song, "kind": kind, "svg_seconds": round(svg_s, 2), "homr": [], "claude": []}
        if kind != "old_cut":
            cut = crops.starts(gray, staves, sources[kind])
            strips = []
            for (img, f), want in zip(cut, truth):
                for size, px in SIZES.items():
                    if want[0]:
                        strip, top = reader.canvas(f["level"], f["top_line"], f["space"], px)
                        r = reader.read(strip, top, px)
                        out["homr"].append({"staff": f["staff"], "size": size, "read": {k: r[k] for k in ("clef", "key", "time")}, "right": right(*[r[k] and r[k][0] for k in ("clef", "key", "time")], want)})
                k = recheck.STAFF_PX / 4 / f["space"]
                strips.append((f["staff"], Image.fromarray(img).resize((round(img.shape[1] * k), round(img.shape[0] * k)), Image.Resampling.LANCZOS).convert("RGB")))
            sheets = [recheck._sheet(strips[i:i + 6]) for i in range(0, len(strips), 6)]
            order = list(range(len(truth)))
        else:
            sheets, n = recheck.start_pictures(page)
            found = sorted(recheck.staves_on(page).staves, key=lambda s: s.top + s.bottom)
            order = [min(range(len(staves)), key=lambda i: abs(float(staves[i].line(np.array([s.left]), 2)[0]) - (s.top + s.bottom) / 2)) for s in found]
        jpegs = [to_jpeg_bytes(s, 1568, 88) for s in sheets]
        out["pictures"] = []
        for i, j in enumerate(jpegs):
            (OUT / "compare" / f"{song}-{kind}-{i + 1}.jpg").write_bytes(j)
            out["pictures"].append([f"{song}-{kind}-{i + 1}.jpg", list(Image.open(io.BytesIO(j)).size)])
        answers = await asyncio.gather(*[llm.line_starts(jpegs) for _ in range(looks)])
        for a in answers:
            for x in a:
                if 1 <= x.line <= len(order):
                    want = truth[order[x.line - 1]]
                    out["claude"].append({"staff": order[x.line - 1] + 1, "read": [x.clef, x.sharps - x.flats, x.time], "right": right(x.clef, x.sharps - x.flats, x.time, want)})
        with open(OUT / "compare.jsonl", "a") as f:
            f.write(json.dumps(out) + "\n")

        def share(rows, i):
            v = [r["right"][i] for r in rows if r["right"][i] is not None]
            return f"{sum(v)}/{len(v)}"
        print(song, kind, "homr clef/key/time", *[share(out["homr"], i) for i in range(3)], "| claude", *[share(out["claude"], i) for i in range(3)], "svg s", out["svg_seconds"], flush=True)


asyncio.run(main())
