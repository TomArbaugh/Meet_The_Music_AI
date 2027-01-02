"""How far a photo's reading is: how long it is likely to take, and whether the person has stopped it.

The page is told every few seconds (main.py, _with_progress). Those notes also keep the connection open: CloudFront gives up after 60 seconds
without a word from the app, however long the whole answer takes.

The guesses come from two graded runs of 14 photos (December 2026): 24 to 214 seconds, half of them over a minute.
"""
from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from .config import get_settings
from .logging_setup import log_event
from .tracing import step

LONG_S = 60.0  # the page says a reading takes up to a minute; more than this is worth telling
PAGE_READ_BY_S = 28.0  # a page Claude is still reading by now is a crowded one
LOOK_EVERY_S = 0.25  # how often a running note reader is checked for a stop


class Stopped(Exception):
    """The person stopped the reading."""


class Progress:
    def __init__(self, limit: float | None = None) -> None:
        self.limit = limit  # the most seconds the reading may take
        self.keep_back = 0.0  # of those, what the note reader may not use up: a second reading must not cost the person the first
        self.started = time.monotonic()
        self.page_read = False  # Claude is done with the page
        self.reread = False  # some of the page has to be read again, or piece by piece: the slow kind of reading
        self.ready_at: float | None = None
        self._stop = threading.Event()  # the note reader runs in threads, which can't be cancelled

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def state(self) -> dict[str, Any]:
        now = time.monotonic()
        longer = (now - self.started >= LONG_S or (not self.page_read and now - self.started >= PAGE_READ_BY_S)
                  or (self.ready_at is not None and self.ready_at - self.started > LONG_S))
        return {"elapsed": round(now - self.started, 1), "longer": longer, "reread": self.reread}


_progress: ContextVar[Progress | None] = ContextVar("progress", default=None)


def begin(limit: float | None = None) -> Progress:
    now = Progress(limit)
    _progress.set(now)
    return now


def time_left() -> float:
    """Seconds the note reader may still use; infinite when the reading has no limit."""
    now = _progress.get()
    if now is None or now.limit is None:
        return float("inf")
    return now.limit - now.keep_back - (time.monotonic() - now.started)


def until_the_end() -> float:
    """Seconds until the reading is stopped, the part kept back included; infinite when it has no limit."""
    now = _progress.get()
    return float("inf") if now is None or now.limit is None else now.limit - (time.monotonic() - now.started)


def keep_back(seconds: float) -> None:
    """From here on the note reader stops this many seconds before the time is up, so what has been read already can still be finished and shown."""
    if now := _progress.get():
        now.keep_back = seconds


def page_read() -> None:
    if now := _progress.get():
        now.page_read = True


def expect(seconds: float, reread: bool = False) -> None:
    """The reading should be ready in about this many seconds."""
    if now := _progress.get():
        now.ready_at = time.monotonic() + seconds
        now.reread = now.reread or reread


_free = threading.Condition()
_running = 0  # note readers running now, for every photo this process is reading


@contextmanager
def _turn(command: list[str], now: Progress | None) -> Iterator[None]:
    """Waits until fewer than `readers_at_once` note readers are running (config.py). The wait ends when the person stops the reading, or its time is up."""
    global _running
    most = get_settings().readers_at_once
    asked = time.monotonic()
    with _free:
        while most and _running >= most:
            if now is not None and now.stopped:
                raise Stopped
            if now is not None and now.keep_back and time_left() <= 0:
                raise subprocess.TimeoutExpired(command, 0)
            _free.wait(LOOK_EVERY_S)
        _running += 1
    began = time.monotonic()
    try:
        yield
    finally:
        with _free:
            _running -= 1
            _free.notify()
        if most:
            log_event("reader_turn", waited_ms=round((began - asked) * 1000), ran_ms=round((time.monotonic() - began) * 1000))


def run(command: list[str], timeout: float, **kwargs: Any) -> subprocess.CompletedProcess:
    """subprocess.run with its output kept as text, except that it waits its turn (_turn) and ends at once when the person stops the reading.
    The wait doesn't count against `timeout`."""
    now = _progress.get()
    with _turn(command, now), step("note reader", "TOOL"):
        return _run(command, timeout, now, **kwargs)


def _run(command: list[str], timeout: float, now: Progress | None, **kwargs: Any) -> subprocess.CompletedProcess:
    if now is None:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, **kwargs)
    if now.stopped:
        raise Stopped
    timeout = min(timeout, max(time_left(), 0.0)) if now.keep_back else timeout
    ends = time.monotonic() + timeout
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kwargs) as proc:
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=LOOK_EVERY_S)
                    return subprocess.CompletedProcess(command, proc.returncode, out, err)
                except subprocess.TimeoutExpired:
                    if now.stopped:
                        raise Stopped from None
                    if time.monotonic() >= ends:
                        raise subprocess.TimeoutExpired(command, timeout) from None
        finally:
            if proc.poll() is None:
                proc.kill()
