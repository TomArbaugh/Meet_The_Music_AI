"""Tells a slow server from a normal one before it is given a photo.

Lambda runs each copy of the app on a server of Amazon's choosing, and now and then one is much slower. On 1 January 2027 one took 1.7 times as long as the
others over every step, so Dragon 6 ran out of time there and was refused, while two others read it. The slow ones have an
older processor (0xd0c in the log, against 0xd40). Such a server stays slow, and restarting the app doesn't move it. So the page moves on instead: a slow
server says so and keeps busy, and Lambda has to give the photo to another (main.py, sendPhoto in app.js). A photo that is tried again moves on in the same
way from the servers that have tried it, which are known by a name.

The test is the app's own search for staves, on a small page drawn here: the same kind of work a photo needs, so it slows down with it.
"""
from __future__ import annotations

import os
import secrets
import tempfile
import time
from functools import lru_cache
from pathlib import Path

import numpy as np

from .logging_setup import log_event
from .pagecheck import find_page

ROUNDS = 3  # the fastest counts: something else may be running during one of them
GOOD_FOR_S = 600.0  # how long a measurement is believed


@lru_cache(maxsize=1)
def _page() -> np.ndarray:
    """Eight staves with notes on them, 900 by 1,200."""
    page = np.full((1200, 900), 205, np.uint8)
    for top in range(100, 1100, 125):
        for line in range(5):
            page[top + 8 * line:top + 8 * line + 2, 60:840] = 25
        for x in range(90, 820, 40):
            page[top + 17:top + 24, x:x + 10] = 20
            page[top - 8:top + 20, x + 9:x + 11] = 20
    return page


def measure() -> float:
    """How long the work takes here, in milliseconds."""
    times = []
    for _ in range(ROUNDS + 1):  # the first one only loads what the work needs
        start = time.perf_counter()
        find_page(_page())
        times.append((time.perf_counter() - start) * 1000)
    return min(times[1:])


def _note() -> Path:
    """Where the measurement is kept: on the server's own disk, so that it outlives a fresh start of the app (serve.py)."""
    return Path(tempfile.gettempdir()) / "mt-server-speed"


@lru_cache(maxsize=1)
def name() -> str:
    """This server's name: random, and kept on its disk, so that it is the same after a fresh start of the app."""
    path = Path(tempfile.gettempdir()) / "mt-server-name"
    try:
        if not path.exists():
            path.write_text(secrets.token_hex(6))
        return path.read_text()
    except OSError:
        return secrets.token_hex(6)


def _known() -> float | None:
    try:
        if 0 <= time.time() - _note().stat().st_mtime < GOOD_FOR_S:
            return float(_note().read_text())
    except (OSError, ValueError):
        pass
    return None


def _processor() -> str:
    """The processor's model number, for the log: servers of one kind may all be slow."""
    try:
        return next((line.split(":")[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("CPU part")), "")
    except OSError:
        return ""


def is_slow(limit_ms: float) -> bool:
    """Whether the work takes longer than `limit_ms` here. 0 turns the test off."""
    if limit_ms <= 0:
        return False
    took = _known()
    if took is None:
        start = time.perf_counter()
        took = measure()
        log_event("server_speed", work_ms=round(took, 1), limit_ms=limit_ms, slow=took > limit_ms, processor=_processor(), cpus=os.cpu_count(),
                  duration_ms=round((time.perf_counter() - start) * 1000))
        try:
            _note().write_text(str(took))
        except OSError:
            pass  # it is measured again next time
    return took > limit_ms
