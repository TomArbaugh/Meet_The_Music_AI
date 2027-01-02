"""Tests of the left side of a page only: the clef, key and time signature printed at the start of the lines.

    .venv/bin/python grading/left_side/run.py <set> <way> <song> <times> [--scale 1.5] [--change NAME] [--homr-width N] [--first N]

way:    claude  Claude alone: its look at the whole page, then its look at the enlarged line starts
        starts  only the second of those
        homr    homr alone, told nothing about the page
        app     the app as it is, from the upload to the answer
scale:  how large the photo, and every picture made of it for Claude, is next to what the app uses now (1). homr itself always makes its page 1920 pixels wide;
        --homr-width changes that.
change: another alteration of the photo (CHANGES below).

Everything goes to .data/left_side_tests/: tests.jsonl (one line per test, with each step's answer and whether it was right), steps.jsonl (every step, picture and
app event, in order), pictures/ (every picture as it was evaluated, stored once however often it was used). At most LIMIT tests are ever run.
"""
import argparse
import asyncio
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / ".data" / "left_side_tests"
LIMIT = 499
PHOTOS = Path.home() / "Desktop" / "music-for-app"
B, T = "bass", "treble"
# What is printed, staff by staff from the top: (clef, sharps, height of the staff on the page as a share of it). `parts` and `time` are the song's.
SONGS = {
    "dragon3": dict(photo="Dragon 3.HEIC", clefs=[B, T, B], keys=[1, 3, 3], time=None, staves=[(c, k, y / 2212) for c, k, y in zip(
        [B, T, B, B, B, B, B, B, B, B, B, B, B, T, B], [1, 3, 3] * 5, [210, 290, 398, 545, 648, 755, 967, 1090, 1195, 1363, 1480, 1575, 1718, 1823, 1920])]),
    "limehouse": dict(photo="Limehouse blues.HEIC", clefs=[B], keys=[-4], time=[4, 4], staves=[(B, -4, 578 / 2212)]),
    "cant_help": dict(photo="Can't Help Loving.HEIC", clefs=[B], keys=[-3], time=[4, 4], staves=None),
    "always": dict(photo="Always.HEIC", clefs=[B], keys=[-1], time=[4, 4], staves=None),
    "img_8214": dict(photo="old-tests/IMG_8214.HEIC", clefs=[T], keys=[1], time=[4, 4], staves=None),
}
now: ContextVar[dict | None] = ContextVar("test", default=None)


def line(name, record):
    with open(OUT / name, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(record, default=str) + "\n")


def step(kind, /, **facts):
    test = now.get()
    if test is not None:
        line("steps.jsonl", {"test": test["id"], "at": round(time.time() - test["began"], 2), "step": kind, **facts})


def picture(what, data, for_whom):
    """Keep a picture exactly as it was given to its reader. `data`: the bytes, or a PIL picture (then kept without loss)."""
    from PIL import Image
    if not isinstance(data, bytes):
        buf = io.BytesIO()
        data.save(buf, format="PNG")
        data = buf.getvalue()
    size = Image.open(io.BytesIO(data)).size
    name = hashlib.sha256(data).hexdigest()[:16] + (".png" if data[:4] == b"\x89PNG" else ".jpg")
    (OUT / "pictures").mkdir(exist_ok=True)
    if not (OUT / "pictures" / name).exists():
        (OUT / "pictures" / name).write_bytes(data)
    test = now.get()
    if test is not None:
        test["pictures"].append({"what": what, "for": for_whom, "file": name, "size": list(size)})
    step("picture", what=what, for_whom=for_whom, file=name, size=list(size), bytes=len(data))
    return name


# --- alterations of the photo ---------------------------------------------------------------------------------------------------------

