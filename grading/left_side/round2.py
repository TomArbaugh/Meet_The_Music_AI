"""Round 2 of the left-side tests, steps 3 to 7:  .venv/bin/python grading/left_side/round2.py <song> <times> [--set NAME]

  before  every staff found and its start cut out along the white between the staves (crops.py)
  3, 4    homr reads the whole page from a sharpened copy
  5       a staff whose clef, key or time homr didn't get: its left side alone, enlarged, and shrunken if that gives nothing; and the beats of every bar are counted
  6       at the same time Claude reads an unsharpened copy (the page and the cut-out starts), without being told what homr found
  7       where the two differ the spot is read again by homr through FILTERS at SIZES, each with how sure it was. All staves get all of them, needed or not
Written to .data/left_side_round2/: tests.jsonl, steps.jsonl, pictures/.
"""
import argparse
import asyncio
import fcntl
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / ".data" / "left_side_round2"
PHOTOS = Path.home() / "Desktop" / "music-for-app"
B, T, NONE = "bass", "treble", (None, None, None)
# what is printed at the start of every staff, top to bottom: clef, sharps, time signature
TRUTH = {
    "dragon3": ("Dragon 3.HEIC", [(c, k, None) for c, k in zip([B, T, B, B, B, B, B, B, B, B, B, B, B, T, B], [1, 3, 3] * 5)]),
    "dragon6": ("Dragon 6.HEIC", [(c, k, None) for c, k in zip([B, T, B] * 3 + [T, T, B] + [B, T, B], [1, 3, 3] * 5)]),
    "limehouse": ("Limehouse blues.HEIC", [NONE, (B, -4, "4/4"), *[NONE] * 7]),
    "always": ("Always.HEIC", [NONE, (B, -1, "4/4"), *[NONE] * 7]),
}
METER = "4/4"  # all four
PARTS = ("clef", "key", "time")
SIZES = {"shrunken": 7, "normal": 10, "enlarged": 15}  # staff spaces in pixels, on the strip homr reads; about 7 to 11 when it reads a whole page


def kernel(k):
    return lambda g: cv2.filter2D(g.astype(np.float32), -1, np.array(k, np.float32), borderType=cv2.BORDER_REPLICATE)


def clip(a):
    return np.clip(a, 0, 255).astype(np.uint8)


def even_light(g):
    paper = cv2.GaussianBlur(cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8)), (0, 0), 7).astype(np.float32)
    return clip((g / np.maximum(paper, 1) * 255 - 60) * 255 / 180)


