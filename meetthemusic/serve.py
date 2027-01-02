"""Runs the live site, and gives every photo a fresh app to be read in.

    python -m meetthemusic.serve

Lambda keeps one copy of the app running for hours, because a visit every 5 minutes keeps it awake (deploy/template.yaml), and a copy holds on to what
it read: words found on pages, and memory it is done with. So before a photo is sent, the page asks for a fresh start (POST /api/fresh). If the app has
read a photo, it is replaced by a new process and ends, with everything it held. An app that has read none is fresh already and is left alone.

This small program stays. It owns the port and hands it to the app, so the new one is ready before the old one stops: nobody is turned away. It has to
be done during a request, and before that is answered, because Lambda stops everything between requests.
"""
from __future__ import annotations

import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any

START_S = 45.0  # the longest a new app may take to be ready: under CloudFront's 60
STOP_S = 10.0  # the longest the old one may take to end
LINK = "MT_SERVE_LINK"  # the number of the open file the app and this program talk through

_one = threading.Lock()
_server: Any = None  # the web server this app runs in, when this program started it
_used = False  # whether this app has been given a photo


# --- In the app -------------------------------------------------------------------------------------------------------------------------------

def used() -> None:
    """Called when a photo is about to be read."""
    global _used
    _used = True


def renew_if_used() -> str | None:
    """Has a new app take over if this one has read a photo. Returns "ready" (this app is now ending), "failed" (it goes on), or None (it is fresh, or was
    not started by this program)."""
    if not _used or LINK not in os.environ or not _one.acquire(blocking=False):
        return None
    try:
        return _renew()
    finally:
        _one.release()


def stop_listening() -> None:
    """Called on the server's own loop when a new app is ready, before the page is told. Ending takes a moment, and a photo that came in meanwhile was
    taken by this app and cut off STOP_S later. What is waiting in line goes to the new app, which listens on the same port."""
    for listener in getattr(_server, "servers", ()):
        listener.close()


def _renew() -> str:
    with socket.socket(fileno=os.dup(int(os.environ[LINK]))) as link:
        link.settimeout(START_S + 10)
        try:
            link.sendall(b"n")
            answer = link.recv(1)
        except OSError:
            return "failed"
    if answer != b"r":
        return "failed"
    os.kill(os.getpid(), signal.SIGTERM)  # takes no new requests, and ends when those it has are answered
    return "ready"


def _app(port: int) -> None:
    import uvicorn

    from meetthemusic import serve  # the copy of this module that the app uses: this one is "__main__"

    # A connection for every request. Lambda's adapter would keep one to use again, and after a fresh start it leads to an app that is gone: the photo sent
    # next was lost that way.
    server = uvicorn.Server(uvicorn.Config("meetthemusic.main:app", access_log=False, timeout_graceful_shutdown=int(STOP_S), headers=[("connection", "close")]))

    serve._server = server

    def tell() -> None:
        while not server.started:
            time.sleep(0.05)
        os.write(int(os.environ[LINK]), b"r")

    threading.Thread(target=tell, daemon=True).start()
    server.run(sockets=[socket.socket(fileno=port)])


# --- The program that stays ------------------------------------------------------------------------------------------------------------------

def _start(port: socket.socket) -> tuple[subprocess.Popen, socket.socket]:
    ours, theirs = socket.socketpair()
    with theirs:
        app = subprocess.Popen([sys.executable, "-m", "meetthemusic.serve", str(port.fileno())], pass_fds=(port.fileno(), theirs.fileno()),
                               env={**os.environ, LINK: str(theirs.fileno())})
    return app, ours


def _says(link: socket.socket, seconds: float) -> bytes:
    """One letter from an app. Empty if it ended or said nothing in time."""
    return link.recv(1) if select.select([link], [], [], seconds)[0] else b""


def _end(app: subprocess.Popen, seconds: float) -> None:
    try:
        app.wait(seconds)
    except subprocess.TimeoutExpired:
        app.kill()
        app.wait()


def main(host: str = "0.0.0.0", number: int = 8080) -> int:
    port = socket.create_server((host, number), backlog=2048)
    app, link = _start(port)

    def stop(*_: Any) -> None:
        app.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    while True:
        said = _says(link, 3600)
        if said == b"n":
            fresh, its_link = _start(port)
            if _says(its_link, START_S) != b"r":
                fresh.kill()
                fresh.wait()
                its_link.close()
                link.sendall(b"f")
                continue
            old, old_link, app, link = app, link, fresh, its_link
            old_link.sendall(b"r")
            _end(old, STOP_S + 5)
            old_link.close()
        elif not said and (app.poll() is not None or select.select([link], [], [], 0)[0]):
            return app.wait()  # it crashed, or was told to stop: this ends too, as it would without this program


if __name__ == "__main__":
    if len(sys.argv) > 1:
        _app(int(sys.argv[1]))
    else:
        sys.exit(main(number=int(os.environ.get("PORT", 8080))))
