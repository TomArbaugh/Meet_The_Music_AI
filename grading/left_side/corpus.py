"""Round 3: every photo.  corpus.py <page> [looks by Claude]
  homr on each staff's start (new cuts, no filter; softly sharpened too), homr on the sharpened whole page for the beats, and Claude's clefs from the
  new cuts and from the app's own cuts. Everything is recorded; results3.py applies the rules to it. Written to .data/left_side_round3/."""
import asyncio
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
os.chdir(ROOT)
sys.path[:0] = [str(ROOT), str(HERE)]
OUT = ROOT / ".data" / "left_side_round3"
B, T = "bass", "treble"
# What a person reads at the start of each staff crops.py finds: (clef, sharps). "none": a staff printing nothing there. "not": no staff of this page's music.
# "fold": the start is lost in the fold. ("tight", clef, sharps): squeezed by the fold, readable enlarged. "missed": printed staves it doesn't find, with where they start.
N, X, F = "none", "not", "fold"
TRUTH = {
    "All by myself": dict(turn=0, staves=[N, (B, 0), *[N] * 7], beats=[("1-99", 4)], printed_time=["4/4"]),
    "Always": dict(turn=0, staves=[N, (B, -1), *[N] * 7], beats=[("1-99", 4)], printed_time=["4/4"]),
    "Can't Help Loving": dict(turn=0, staves=[N, (B, -3), *[N] * 7], beats=[("1-99", 4)], printed_time=["4/4"]),
    "Limehouse blues": dict(turn=0, staves=[N, (B, -4), *[N] * 7], beats=[("1-99", 4)], printed_time=["4/4"]),
    "Dragon 3": dict(turn=0, staves=list(zip([B, T, B, B, B, B, B, B, B, B, B, B, B, T, B], [1, 3, 3] * 5)), beats=[("1-99", 4)], printed_time=[]),
    "Dragon 6": dict(turn=0, staves=list(zip([B, T, B] * 3 + [T, T, B] + [B, T, B], [1, 3, 3] * 5)), beats=[("1-99", 4)], printed_time=[]),
    "IMG_8207": dict(turn=0, staves=[*[(T, 1)] * 5, X, *[(T, 0)] * 5, X], beats=[("1-5", 4), ("7-11", 4)], printed_time=["2/2", "2/2"]),
    "IMG_8208": dict(turn=0, staves=[(B, 0), (B, 0), N, (B, 0), N, (B, 0), N, (B, 0), N], beats=[("1-99", 4)], printed_time=[]),
    "IMG_8209": dict(turn=180, staves=[X, *[X] * 10, X], missed=[(.235, .235, "tight", B, 3)], beats=[("1-99", 4)], printed_time=["4/4"]),
    "IMG_8210": dict(turn=0, staves=[X, *[(B, -1)] * 5, X, (B, -1), X, *[(B, 1)] * 5, X, X], beats=[("2-8", 4), ("10-14", 3)], printed_time=["4/4", "3/4"]),
    "IMG_8211": dict(turn=180, staves=[F, F, F, ("tight", B, -3), F, ("tight", B, -4), F, ("tight", B, 2), F, ("tight", B, 3), ("tight", B, 4), F], beats=[("1-99", 4)], printed_time=["4/4"]),
    "IMG_8212": dict(turn=0, staves=[(B, 0)] * 9, missed=[(.085, .716, "clear", B, 3)], beats=[], printed_time=[]),
    "IMG_8213": dict(turn=0, staves=[F, F, F, F, *[(B, -4)] * 6], beats=[("1-2", 2), ("3-4", 3), ("5-10", 4)], printed_time=["2/4", "6/8", "4/4"]),
    "IMG_8214": dict(turn=90, staves=[(T, 1)] * 6, beats=[("1-99", 4)], printed_time=["4/4"]),
}


def append(name, record):
    with open(OUT / name, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(record, default=str) + "\n")


