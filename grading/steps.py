"""Grade the reading after every step, to see which repairs help and which ones hurt.

    .venv/bin/python grading/steps.py 2026-12-23a

Uses the music saved after each step in .data/grading/<run>/readings/. Solo-and-piano pages show the solo as printed
before the last step, so read their numbers step against step, not against the final grade.
"""
import json
import sys
import warnings
from concurrent.futures import ProcessPoolExecutor

from grade import CHECKS, ROOT, grade

KEEP = ("first-reading", "solo-replaced", "time-signature", "extra-bars", "line-by-line", "short-bars-read-again", "tidied", "layout", "short-bars-filled", "shown")


def one(job):
    warnings.simplefilter("ignore")
    name, step, path, result = job
    try:
        got, _ = grade(name, {**result, "musicxml": path.read_text()})
    except Exception as error:  # a step that no longer parses is worth seeing, not hiding
        return name, step, f"could not be graded: {error}"
    g = got["grades"]
    return name, step, f"bars {got['why'][CHECKS[0]].split(' ')[0]:>3} | notes {g[CHECKS[1]]} | exact {got.get('exact')} | beats {g[CHECKS[9]]} | rests {g[CHECKS[11]]} | clefs {g[CHECKS[4]]} | key {g[CHECKS[2]]} | perfect {got.get('perfect_bars')}"


if __name__ == "__main__":
    folder, jobs = ROOT / ".data" / "grading" / sys.argv[1], []
    for file in sorted(folder.glob("*.json")):
        data = json.loads(file.read_text())
        if "musicxml" not in data:
            continue
        for saved in sorted(folder.glob(f"readings/*-{data['request_id'][:12]}/*.musicxml")):
            step = saved.stem.split("-", 1)[1]
            if step in KEEP:
                jobs.append((file.stem, step, saved, data))
    with ProcessPoolExecutor(4) as pool:
        last = None
        for name, step, line in pool.map(one, jobs):
            if name != last:
                print(name)
            last = name
            print(f"   {step:22} {line}")
