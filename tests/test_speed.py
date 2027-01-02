"""A photo isn't read on a slow server if there is another (meetthemusic/speed.py)."""
import json
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meetthemusic import main, serve, speed

ROOT = Path(__file__).resolve().parent.parent
NO_PICTURE = {"image": ("x.jpg", b"not an image" * 20, "image/jpeg")}


@pytest.fixture(autouse=True)
def server(monkeypatch, tmp_path):
    """A server that was never measured, with an app that has read nothing."""
    monkeypatch.setattr(speed, "name", lambda: "aaaaaaaaaaaa")
    monkeypatch.setattr(speed, "_note", lambda: tmp_path / "speed")
    monkeypatch.setattr(serve, "_used", False)
    monkeypatch.setattr(main.settings, "slow_server_ms", 68)
    monkeypatch.setattr(main, "HOLD_S", 0.1)
    monkeypatch.setattr(main, "HOLD_LINE_S", 0.04)


def takes(monkeypatch, ms):
    calls = []
    monkeypatch.setattr(speed, "measure", lambda: calls.append(1) or ms)
    return calls


def test_the_work_is_a_real_search_for_staves():
    assert len(speed.find_page(speed._page()).staves) == 8 and speed.measure() > 0


def test_off_unless_it_is_set(monkeypatch):
    calls = takes(monkeypatch, 9999)
    assert not speed.is_slow(0) and not calls
    assert type(main.settings).model_fields["slow_server_ms"].default == 0
    assert re.search(r'MT_SLOW_SERVER_MS: "68"', (ROOT / "deploy" / "template.yaml").read_text())


@pytest.mark.parametrize("ms, slow", [(58, False), (82, True)])
def test_a_measurement_is_kept_for_a_while(monkeypatch, ms, slow):
    calls = takes(monkeypatch, ms)
    assert [speed.is_slow(68), speed.is_slow(68)] == [slow, slow] and len(calls) == 1
    old = time.time() - speed.GOOD_FOR_S - 1
    os.utime(speed._note(), (old, old))
    assert speed.is_slow(68) is slow and len(calls) == 2


def test_a_broken_note_is_measured_again(monkeypatch):
    speed._note().write_text("?")
    assert takes(monkeypatch, 40) is not None and speed.is_slow(68) is False


def test_a_slow_server_keeps_busy_and_is_not_made_fresh(monkeypatch):
    takes(monkeypatch, 82)
    monkeypatch.setattr(serve, "renew_if_used", lambda: pytest.fail("restarted"))
    r = TestClient(main.app).post("/api/fresh", json={})
    assert r.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in r.text.splitlines()]
    assert len(lines) >= 2 and all(line == {"held": "slow"} for line in lines)


@pytest.mark.parametrize("ms, body", [(40, {}), (82, {"any_server": True})])
def test_a_normal_server_or_the_last_one_answers_at_once(monkeypatch, ms, body):
    takes(monkeypatch, ms)
    assert TestClient(main.app).post("/api/fresh", json=body).json() == {"replaced": False}


@pytest.mark.parametrize("any_server, code", [("false", "SLOW_SERVER"), ("true", "INVALID_IMAGE"), (None, "INVALID_IMAGE")])
def test_a_photo_that_reaches_a_slow_server_is_sent_back(monkeypatch, any_server, code):
    takes(monkeypatch, 82)
    r = TestClient(main.app).post("/api/analyze", files=NO_PICTURE, data={"any_server": any_server} if any_server else {})
    assert r.json()["error"]["code"] == code  # a page that doesn't know how to move on gets its photo read


def test_a_server_that_tried_the_photo_passes_it_on(monkeypatch):
    takes(monkeypatch, 40)
    client, tried = TestClient(main.app), "bbbbbbbbbbbb,aaaaaaaaaaaa"
    assert json.loads(client.post("/api/fresh", json={"tried": tried}).text.splitlines()[0]) == {"held": "tried"}
    assert client.post("/api/fresh", json={"tried": "bbbbbbbbbbbb"}).json() == {"replaced": False}
    assert client.post("/api/fresh", json={"tried": tried, "any_server": True}).json() == {"replaced": False}
    sent = lambda names: client.post("/api/analyze", files=NO_PICTURE, data={"any_server": "false", "tried": names}).json()["error"]["code"]
    assert sent(tried) == "SLOW_SERVER" and sent("bbbbbbbbbbbb") == "INVALID_IMAGE"
    assert client.post("/api/fresh", json={"tried": "x; rm"}).status_code == 400


def test_a_server_keeps_its_name(monkeypatch, tmp_path):
    monkeypatch.undo()
    monkeypatch.setattr(speed.tempfile, "gettempdir", lambda: str(tmp_path))
    speed.name.cache_clear()
    first = speed.name()
    speed.name.cache_clear()  # as after a fresh start
    assert speed.name() == first and re.fullmatch(main.SERVER_NAMES, first)
    speed.name.cache_clear()
