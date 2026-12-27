"""Where to cut between two staves, drawn from the ink on the page instead of a fixed distance.

High notes of one staff and low notes of the one above it reach into the same gap, at different heights along the line. A straight cut has to
slice some of them. So the cut is a path: from the left side of the page to the right it goes where there is the least ink, under the
lowest notes of the upper staff and over the highest notes of the lower one, and it never goes through a staff.

  path_between(page, upper, lower)   the path between two staves: its y at every x
  strip(page, over, under)           the picture between two paths: as tall as its highest and lowest notes need, and what belongs to a
                                     neighbour (on the far side of a path) painted over with paper
"""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from . import pagecheck

Line = tuple[float, float]  # a staff line, slanted: its y at the left and at the right side of the page
THROUGH_INK, THROUGH_STAFF, OFF_CENTRE = 4.0, 12.0, 0.02  # a stem is only two pixels wide: cutting it must cost more than going round its note
STEEPEST = 2  # how many pixels the path may climb or fall from one column to the next


def _across(line: Line, width: int) -> np.ndarray:
    return np.linspace(line[0], line[1], width)


class Ink:
    """The page's ink and its staves, worked out once for all cuts."""

    def __init__(self, page: Image.Image, unit: float):
        self.gray = np.asarray(page.convert("L"))
        self.ink = pagecheck.ink_of(self.gray)
        self.unit = unit
        lines = np.zeros_like(self.ink)
        for space in {max(5, round(unit)), max(5, round(0.75 * unit))}:  # a solo line above a piano is often printed smaller
            lines |= pagecheck.staff_lines(self.ink, space)
        tall = max(3, int(1.3 * unit))
        closed = cv2.morphologyEx(lines, cv2.MORPH_CLOSE, np.ones((tall, int(1.5 * unit)), np.uint8))
        self.staff = cv2.morphologyEx(closed, cv2.MORPH_OPEN, np.ones((int(2.0 * unit), int(2 * unit)), np.uint8))  # solid where a staff is


def staff_between(ink: Ink, top: Line, bottom: Line, left: float = 0, right: float | None = None) -> tuple[Line, Line] | None:
    """The staff that lies between two lines, as (its top line, its bottom line), or None. The note reader often misses a small solo staff.
    `left` and `right`: where the staff under it begins and ends, so the edge of the paper isn't taken for one."""
    height, width = ink.staff.shape
    a, b = _across(top, width), _across(bottom, width)
    seen: list[tuple[int, float, float]] = []
    columns = range(max(int(left), 0), int(min(right or width, width)), 8)
    for x in columns:
        lo, hi = int(max(a[x], 0)), int(min(b[x], height))
        rows = np.flatnonzero(ink.staff[lo:hi, x]) if hi > lo else []
        if len(rows) == 0:
            continue
        runs = np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1)
        run = next((r for r in reversed(runs) if len(r) >= 2.0 * ink.unit), None)  # the one nearest the staff below
        if run is not None:
            seen.append((x, lo + float(run[0]), lo + float(run[-1])))
    if len(seen) < 0.5 * len(columns):
        return None
    xs, tops, bottoms = map(np.array, zip(*seen))

    def fit(ys: np.ndarray) -> Line:
        keep = np.ones(len(xs), bool)
        for _ in range(4):  # beams and notes that touch the staff pull a few columns away: they are left out
            slope, start = np.polyfit(xs[keep], ys[keep], 1)
            off = np.abs(ys - (slope * xs + start))
            keep = off <= max(2.0, 2 * np.median(off[keep]))
        return float(start), float(start + slope * (width - 1))

    return fit(tops), fit(bottoms)


def path_between(ink: Ink, upper: Line, lower: Line) -> np.ndarray:
    """The path with the least ink on it between the bottom line of one staff (`upper`) and the top line of the next (`lower`)."""
    height, width = ink.ink.shape
    a, b = _across(upper, width), _across(lower, width)
    top, bottom = int(max(min(a.min(), b.min()) - 2, 0)), int(min(max(a.max(), b.max()) + 2, height))
    rows = np.arange(top, bottom)[:, None]
    cost = THROUGH_INK * ink.ink[top:bottom].astype(np.float32) + THROUGH_STAFF * ink.staff[top:bottom]
    middle = (a + b) / 2
    cost += OFF_CENTRE * np.abs(rows - middle) / np.maximum((b - a) / 2, 1)
    cost[(rows < a) | (rows > b)] += 200.0  # outside the gap
    best, came = cost[:, 0].copy(), np.zeros(cost.shape, np.int8)
    moves = range(-STEEPEST, STEEPEST + 1)
    for x in range(1, width):
        options = np.stack([_shift(best, d) + 0.05 * abs(d) for d in moves])
        came[:, x] = options.argmin(axis=0)
        best = options.min(axis=0) + cost[:, x]
    y = int(best.argmin())
    path = np.empty(width, int)
    for x in range(width - 1, -1, -1):
        path[x] = y
        y = y + int(came[y, x]) - STEEPEST if x else y
    return path + top


def _shift(row: np.ndarray, d: int) -> np.ndarray:
    """row[y + d], with the ends out of reach."""
    out = np.full_like(row, 1e6)
    if d > 0:
        out[:-d] = row[d:]
    elif d < 0:
        out[-d:] = row[:d]
    else:
        out[:] = row
    return out


def crossed(ink: Ink, path: np.ndarray) -> float:
    """The share of the path that goes through ink: 0 is a clean cut."""
    return round(float(ink.ink[np.clip(path, 0, ink.ink.shape[0] - 1), np.arange(len(path))].mean()), 3)


def strip(page: Image.Image, over: np.ndarray, under: np.ndarray, slant: Line) -> tuple[Image.Image, int]:
    """(the picture between the paths `over` and `under`, the y of its top). `slant` is a line of the staff: the picture is sheared so that
    it is level. What lies beyond a path is painted with the paper's own colour, so no hard edge is left for the note reader to see."""
    rgb = np.asarray(page.convert("RGB")).copy()
    height, width = rgb.shape[:2]
    top, bottom = int(max(over.min(), 0)), int(min(under.max(), height))
    part = rgb[top:bottom]
    k = 31
    small = cv2.resize(part, (max(1, width // 4), max(1, (bottom - top) // 4)), interpolation=cv2.INTER_AREA)
    paper = cv2.resize(cv2.medianBlur(cv2.morphologyEx(small, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8)), k), (width, bottom - top))
    rows = np.arange(top, bottom)[:, None]
    beyond = (rows < over) | (rows > under)
    part[beyond] = paper[beyond]
    drop = _across(slant, width) - slant[0]
    lift = np.round(drop - drop.max()).astype(int)  # how far each column moves down, 0 or less
    level = np.empty((part.shape[0] + int(-lift.min()), width, 3), np.uint8)
    for x in range(width):
        d = -lift[x]
        level[:, x] = part[np.clip(np.arange(level.shape[0]) - d, 0, part.shape[0] - 1), x]
    return Image.fromarray(level), top
