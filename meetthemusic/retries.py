"""How many times one photo may be read again: 10 for each part of the music, 30 for the photo.

A row whose bars don't add up is shown to the note reader again a few ways, and so is a short bar. Each of those re-reads is a retry, and a
page with many bad bars could otherwise be read again 60 times, which took minutes. The parts are the pieces a page is cut into: the
"piano", the "solo" and the single "line" of a one-staff page. Each has its own 10 (config max_retries) for the whole song, however many rows
it has, so a hard piano can't leave the solo with none. All parts together never get more than 30 (config max_retries_total). First
readings are never limited. No retry starts when the time for the photo is nearly up.

Like progress.py, the allowance lives in a ContextVar, not in a module-level counter: two photos read at the same time in one process
each have their own. Without an allowance begun (unit tests, scripts that call the systems directly) nothing is limited.
"""
from __future__ import annotations

import math
import threading
from contextvars import ContextVar

from . import progress
from .logging_setup import log_event

PARTS = 3  # the most parts whose full allowance the total covers, unless a total is given
TIME_FOR_A_RETRY_S = 25.0  # less than this left of the photo's time: what has been read is kept, nothing more is read again


class Allowance:
    def __init__(self, limit: int, total: int | None = None) -> None:
        self.limit = limit
        self.total = limit * PARTS if total is None else total
        self.used: dict[str, int] = {}
        self.reported: set[str] = set()  # the "used up" line is written once for each part
        self._lock = threading.Lock()  # the note reader runs in threads

    def _left(self, part: str) -> int:
        return max(0, min(self.limit - self.used.get(part, 0), self.total - sum(self.used.values())))

    def take(self, n: int, part: str) -> int:
        """Grants up to n retries to a part and returns how many were granted."""
        with self._lock:
            granted = max(0, min(n, self._left(part)))
            self.used[part] = self.used.get(part, 0) + granted
            return granted

    def left(self, part: str) -> int:
        with self._lock:
            return self._left(part)


_allowance: ContextVar[Allowance | None] = ContextVar("retries", default=None)


def begin(limit: int, total: int | None = None) -> Allowance:
    """Starts the allowance for the photo being read in this context: `limit` for each part, `total` for all of them."""
    now = Allowance(limit, total)
    _allowance.set(now)
    return now


def end() -> None:
    """Forgets the allowance: back to no limit in this context (used by the tests, so one test's allowance cannot leak into the next)."""
    _allowance.set(None)


def take(n: int = 1, part: str = "line") -> int:
    """How many of n wanted retries may be made for this part. Without an allowance, all of them."""
    if progress.time_left() < TIME_FOR_A_RETRY_S:
        log_event("retries_stopped_by_time", part=part, wanted=n, seconds_left=round(progress.time_left(), 1))
        return 0
    now = _allowance.get()
    if now is None:
        return n
    granted = now.take(n, part)
    if n > 0 and granted == 0:
        _used_up(now, part)
    return granted


def left(part: str = "line") -> float:
    """Retries still allowed for this part; infinite without an allowance."""
    now = _allowance.get()
    return math.inf if now is None else now.left(part)


def ran_out(part: str = "line") -> bool:
    """True when the allowance is begun and used up for this part. Logs the "used up" line the first time."""
    now = _allowance.get()
    if now is None or now.left(part) > 0:
        return False
    _used_up(now, part)
    return True


def _used_up(now: Allowance, part: str) -> None:
    with now._lock:
        if part in now.reported:
            return
        now.reported.add(part)
    log_event("retries_used_up", part=part, limit=now.limit, used=dict(now.used), total=now.total)
