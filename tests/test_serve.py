"""The fresh start before every photo (meetthemusic/serve.py)."""
import http.client
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from meetthemusic import main, serve

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def unused(monkeypatch):
    monkeypatch.setattr(serve, "_used", False)


def test_the_image_starts_it():
    assert 'CMD ["python", "-m", "meetthemusic.serve"]' in (ROOT / "Dockerfile").read_text()


def test_a_fresh_app_is_left_alone(monkeypatch):
    monkeypatch.setenv(serve.LINK, "999")  # would fail if it were used
    assert serve.renew_if_used() is None


def test_left_alone_when_started_another_way(monkeypatch):
    monkeypatch.delenv(serve.LINK, raising=False)
    serve.used()
    assert serve.renew_if_used() is None


@pytest.mark.parametrize("outcome, status, code", [("ready", 503, "FRESH_START"), ("failed", 400, "INVALID_IMAGE")])
def test_a_photo_is_not_read_by_a_used_app(monkeypatch, outcome, status, code):
    monkeypatch.setattr(serve, "renew_if_used", lambda: outcome)
    r = TestClient(main.app).post("/api/analyze", files={"image": ("x.jpg", b"not an image" * 20, "image/jpeg")})
    assert (r.status_code, r.json()["error"]["code"]) == (status, code)  # if no new app will start, the photo is read all the same


def test_the_page_asks_first():
    page = (ROOT / "web" / "app.js").read_text()
    assert page.index('post("/api/fresh"') < page.index('post("/api/analyze"')


def _children(pid):
    return subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()


PHOTO = b'--x\r\nContent-Disposition: form-data; name="image"; filename="a.jpg"\r\nContent-Type: image/jpeg\r\n\r\nno picture\r\n--x--\r\n'


def _ask(port, path, body=None, kind="application/json"):
    try:
        return urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers={"content-type": kind}), timeout=60).status
    except urllib.error.HTTPError as err:
        return err.code


def test_a_used_app_is_replaced_and_an_unused_one_is_not(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "PORT": str(port), "MT_ENV": "development", "MT_LLM_PROVIDER": "none", "MT_EMBEDDINGS": "off",
           "MT_LOG_DIR": str(tmp_path)}
    keeper = subprocess.Popen([sys.executable, "-m", "meetthemusic.serve"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        assert _ask(port, "/api/health") == 200  # waits in line until the app is up
        kept = http.client.HTTPConnection("127.0.0.1", port, timeout=60)  # as Lambda's adapter asks: it would use its connection again
        kept.request("GET", "/api/health")
        assert kept.getresponse().getheader("connection") == "close"
        first = _children(keeper.pid)
        assert _ask(port, "/api/fresh", b"{}") == 200 and _children(keeper.pid) == first
        assert _ask(port, "/api/analyze", PHOTO, "multipart/form-data; boundary=x") == 400  # not a picture, but it was given one
        assert _ask(port, "/api/health?load=1") == 200 and _children(keeper.pid) == first  # only a new photo does this
        assert _ask(port, "/api/fresh", b"{}") == 200
        for _ in range(10):  # asked at once, while the old one ends
            assert _ask(port, "/api/health") == 200
        for _ in range(50):
            second = _children(keeper.pid)
            if len(second) == 1:
                break
            time.sleep(0.1)
        assert len(second) == 1 and second != first
        for _ in range(4):  # a photo sent the moment the page hears of the fresh start must reach the new app: the old one would be cut off while it read
            assert _ask(port, "/api/analyze", PHOTO, "multipart/form-data; boundary=x") == 400
            assert _ask(port, "/api/fresh", b"{}") == 200
        assert _ask(port, "/api/analyze", PHOTO, "multipart/form-data; boundary=x") == 400
        for _ in range(100):
            second = _children(keeper.pid)
            if len(second) == 1:
                break
            time.sleep(0.1)
        os.kill(int(second[0]), 9)
        assert keeper.wait(10) != 0  # a crash still ends the whole thing, so Lambda starts over
    finally:
        keeper.terminate()
        keeper.wait(15)