def even_light(img):
    """The paper's own brightness divided out, so shadows go and the ink stays."""
    import cv2
    import numpy as np
    from PIL import Image
    gray = np.asarray(img.convert("L"))
    k = max(gray.shape) // 40 | 1
    paper = cv2.medianBlur(cv2.dilate(gray, np.ones((15, 15), np.uint8)), min(k, 255))
    return Image.fromarray(np.clip(gray / np.maximum(paper, 1) * 255, 0, 255).astype("uint8")).convert("RGB")


def black_white(img):
    import cv2
    import numpy as np
    from PIL import Image
    gray = np.asarray(even_light(img).convert("L"))
    return Image.fromarray(cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]).convert("RGB")


def sharpen(img):
    from PIL import ImageFilter
    return img.filter(ImageFilter.UnsharpMask(radius=3, percent=150, threshold=2))


CHANGES = {"even_light": even_light, "black_white": black_white, "sharpen": sharpen}


def one_by_one(recheck, page, tight=False):
    """Changes only the cutting: every staff start in a picture of its own, and with `tight` only the staff itself and much larger."""
    from PIL import Image, ImageOps
    found = recheck.staves_on(page)
    staves = sorted(found.staves, key=lambda s: s.top + s.bottom)
    height = sorted(s.bottom - s.top for s in staves)[len(staves) // 2] or 1
    out = []
    for s in staves[:recheck.MOST_STARTS]:
        left, right, above = (0.8, 3.0, 0.35) if tight else (recheck.LEFT_OF_STAFF, recheck.INTO_STAFF, recheck.ABOVE)
        box = (max(s.left - left * height, 0), max(s.top - above * height, 0), min(s.left + right * height, page.width), min(s.bottom + above * height, page.height))
        cut = ImageOps.autocontrast(page.crop(tuple(round(v) for v in box)).convert("L"), cutoff=1)
        scale = (260 if tight else recheck.STAFF_PX) / height
        out.append((len(out) + 1, cut.resize((round(cut.width * scale), round(cut.height * scale)), Image.Resampling.LANCZOS).convert("RGB")))
    return [recheck._sheet([strip]) for strip in out], len(staves)


# --- what is right --------------------------------------------------------------------------------------------------------------------

def judge(song, clefs=None, keys=None, time_=None, asked=("clef", "key", "time")):
    want, out = SONGS[song], {}
    if "clef" in asked:
        out["clef"] = None if not clefs or None in clefs else list(clefs) == want["clefs"]
    if "key" in asked:
        out["key"] = None if not keys or None in keys else list(keys) == want["keys"]
    if "time" in asked:
        out["time"] = (None if want["time"] else True) if not time_ else list(time_) == want["time"]
    return out


def judge_staves(song, answers, heights):
    """One look at the line starts, staff by staff. `heights`: where each numbered staff is on the page, as a share of it."""
    truth = SONGS[song]["staves"]
    if not truth:
        return None
    out = []
    for a in answers:
        if not 1 <= a["line"] <= len(heights):
            continue
        clef, sharps, y = min(truth, key=lambda t: abs(t[2] - heights[a["line"] - 1]))
        if abs(y - heights[a["line"] - 1]) > 0.02:
            continue  # a title, or a line that prints nothing at its start
        out.append({"staff": a["line"], "clef": a["clef"], "want_clef": clef, "sharps": a["sharps"] - a["flats"], "want_sharps": sharps, "off_by": round(abs(y - heights[a["line"] - 1]), 4)})
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("set"); p.add_argument("way"); p.add_argument("song", choices=SONGS); p.add_argument("times", type=int)
    p.add_argument("--scale", type=float, default=1.0); p.add_argument("--change", default=""); p.add_argument("--homr-width", type=int, default=0); p.add_argument("--workers", type=int, default=2)
    a = p.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    session = f"{a.set}-{a.way}-{a.song}-{uuid.uuid4().hex[:6]}"
    logs = OUT / "app" / session
    os.environ |= {"MT_LOG_DIR": str(logs), "MT_EMBEDDINGS": "off", "MT_VISITOR_MAX_SONGS": "0", "MT_VISITOR_MAX_USD": "0", "MT_RATE_LIMIT_PER_MINUTE": "100000"}
    if a.homr_width:
        os.environ["LS_HOMR_WIDTH"] = str(a.homr_width)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from meetthemusic import main as app_main
    from meetthemusic import omr, recheck, trace, validation
    from meetthemusic.logging_setup import request_id_var
    from meetthemusic.orientation import axis_candidates, rotate

    trace.KEEP_READINGS = 100000
    settings, llm = app_main.settings, app_main.get_llm()
    settings.work_long_side_px = round(settings.work_long_side_px * a.scale)
    recheck.STAFF_PX, recheck.SIGN_WIDTHS = round(recheck.STAFF_PX * a.scale), tuple(round(w * a.scale) for w in recheck.SIGN_WIDTHS)
    plain = validation.to_jpeg_bytes
    sized = lambda img, long_side=1568, quality=85: plain(img, round(long_side * a.scale), quality)  # noqa: E731
    app_main.to_jpeg_bytes = recheck.to_jpeg_bytes = sized
    if a.change in CHANGES:
        normal = app_main.validate_and_normalize

        def changed(data, s):
            out = normal(data, s)
            out.image = CHANGES[a.change](out.image)
            if out.full is not None:
                out.full = CHANGES[a.change](out.full) if a.change != "even_light" else out.full
            return out
        app_main.validate_and_normalize = changed
    elif a.change in ("one_by_one", "one_by_one_tight"):
        recheck.start_pictures = lambda page: one_by_one(recheck, page, a.change.endswith("tight"))
    elif a.change and a.change != "sharpen_for_homr":
        sys.exit(f"no such change: {a.change}")

    tests: dict[str, dict] = {}  # by the app's request id, as its work runs in tasks of its own

    def mine():
        return now.get() or tests.get(request_id_var.get() or "")

    def record_call(name):
        real = getattr(llm, name)

        async def call(given, *rest, **kw):
            test = mine()
            token = now.set(test)
            try:
                for i, jpeg in enumerate(given if isinstance(given, list) else [given], 1):
                    picture(f"Claude {name} {i}", jpeg, "claude")
                began = time.time()
                try:
                    answer = await real(given, *rest, **kw)
                except Exception as exc:
                    step("claude_failed", call=name, error=str(exc)[:300])
                    raise
                said = [x.model_dump() for x in answer] if isinstance(answer, list) else answer.model_dump() if hasattr(answer, "model_dump") else answer
                step("claude_answer", call=name, seconds=round(time.time() - began, 2), answer=said)
                if test is not None:
                    test["claude"].append({"call": name, "seconds": round(time.time() - began, 2), "answer": said if name != "vision" else {k: said.get(k) for k in ("clef", "key_sharps", "time_signature", "staves_per_system", "solo_line", "clef_first_line_only")}})
                return answer
            finally:
                now.reset(token)
        setattr(llm, name, call)
    for name in ("upside_down", "first_key", "first_song", "line_starts", "row_signs", "vision"):
        record_call(name)
    usage = llm._log_usage

    def log_usage(call, model, message, started):
        usage(call, model, message, started)
        test, u = mine(), getattr(message, "usage", None)
        if test is not None and u is not None:
            test["tokens"].append([call, u.input_tokens, u.output_tokens])
    llm._log_usage = log_usage

    command = omr._homr_command

    def recorded(s, path):
        python, runner, image = command(s, path)
        if a.change == "sharpen_for_homr":  # every picture homr gets, and none that Claude or the search for staves gets
            from PIL import Image
            sharpen(Image.open(path).convert("RGB")).save(path)
        test = mine()
        folder = OUT / "tmp" / f"{(test or {}).get('id', 'none')}-{uuid.uuid4().hex[:8]}"
        if test is not None:
            test["homr_folders"].append([str(folder), time.time() - test["began"]])
            token = now.set(test)
            picture("homr input", path.read_bytes(), "homr")
            now.reset(token)
        return [python, str(Path(__file__).with_name("homr_recorded.py")), str(folder), runner, image]
    omr._homr_command = recorded

    def homr_pictures(test):
        """What homr made of each picture it was given: its page, and every staff as it read it."""
        runs = []
        for folder, at in test.pop("homr_folders"):
            f, run = Path(folder), {"at": round(at, 1)}
            if (f / "homr-page.jpg").exists():
                run["page"] = picture("homr's own page", (f / "homr-page.jpg").read_bytes(), "homr")
            if (f / "homr-staves.json").exists():
                run["staves"] = [{**s, "picture": picture(f"homr staff {i}", (f / s["picture"]).read_bytes(), "homr")} for i, s in enumerate(json.loads((f / "homr-staves.json").read_text()), 1)]
            step("homr_read", **run)
            runs.append(run)
            shutil.rmtree(f, ignore_errors=True)
        test["homr"] = runs

    photo = PHOTOS / SONGS[a.song]["photo"]
    data = photo.read_bytes()

    def heights(page):
        found = recheck.staves_on(page)
        return [(s.top + s.bottom) / 2 / page.height for s in sorted(found.staves, key=lambda s: s.top + s.bottom)] if found else []

    def begin():
        with open(OUT / "count.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            file = OUT / "count"
            n = int(file.read_text()) if file.exists() else 0
            if n >= LIMIT:
                sys.exit("the limit of tests is reached")
            file.write_text(str(n + 1))
        test = {"id": f"{n + 1:03}", "set": a.set, "way": a.way, "song": a.song, "scale": a.scale, "change": a.change, "homr_width": a.homr_width, "began": time.time(),
                "session": session, "pictures": [], "claude": [], "tokens": [], "homr_folders": []}
        now.set(test)
        step("begin", **{k: test[k] for k in ("set", "way", "song", "scale", "change", "homr_width")}, photo=photo.name)
        return test

    def finish(test):
        homr_pictures(test)
        test["seconds"] = round(time.time() - test["began"], 1)
        test["usd"] = round(sum(i * settings.price_input_per_mtok + o * settings.price_output_per_mtok for _, i, o in test["tokens"]) / 1e6, 5)
        line("tests.jsonl", test)
        step("end", seconds=test["seconds"], usd=test["usd"], result=test.get("result"))
        print(test["id"], test["set"], test["song"], test["seconds"], "s", json.dumps(test.get("result"))[:230], flush=True)

    def upright_page():
        page = app_main.validate_and_normalize(data, settings).image
        return rotate(page, axis_candidates(page)[0])

    async def starts(test, page, parts):
        pictures, count = recheck.start_pictures(page)
        answer = await llm.line_starts([sized(p_, 1568, 88) for p_ in pictures])
        seen = recheck.printed(answer, count, parts)
        said = [x.model_dump() for x in answer]
        test["result"]["starts"] = {"staves_found": count, "clefs": seen.clefs, "keys": seen.keys, "time": seen.time, **{f"{k}_right": v for k, v in judge(a.song, seen.clefs, seen.keys, seen.time).items()}}
        test["result"]["staff_by_staff"] = judge_staves(a.song, said, heights(page))

    async def claude(only_starts):
        test = begin()
        test["result"] = {}
        try:
            page = await asyncio.to_thread(upright_page)
            if not only_starts:
                r = await llm.vision(sized(page))
                want = SONGS[a.song]
                time_ = {"C": [4, 4], "cut": [2, 2]}.get(r.time_signature) or ([int(x) for x in r.time_signature.split("/")] if r.time_signature and re.fullmatch(r"\d+/\d+", r.time_signature) else None)
                test["result"]["page"] = {"clef": r.clef, "key": r.key_sharps, "time": time_, "clef_right": None if r.clef is None else r.clef == want["clefs"][0],
                                          "key_right": None if r.key_sharps is None else r.key_sharps == want["keys"][0], "time_right": (time_ == want["time"]) if time_ else (None if want["time"] else True)}
            await starts(test, page, len(SONGS[a.song]["clefs"]))
        except Exception as exc:  # noqa: BLE001
            test["result"]["error"] = f"{type(exc).__name__}: {exc}"[:300]
        finish(test)

    def homr():
        test = begin()
        page = upright_page()
        picture("page before words are erased", page, "app")
        xml, staffs, tail, printed, found = omr.run_homr(omr.prepare(page) if settings.prepare_pages else page, settings)
        if xml:
            h = recheck.header(xml)
            test["result"] = {"clefs": h.clefs, "keys": h.keys, "time": h.time, "staffs": staffs, **{f"{k}_right": v for k, v in judge(a.song, h.clefs, h.keys, h.time, ("clef", "key", "time") if SONGS[a.song]["time"] else ("clef", "key")).items()}}
        else:
            test["result"] = {"error": tail[-200:]}
        finish(test)

    def app(client):
        test = begin()
        r = client.post("/api/analyze", data={"stream": "true"}, files={"image": (f"{test['id']}.heic", data, "image/heic")})
        body = json.loads(r.text.strip().splitlines()[-1])
        refused, error = "reading" in body, body.get("error")
        body = body.get("result") or body.get("reading") or body
        xml, why = body.get("musicxml"), {w["category"]: w["score"] for w in body.get("analysis", {}).get("turned_down", [])}
        if xml:
            h = recheck.header(xml)
            test["result"] = {"clefs": h.clefs, "keys": h.keys, "time": h.time, "refused": refused, "refused_over": why,
                              **{f"{k}_right": v for k, v in judge(a.song, h.clefs, h.keys, h.time, ("clef", "key", "time") if SONGS[a.song]["time"] else ("clef", "key")).items()}}
        else:
            test["result"] = {"error": error, "refused": refused}
        test["request_id"] = body.get("request_id")
        # the app's own log of this reading goes into the steps, in order
        for file in logs.glob("*.jsonl*"):
            for l in open(file, encoding="utf-8"):
                if f'"{test["request_id"]}"' in l and test["request_id"]:
                    e = json.loads(l)
                    step("app_event", **{k: v for k, v in e.items() if k not in ("level", "logger", "msg", "request_id")})
        finish(test)

    if a.way in ("claude", "starts"):
        async def all_of_them():
            gate = asyncio.Semaphore(a.workers)

            async def one():
                async with gate:
                    await claude(a.way == "starts")
            await asyncio.gather(*[asyncio.create_task(one()) for _ in range(a.times)])
        asyncio.run(all_of_them())
    elif a.way == "homr":
        with ThreadPoolExecutor(a.workers) as pool:
            for f in [pool.submit(homr) for _ in range(a.times)]:
                f.result()
    else:
        from fastapi.testclient import TestClient
        reading = app_main._read_photo

        async def read_photo(data_, *rest, **kw):  # ties the app's request to its test
            test = pending.pop(0)
            tests[request_id_var.get()] = test
            now.set(test)
            return await reading(data_, *rest, **kw)
        pending = []
        app_main._read_photo = read_photo
        client = TestClient(app_main.app, raise_server_exceptions=False)
        client.__enter__()
        lock = threading.Lock()
        post = client.post

        def posted(*args, **kw):
            with lock:  # one at a time goes in, so the next reading to start is this one
                pending.append(now.get())
                out = pool2.submit(post, *args, **kw)
                while pending:
                    time.sleep(0.02)
                    if out.done():
                        pending.clear()
            return out.result()
        client.post = posted
        with ThreadPoolExecutor(a.workers) as pool, ThreadPoolExecutor(a.workers) as pool2:
            for f in [pool.submit(app, client) for _ in range(a.times)]:
                f.result()
        client.__exit__(None, None, None)


if __name__ == "__main__":
    main()
