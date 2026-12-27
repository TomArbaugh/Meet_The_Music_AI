"""Read test photos the way a visitor's upload is read, and keep everything needed to grade them.

    .venv/bin/python grading/run.py <name of the run> <photo or folder> [...]

Each photo goes through /api/analyze inside this process (no server needed). Results go to .data/grading/<run>/: one <photo>.json per photo,
logs/meetthemusic.jsonl, and readings/ with the files behind each step. Uses the settings in .env, so it calls Claude (well under a cent a page).
Two photos are read at once; the times are only comparable with runs made the same way.
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KINDS = {".heic", ".jpg", ".jpeg", ".png"}


def slug(path: Path) -> str:
    return path.stem.replace("'", "").replace(" ", "_")


def main() -> None:
    os.chdir(ROOT)
    out = ROOT / ".data" / "grading" / sys.argv[1]
    photos = [p for a in map(Path, sys.argv[2:]) for p in (sorted(a.iterdir()) if a.is_dir() else [a]) if p.suffix.lower() in KINDS]
    (out / "logs").mkdir(parents=True, exist_ok=True)
    os.environ |= {"MT_LOG_DIR": str(out / "logs"), "MT_EMBEDDINGS": "off", "MT_VISITOR_MAX_SONGS": "0", "MT_VISITOR_MAX_USD": "0"}
    sys.path.insert(0, str(ROOT))
    from fastapi.testclient import TestClient

    from meetthemusic.main import app

    client = TestClient(app, raise_server_exceptions=False)
    client.__enter__()  # one event loop for every photo, as on a real server: without it the connection to Claude can drop or hang

    def read(photo: Path) -> str:
        started = time.time()
        r = client.post("/api/analyze", data={"stream": "true"}, files={"image": (photo.name, photo.read_bytes(), "image/heic" if photo.suffix.lower() == ".heic" else None)})
        body = json.loads(r.text.strip().splitlines()[-1])  # as the page asks for it: progress lines, then the answer, within three minutes
        turned_down = "reading" in body  # under 90 in some category: the reading comes along with the refusal, and is graded all the same
        body = body.get("result") or body.get("reading") or body
        body.pop("preview_jpeg", None)
        body["grading"] = {"photo": photo.name, "status": r.status_code, "turned_down": turned_down, "seconds": round(time.time() - started, 1)}
        (out / f"{slug(photo)}.json").write_text(json.dumps(body), encoding="utf-8")
        a = body.get("analysis", {})
        return f"DONE {slug(photo)}: {r.status_code} in {body['grading']['seconds']} s, {a.get('measures')} bars, {a.get('notes')} notes, {a.get('key_signature')}, {a.get('time_signatures')}, {len(a.get('chords', []))} chords {body.get('error', '')}{'TURNED DOWN: ' + ', '.join(w['category'] + ' ' + str(w['score']) for w in a['turned_down']) if turned_down else ''}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        for line in pool.map(read, photos):
            print(line, flush=True)
    client.__exit__(None, None, None)


if __name__ == "__main__":
    main()