def bars(xml):
    """[(height of the line on the page, [beats in each bar])] for every line of music homr wrote, from its MusicXML."""
    import xml.etree.ElementTree as ET
    out = []
    for part in ET.fromstring(re.sub(r"<!-- imgpos: (\d+), (\d+) -->", r"<at>\1,\2</at>", xml)).iter("part"):
        div, line = 1, None
        for m in part.iter("measure"):
            if line is None or any(p.get("new-system") == "yes" for p in m.iter("print")):
                line = {"ys": [], "beats": []}
                out.append(line)
            at = top = 0
            for e in m:
                if e.tag == "attributes" and e.find("divisions") is not None:
                    div = int(e.findtext("divisions"))
                d = int(e.findtext("duration") or 0)
                if e.tag == "backup":
                    at -= d
                elif e.tag == "forward" or e.tag == "note" and e.find("chord") is None and e.find("grace") is None:
                    at += d
                top = max(top, at)
                if e.tag == "note":
                    line["ys"] += [int(a.text.split(",")[1]) for a in e.iter("at")]
            if top:
                line["beats"].append(round(top / div, 3))
    return [{"y": sorted(x["ys"])[len(x["ys"]) // 2] if x["ys"] else None, "beats": x["beats"]} for x in out]


async def main(name, looks):
    os.environ.update({"MT_LOG_DIR": str(OUT / "app" / name.replace(" ", "_")), "MT_EMBEDDINGS": "off"})
    import crops
    import numpy as np
    import pillow_heif
    import reader
    from PIL import Image, ImageFilter, ImageOps
    from round2 import FILTERS, SIZES

    from meetthemusic import main as app_main
    from meetthemusic import omr, recheck
    from meetthemusic.validation import to_jpeg_bytes
    pillow_heif.register_heif_opener()
    settings, llm, truth = app_main.settings, app_main.get_llm(), TRUTH[name]
    short = re.sub(r"\W", "", name.replace(" ", "_"))
    pics = OUT / "pictures"
    pics.mkdir(parents=True, exist_ok=True)
    photo = next(p for p in (Path.home() / "Desktop" / "music-for-app").rglob("*.HEIC") if p.stem == name)
    full = ImageOps.exif_transpose(Image.open(photo)).convert("RGB").rotate(truth["turn"], expand=True)
    page = full.copy()
    page.thumbnail((settings.work_long_side_px,) * 2, Image.Resampling.LANCZOS)
    out = {"page": name, "size": list(page.size), "seconds": {}, "tokens": []}
    reader.model()

    t = time.time()
    gray = np.asarray(page.convert("L"))
    staves = crops.find(gray)
    cut = crops.starts(gray, staves, np.asarray(full.convert("L")))
    out["seconds"]["cut"] = round(time.time() - t, 2)
    out["found"] = len(staves)
    assert len(truth["staves"]) == len(staves), f"{name}: {len(staves)} staves found, {len(truth['staves'])} described"

    rows, first = [], 0
    for img, f in cut:
        Image.fromarray(img).resize((430, round(img.shape[0] * 430 / img.shape[1]))).save(pics / f"{short}-new-{f['staff']}.jpg", quality=85)
        row = {"staff": f["staff"], "truth": truth["staves"][f["staff"] - 1], "middle": f["middle"], "left": f["left"], "cuts_through_staves": f["cuts_through_staves"], "looks": {}}
        for change in (None, "soft_sharpen"):
            for size, px in SIZES.items():
                strip, top = reader.canvas(f["level"], f["top_line"], f["space"], px)
                strip = FILTERS[change](strip) if change else strip
                t = time.time()
                r = reader.read(strip, top, px)
                s = time.time() - t
                row["looks"][f"{change or 'plain'} {size}"] = {k: r[k] for k in ("clef", "key", "time")} | {"seconds": round(s, 2)}
                if change is None and size == "normal":
                    first += s
        rows.append(row)
    out["seconds"]["plain look at every staff"] = round(first, 2)
    out["staves"] = rows

    usage = llm._log_usage

    def log_usage(call, model, message, started):
        usage(call, model, message, started)
        out["tokens"].append([now, message.usage.input_tokens, message.usage.output_tokens])
    llm._log_usage = log_usage
    strips = []
    for img, f in cut:
        k = recheck.STAFF_PX / 4 / f["space"]
        strips.append((f["staff"], Image.fromarray(img).resize((round(img.shape[1] * k), round(img.shape[0] * k)), Image.Resampling.LANCZOS).convert("RGB")))
    new = [recheck._sheet(strips[i:i + 6]) for i in range(0, len(strips), 6)]
    made = recheck.start_pictures(page)
    old, where = [], []
    if made:
        old = made[0]
        where = [[s.left, s.right, (s.top + s.bottom) / 2] for s in sorted(recheck.staves_on(page).staves, key=lambda s: s.top + s.bottom)]
    # which of the new cuts' staves each of the app's staves is: judged where the app says the staff starts
    same = []
    for x, r, y in where:
        extra = [i for i, q in enumerate(truth.get("missed", [])) if abs(q[0] * page.width - x) < .05 * page.width and abs(q[1] * page.height - y) < .02 * page.height]
        # its box spans the staff's whole tilt, so its middle is the height half way along
        d = [abs(float(s.line(np.array([min((x + r) / 2, s.x[-1])]), 2)[0]) - y) for s in staves]
        i = int(np.argmin(d)) if d else -1
        same.append(["missed", extra[0]] if extra else ["found", i + 1] if d and d[i] < 3 * staves[i].space[0] and x < staves[i].x[-1] else None)
    out["app_staves"] = {"where": where, "same": same}
    out["claude"] = {}
    for now, sheets in (("new", new), ("old", old)):
        jpegs = [to_jpeg_bytes(s, 1568, 88) for s in sheets]
        for i, j in enumerate(jpegs, 1):
            (pics / f"{short}-{now}-sheet{i}.jpg").write_bytes(j)
        t = time.time()
        answers = await asyncio.gather(*[llm.line_starts(jpegs) for _ in range(looks)], return_exceptions=True) if jpegs else []
        out["seconds"][f"Claude, {now} cuts"] = round(time.time() - t, 2)
        out["claude"][now] = [f"{type(a).__name__}: {a}"[:200] if isinstance(a, BaseException) else [x.model_dump() for x in a] for a in answers]

    t = time.time()
    sharp = page.filter(ImageFilter.UnsharpMask(radius=3, percent=150, threshold=2))
    ready = omr.prepare(sharp) if settings.prepare_pages else sharp
    folder = OUT / "tmp" / short
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    ready.save(folder / "page.png")
    command = omr._homr_command(settings, folder / "page.png")
    run = subprocess.run([command[0], str(HERE / "homr_recorded2.py"), str(folder / "seen"), command[1], command[2]], capture_output=True, text=True, timeout=300)
    out["seconds"]["homr page"] = round(time.time() - t, 2)
    if (folder / "page.musicxml").exists():
        xml = (folder / "page.musicxml").read_text()
        (OUT / "scores").mkdir(exist_ok=True)
        (OUT / "scores" / f"{short}.musicxml").write_text(xml)
        seen = folder / "seen" / "homr-page.jpg"
        out["lines"] = {"page_height": Image.open(seen).height if seen.exists() else None, "bars": bars(xml)}
    else:
        out["homr_error"] = (run.stdout + run.stderr)[-1500:]
    shutil.rmtree(folder, ignore_errors=True)
    out["usd"] = round(sum(i * settings.price_input_per_mtok + o * settings.price_output_per_mtok for _, i, o in out["tokens"]) / 1e6, 6)
    append("pages.jsonl", out)
    print(name, "found", len(staves), "app found", len(where), out["seconds"], "usd", out["usd"], out.get("homr_error", "")[-200:], flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5))
