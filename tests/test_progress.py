"""A long reading: the notes sent while it runs, what the page is told, and stopping it."""
import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meetthemusic import main, progress
from meetthemusic.errors import AppError, ErrorCode

from .helpers import png_bytes, staff_image


@pytest.fixture
def reading():
    """A reading under way, forgotten again after the test."""
    token = progress._progress.set(None)
    yield progress.begin()
    progress._progress.reset(token)


def test_a_reading_with_nothing_to_read_again_is_not_called_long(reading):
    progress.page_read()
    progress.expect(25)
    assert reading.state()["longer"] is False and reading.state()["reread"] is False


def test_a_reading_that_will_pass_a_minute_is_called_long_before_it_does(reading):
    progress.page_read()
    reading.started -= 40
    progress.expect(10)
    assert reading.state()["longer"] is False
    progress.expect(25)
    assert reading.state()["longer"] is True and reading.state()["reread"] is False


def test_a_page_claude_is_still_reading_at_30_seconds_is_a_long_one(reading):
    reading.started -= 20
    assert reading.state()["longer"] is False
    reading.started -= 10
    assert reading.state()["longer"] is True


def test_reading_again_is_remembered_to_the_end(reading):
    progress.expect(60, reread=True)
    progress.expect(5)
    assert reading.state()["reread"] is True


def test_without_a_reading_to_follow_nothing_happens():
    progress.page_read(), progress.expect(5)
    assert progress.run([sys.executable, "-c", "print(1)"], timeout=20).stdout == "1\n"


def test_a_program_gives_its_output_and_keeps_its_time_limit(reading):
    done = progress.run([sys.executable, "-c", "import sys; print('x' * 300000); print('no', file=sys.stderr); sys.exit(3)"], timeout=20)
    assert (len(done.stdout), done.stderr, done.returncode) == (300001, "no\n", 3)
    with pytest.raises(subprocess.TimeoutExpired):
        progress.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)


def test_a_stop_ends_a_running_program_and_starts_no_more(reading):
    threading.Timer(0.5, reading.stop).start()
    started = time.monotonic()
    with pytest.raises(progress.Stopped):
        progress.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=60)
    assert time.monotonic() - started < 5
    with pytest.raises(progress.Stopped):
        progress.run(["not-a-program"], timeout=60)


def _post(monkeypatch, read, **data):
    monkeypatch.setattr(main, "_read_photo", read)
    monkeypatch.setattr(main, "PROGRESS_EVERY_S", 0.05)
    return TestClient(main.app).post("/api/analyze", files={"image": ("p.png", png_bytes(staff_image()), "image/png")}, data={"stream": "true", **data})


def _lines(r):
    return [json.loads(line) for line in r.text.splitlines()]


def test_the_page_hears_from_the_server_until_the_result(monkeypatch):
    song = TestClient(main.app).get("/api/stock/frere-jacques").json()

    async def read(data, anyway):
        await asyncio.sleep(0.3)
        return main.AnalyzeResponse(**song)

    r = _post(monkeypatch, read)
    got = _lines(r)
    assert r.status_code == 200 and len(got) >= 4 and all(set(g) == {"progress"} for g in got[:-1])
    assert set(got[0]["progress"]) == {"elapsed", "longer", "reread", "left"} and got[0]["progress"]["left"] == pytest.approx(180, abs=1) and got[-1]["result"]["musicxml"] == song["musicxml"]


def test_a_problem_found_while_reading_is_the_last_line(monkeypatch):
    async def retake(data, anyway):
        raise AppError(ErrorCode.RETAKE_PHOTO, "Too blurry.")

    async def broken(data, anyway):
        raise ValueError("secret detail")

    assert _lines(_post(monkeypatch, retake))[-1]["error"]["code"] == "RETAKE_PHOTO"
    r = _post(monkeypatch, broken)
    assert _lines(r)[-1]["error"]["code"] == "INTERNAL" and "secret detail" not in r.text