FILTERS = {
    "edges_8": lambda g: clip(255 - kernel([[-1, -1, -1], [-1, 8, -1], [-1, -1, -1]])(g)),  # the kernel asked for; turned to dark on white, as homr expects ink to be dark
    "sharpen_9": lambda g: clip(kernel([[-1, -1, -1], [-1, 9, -1], [-1, -1, -1]])(g)),  # the same with the picture itself added back
    "soft_sharpen": lambda g: clip(g + 1.5 * (g.astype(np.float32) - cv2.GaussianBlur(g, (0, 0), 1.5))),
    "even_light": even_light,
    "black_white": lambda g: cv2.threshold(even_light(g), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1],
}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("song", choices=TRUTH); p.add_argument("times", type=int); p.add_argument("--set", default="round2")
    a = p.parse_args()
    (OUT / "pictures").mkdir(parents=True, exist_ok=True)
    os.environ |= {"MT_LOG_DIR": str(OUT / "app" / f"{a.song}-{uuid.uuid4().hex[:6]}"), "MT_EMBEDDINGS": "off"}
    os.chdir(ROOT)
    sys.path[:0] = [str(ROOT), str(HERE)]
    import crops
    import pillow_heif
    import reader
    from PIL import Image, ImageFilter, ImageOps

    from meetthemusic import llm as llm_module
    from meetthemusic import main as app_main
    from meetthemusic import omr, recheck
    from meetthemusic.validation import to_jpeg_bytes
    pillow_heif.register_heif_opener()
    settings, llm = app_main.settings, app_main.get_llm()
    llm_module.LINE_STARTS_PROMPT = "The first picture is a whole printed page, to show where everything stands. The pictures after it, with the red numbers, are what this is about.\n\n" \
        + llm_module.LINE_STARTS_PROMPT.replace("(parts of the staff above or below may show too)", "(a little of what stands above or below may show too)")
    photo, truth = TRUTH[a.song]
    data = (PHOTOS / photo).read_bytes()
    reader.model()  # loaded once, as a server would have it
    lock = threading.Lock()

    def append(name, record):
        with lock, open(OUT / name, "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(json.dumps(record, default=str) + "\n")

    def one():
        with open(OUT / "count.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            n = int((OUT / "count").read_text()) + 1 if (OUT / "count").exists() else 1
            (OUT / "count").write_text(str(n))
        test = {"id": f"{n:03}", "set": a.set, "song": a.song, "began": time.time(), "seconds": {}, "pictures": [], "tokens": []}
        start = time.time()

        def step(kind, /, **facts):
            append("steps.jsonl", {"test": test["id"], "song": a.song, "at": round(time.time() - start, 2), "step": kind, **facts})

        def picture(what, img, whom):
            if not isinstance(img, bytes):
                buf = io.BytesIO()
                (Image.fromarray(img) if isinstance(img, np.ndarray) else img).save(buf, "PNG")
                img = buf.getvalue()
            name = hashlib.sha256(img).hexdigest()[:16] + (".png" if img[:4] == b"\x89PNG" else ".jpg")
            if not (OUT / "pictures" / name).exists():
                (OUT / "pictures" / name).write_bytes(img)
            size = Image.open(io.BytesIO(img)).size
            test["pictures"].append({"what": what, "for": whom, "file": name, "size": list(size)})
            step("picture", what=what, for_whom=whom, file=name, size=list(size))
            return name

        def timed(name, began):
            test["seconds"][name] = round(time.time() - began, 2)

        step("begin", song=a.song, photo=photo)
        t = time.time()
        full = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        page = full.copy()
        page.thumbnail((settings.work_long_side_px,) * 2, Image.Resampling.LANCZOS)
        timed("open the photo", t)
        picture("the page", page, "app")

        # --- every staff and its start
        t = time.time()
        gray = np.asarray(page.convert("L"))
        staves = crops.find(gray)
        cut = crops.starts(gray, staves, np.asarray(full.convert("L")))
        timed("find and cut the staves", t)
        step("staves", found=len(staves), printed=len(truth), starts=[{k: v for k, v in f.items() if k != "level"} for _, f in cut])
        test["staves_found"] = len(staves)
        whole = len(staves) == len(truth)

        # --- 3 and 4: homr on a sharpened copy
        homr = {"staves": [], "xml": None}

        def read_page():
            t = time.time()
            sharp = page.filter(ImageFilter.UnsharpMask(radius=3, percent=150, threshold=2))
            ready = omr.prepare(sharp) if settings.prepare_pages else sharp
            timed("sharpen and erase words", t)
            picture("sharpened page for homr", ready, "homr")
            folder = OUT / "tmp" / f"{test['id']}-{uuid.uuid4().hex[:6]}"
            folder.mkdir(parents=True)
            ready.save(folder / "page.png")
            t = time.time()
            command = omr._homr_command(settings, folder / "page.png")
            run = subprocess.run([command[0], str(HERE / "homr_recorded2.py"), str(folder / "seen"), command[1], command[2]], capture_output=True, text=True, timeout=300,
                                 env=os.environ | {"MT_ALL_STAVES_JSON": str(folder / "all.json")})
            timed("homr on the whole page", t)
            if (folder / "seen" / "homr-page.jpg").exists():
                picture("homr's own page", (folder / "seen" / "homr-page.jpg").read_bytes(), "homr")
            if (folder / "seen" / "homr-staves.json").exists():
                homr["staves"] = json.loads((folder / "seen" / "homr-staves.json").read_text())["staves"]
                for i, s in enumerate(homr["staves"], 1):
                    s["picture"] = picture(f"homr staff {i}", (folder / "seen" / s["picture"]).read_bytes(), "homr")
            if (folder / "page.musicxml").exists():
                homr["xml"] = (folder / "page.musicxml").read_text()
                (OUT / "scores").mkdir(exist_ok=True)
                (OUT / "scores" / f"{test['id']}-{a.song}.musicxml").write_text(homr["xml"])
            step("homr_page", code=run.returncode, staves=homr["staves"], positions=json.loads((folder / "all.json").read_text()) if (folder / "all.json").exists() else None, printed=(run.stdout + run.stderr)[-6000:])
            shutil.rmtree(folder, ignore_errors=True)

        # --- 6: Claude on an unsharpened copy
        claude = {"lines": []}

        def ask_claude():
            t = time.time()
            strips = []
            for img, f in cut:
                k = recheck.STAFF_PX / 4 / f["space"]
                strips.append((f["staff"], Image.fromarray(img).resize((round(img.shape[1] * k), round(img.shape[0] * k)), Image.Resampling.LANCZOS).convert("RGB")))
            sheets = [recheck._sheet(strips[i:i + 6]) for i in range(0, len(strips), 6)]
            jpegs = [to_jpeg_bytes(page), *[to_jpeg_bytes(s, 1568, 88) for s in sheets]]
            for i, j in enumerate(jpegs):
                picture("unsharpened page for Claude" if not i else f"line starts for Claude {i}", j, "claude")
            usage = llm._log_usage

            def log_usage(call, model, message, started):
                usage(call, model, message, started)
                test["tokens"].append([call, message.usage.input_tokens, message.usage.output_tokens])
            llm._log_usage = log_usage
            try:
                claude["lines"] = [x.model_dump() for x in asyncio.run_coroutine_threadsafe(llm.line_starts(jpegs), loop).result()]
            except Exception as exc:  # noqa: BLE001
                test["claude_error"] = f"{type(exc).__name__}: {exc}"[:300]
            llm._log_usage = usage
            timed("Claude", t)
            step("claude", answer=claude["lines"], error=test.get("claude_error"), tokens=test["tokens"])

        t = time.time()
        both = [threading.Thread(target=read_page), threading.Thread(target=ask_claude)]
        [x.start() for x in both]
        [x.join() for x in both]
        timed("homr's page and Claude together", t)

        # what homr got for each staff from the page
        got = [{} for _ in cut]
        for s in homr["staves"]:
            opening = []
            for x in s["symbols"]:
                if x["read"].startswith(("note", "rest", "measureRest")) or "barline" in x["read"]:
                    break
                opening.append(x)
            clefs = [x for x in opening if x["read"].startswith("clef")]
            keys = [x for x in opening if x["read"].startswith("keySignature")]
            times = [x for x in opening if x["read"].startswith("timeSignature")]
            for half, (x, y) in enumerate(s["at"]):
                near = min(range(len(cut)), key=lambda i: abs(float(staves[i].line(np.array([x]), 2)[0]) - y), default=None)
                if near is None or abs(float(staves[near].line(np.array([x]), 2)[0]) - y) > 2.5 * staves[near].space[0]:
                    continue
                g = {"strip": s["picture"], "carried": s["carried_clef"]}
                if not s["carried_clef"]:
                    if half < len(clefs):
                        g["clef"] = ({"clef_F4": B, "clef_G2": T, "clef_C3": "alto", "clef_C4": "tenor"}.get(clefs[half]["read"], clefs[half]["read"]), clefs[half]["sure"])
                    if keys:
                        g["key"] = (int(keys[0]["read"].split("_")[1]), keys[0]["sure"])
                    if times:
                        g["time"] = (times[0]["read"].replace("timeSignature", "").replace("/", "?/") if times[0]["read"].startswith("timeSignature/") else times[0]["read"].replace("timeSignature", ""), times[0]["sure"])
                got[near] = g
        step("homr_by_staff", staves=got)

        # --- 5: what is missing, looked for on the left side alone; and the beats counted
        t = time.time()

        def look(f, size, change=None):
            strip, top = reader.canvas(f["level"], f["top_line"], f["space"], SIZES[size])
            if change:
                strip = FILTERS[change](strip)
            began = time.time()
            r = reader.read(strip, top, SIZES[size])
            return r | {"seconds": round(time.time() - began, 3), "picture": picture(f"staff {f['staff']} {size} {change or 'plain'}", strip, "homr")}

        sharp_level = FILTERS["soft_sharpen"]
        filled = []
        for g, (_, f) in zip(got, cut):
            now = {k: g.get(k) for k in PARTS}
            # a key of no signs is also what homr says when it sees none, so that is looked at again too
            missing = [k for k in PARTS if now[k] is None or k == "key" and now[k][0] == 0]
            looks = {}
            for size in ("enlarged", "shrunken"):
                if not missing:
                    break
                strip, top = reader.canvas(f["level"], f["top_line"], f["space"], SIZES[size])
                strip = sharp_level(strip)
                r = reader.read(strip, top, SIZES[size])
                looks[size] = {k: r[k] for k in PARTS} | {"picture": picture(f"staff {f['staff']} left side {size}", strip, "homr")}
                for k in list(missing):
                    if r[k] is not None and not (k == "key" and r[k][0] == 0):
                        now[k] = r[k]
                        missing.remove(k)
            filled.append({"was_missing": [k for k in PARTS if g.get(k) is None or k == "key" and g[k][0] == 0], "looks": looks, "now": now})
        timed("left side alone", t)
        t = time.time()
        beats, counted = Counter(), None
        if homr["xml"]:
            try:
                from music21 import converter, stream
                score = converter.parse(homr["xml"])
                beats = Counter(round(float(m.highestTime), 2) for m in score.recurse().getElementsByClass(stream.Measure) if m.highestTime > 0)
                length, n = beats.most_common(1)[0]
                counted = {"time": {4: "4/4", 3: "3/4", 2: "2/4", 6: "6/4", 5: "5/4", 1.5: "3/8", 4.5: "9/8"}.get(length, f"{length} beats"), "bars_that_say_so": n, "bars": sum(beats.values())}
            except Exception as exc:  # noqa: BLE001
                counted = {"error": str(exc)[:200]}
        timed("count the beats", t)
        step("left_side", staves=filled, beats=dict(beats), counted=counted)

        # --- 7: where they differ, and five filters at three sizes everywhere
        said = {x["line"]: x for x in claude["lines"]}
        t = time.time()
        rows = []
        for i, ((_, f), g, more) in enumerate(zip(cut, got, filled)):
            c = said.get(f["staff"])
            c = {"clef": c["clef"], "key": c["sharps"] - c["flats"] if c["clef"] else None, "time": {"C": "4/4", "cut": "2/2"}.get(c["time"], c["time"])} if c else None
            h = {k: more["now"][k][0] if more["now"][k] else None for k in PARTS}
            differ = [k for k in PARTS if c is None or c[k] != h[k]]
            reads = [{"filter": name or "plain", "size": size, **look(f, size, name)} for name in (None, *FILTERS) for size in SIZES]
            votes = {k: defaultdict(float) for k in PARTS}
            for r in reads:
                if r["filter"] != "plain":
                    for k in PARTS:
                        votes[k][str(r[k][0]) if r[k] else "None"] += r[k][1] if r[k] else .5
            row = {"staff": f["staff"], "homr_page": {k: g.get(k) for k in PARTS}, "carried": g.get("carried"), "homr": h, "homr_sure": {k: more["now"][k][1] if more["now"][k] else None for k in PARTS}, "claude": c, "differ": differ,
                   "votes": {k: {x: round(v, 2) for x, v in sorted(votes[k].items(), key=lambda q: -q[1])} for k in PARTS}, "reads": [{k: v for k, v in r.items() if k != "considered"} for r in reads],
                   "printed": dict(zip(PARTS, truth[i])) if whole else None}
            rows.append(row)
            step("staff", **row, considered=[r["considered"] for r in reads])
        timed("five filters at three sizes", t)
        test["reads"] = sum(len(r["reads"]) for r in rows)
        test["staves"], test["counted"] = rows, counted
        test["seconds"]["all"] = round(time.time() - start, 2)
        test["usd"] = round(sum(i * settings.price_input_per_mtok + o * settings.price_output_per_mtok for _, i, o in test["tokens"]) / 1e6, 6)
        append("tests.jsonl", test)
        step("end", seconds=test["seconds"], usd=test["usd"])
        print(test["id"], a.song, test["seconds"], "usd", test["usd"], "counted", counted, "differ", [(r["staff"], r["differ"]) for r in rows if r["differ"]], test.get("claude_error", ""), flush=True)

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    for _ in range(a.times):
        one()


if __name__ == "__main__":
    main()