def test_a_file_that_is_refused_outright_keeps_its_status(monkeypatch):
    r = TestClient(main.app).post("/api/analyze", files={"image": ("a.pdf", b"%PDF-1.7", "application/pdf")}, data={"stream": "true"})
    assert r.status_code >= 400 and r.json()["error"]["code"]


def test_a_reading_is_stopped_when_the_person_goes_away():
    async def go():
        ended = []

        async def read():
            try:
                await asyncio.sleep(30)
            finally:
                ended.append(True)

        now = progress.Progress()
        notes = main._with_progress(read(), now)
        await anext(notes)
        await asyncio.sleep(0)
        await notes.aclose()
        await asyncio.sleep(0.05)
        return now.stopped, ended, len(main._stopping)

    assert asyncio.run(go()) == (True, [True], 0)


def test_a_reading_that_is_not_done_in_three_minutes_asks_for_a_better_picture(monkeypatch):
    assert main.LONGEST_READING_S == 180
    ended = []

    async def slow(data, anyway):
        try:
            await asyncio.sleep(30)
        finally:
            ended.append(True)

    monkeypatch.setattr(main, "LONGEST_READING_S", 0.3)
    got = _lines(_post(monkeypatch, slow))
    assert got[-1]["error"]["code"] == "OMR_TIMEOUT" and "better picture" in got[-1]["error"]["message"] and ended == [True]


# --- one note reader at a time (the Lambda's memory holds no more) ---

SLEEP = [sys.executable, "-c", "import time; time.sleep(0.3)"]


@pytest.fixture
def one_at_a_time(monkeypatch):
    monkeypatch.setattr(progress, "get_settings", lambda: main.settings.model_copy(update={"readers_at_once": 1}))


def _most_at_once(monkeypatch, jobs: int = 4) -> int:
    """Runs a few programs from as many threads and returns the most that were running together."""
    real, lock, now, most = progress._run, threading.Lock(), [0], [0]

    def counted(*args, **kwargs):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        try:
            return real(*args, **kwargs)
        finally:
            with lock:
                now[0] -= 1

    monkeypatch.setattr(progress, "_run", counted)
    threads = [threading.Thread(target=progress.run, args=(SLEEP, 20)) for _ in range(jobs)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    return most[0]


def test_note_readers_wait_their_turn(monkeypatch, one_at_a_time):
    assert _most_at_once(monkeypatch) == 1
    assert progress._running == 0


def test_without_a_cap_note_readers_run_together(monkeypatch):
    monkeypatch.setattr(progress, "get_settings", lambda: main.settings.model_copy(update={"readers_at_once": 0}))
    assert _most_at_once(monkeypatch) > 1


def test_a_reader_that_fails_gives_up_its_turn(one_at_a_time):
    with pytest.raises(FileNotFoundError):
        progress.run(["/no/such/program"], timeout=5)
    with pytest.raises(subprocess.TimeoutExpired):
        progress.run([sys.executable, "-c", "import time; time.sleep(20)"], timeout=0.2)
    assert progress._running == 0


def test_waiting_for_a_turn_ends_when_the_reading_is_stopped_or_out_of_time(reading, monkeypatch, one_at_a_time):
    monkeypatch.setattr(progress, "_running", 1)  # another reader has the turn, and keeps it
    threading.Timer(0.2, reading.stop).start()
    with pytest.raises(progress.Stopped):
        progress.run(SLEEP, timeout=20)
    reading._stop.clear()
    reading.limit, reading.keep_back = 10, 5
    reading.started -= 6
    with pytest.raises(subprocess.TimeoutExpired):
        progress.run(SLEEP, timeout=20)
    assert progress._running == 1  # neither took a turn


def test_the_lambda_runs_one_reader_in_the_memory_a_new_account_may_use():
    template = (Path(__file__).parent.parent / "deploy" / "template.yaml").read_text()
    assert "MemorySize: 3008 " in template and 'MT_READERS_AT_ONCE: "1"' in template
