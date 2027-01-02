"""The clef and key printed at the start of every staff, each read from a picture of its own.

  find, starts   every staff is found as five evenly spaced lines and its start cut out along the white between the staves, never through a staff
  look           homr's reader on each start as it is, and softly sharpened where that leaves it less than SURE of the clef (starts_reader.py)
  settle         a start homr is sure of keeps what homr read, clef and key. Where it isn't, Claude's answer about the clef (recheck.start_pictures) is
                 taken, with the key homr was surest of. Where Claude sees none either, nothing is known, and homr carries on with the line above.

What is settled is used while the notes are read (homr_run.py: MT_STARTS), so they are named under the right clef and key. Measured on 14 photos on
2027-01-01 (grading/left_side): homr alone had 75 of 82 clearly printed clefs and keys right and none wrong, with Claude 78.
"""
from __future__ import annotations

import json
import sys
import tempfile
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from subprocess import TimeoutExpired

import cv2
import numpy as np

from . import progress
from .logging_setup import log_event, timed

WINDOW, STEP = 48, 24


@dataclass
class Staff:
    x: np.ndarray       # middles of the windows, left to right
    top: np.ndarray     # the top line there
    space: np.ndarray   # between two lines there
    score: float = 0.0

    def line(self, x, k):
        """Height of line k (0 top, 4 bottom) at x; straight on beyond the ends."""
        y = self.top + k * self.space
        if len(self.x) < 2:
            return np.full_like(np.asarray(x, float), y[0])
        out = np.interp(x, self.x, y)
        n = min(6, len(self.x))
        a, b = np.polyfit(self.x[:n], y[:n], 1)
        return np.where(np.asarray(x) < self.x[0], a * np.asarray(x) + b, out)


def _thin_lines(gray):
    """How dark each point is next to what is right above and below it: staff lines stand out, beams, text and shadows don't."""
    g = cv2.GaussianBlur(gray, (0, 0), 0.8).astype(np.float32)
    even = 255 * g / np.maximum(cv2.GaussianBlur(cv2.dilate(gray, np.ones((25, 25), np.uint8)), (0, 0), 12).astype(np.float32), 60)
    closed = cv2.morphologyEx(even, cv2.MORPH_CLOSE, np.ones((9, 1), np.uint8))
    return np.clip(closed - even, 0, 90)


def _comb(profile, spaces):
    """(best score, its spacing) for a staff whose top line is at each height."""
    h = len(profile)
    best, which = np.full(h, -1e9), np.zeros(h)
    fine = np.arange(h)
    for s in spaces:
        at = lambda k: np.interp(fine + k * s, fine, profile, right=0)  # noqa: E731
        on, off = np.stack([at(k) for k in range(5)]), np.stack([at(k + .5) for k in range(-1, 5)])
        # the weakest lines count most: four strong lines and a gap are no staff; a sixth line means it starts one line off
        score = np.sort(on, 0)[:2].mean(0) + .5 * on.mean(0) - off.mean(0) - .5 * np.maximum(at(-1), at(5))
        better = score > best
        best[better], which[better] = score[better], s
    return best, which


def find(gray, spaces=None):
    h, w = gray.shape
    thin = _thin_lines(gray)
    spaces = np.arange(h / 300, h / 120, .5) if spaces is None else spaces
    spots = []
    for x0 in range(0, w - WINDOW, STEP):
        # a tilted staff blurs in the window's average, so the window is also tried sheared
        best = None
        for shear in (-.06, 0, .06):
            M = np.float32([[1, 0, 0], [-shear, 1, shear * WINDOW / 2]])
            p = cv2.warpAffine(thin[:, x0:x0 + WINDOW], M, (WINDOW, h)).mean(1)
            score, s = _comb(p, spaces)
            if best is None:
                best = [score, s]
            else:
                m = score > best[0]
                best = [np.where(m, score, best[0]), np.where(m, s, best[1])]
        score, s = best
        here = []
        for y in np.argsort(-score)[:400]:
            if score[y] < 7:
                break
            if all(abs(y - q[0]) > 3 * min(s[y], q[1]) for q in here):
                here.append((int(y), float(s[y]), float(score[y])))
        spots.append((x0 + WINDOW / 2, here))
    # link the windows
    chains = []
    for i, (x, here) in enumerate(spots):
        for y, s, score in sorted(here, key=lambda q: -q[2]):
            near = [c for c in chains if 0 < i - c[-1][0] <= 9 and abs(s - c[-1][3]) < 2.1 and abs(y - _ahead(c, i)) < .35 * s + .8 * (i - c[-1][0])]
            if near:
                min(near, key=lambda c: abs(y - _ahead(c, i))).append((i, x, y, s, score))
            else:
                chains.append([(i, x, y, s, score)])
    long = [c for c in chains if len(c) >= 8]
    if not long:
        return []
    usual = np.median([q[3] for c in long if len(c) > 20 for q in c] or [q[3] for c in long for q in c])
    out = []
    for c in sorted(long, key=lambda c: -sum(q[4] for q in c)):
        a = np.array([(x, y, s) for _, x, y, s, _ in c if abs(s - usual) < .35 * usual])
        if len(a) < 8:
            continue
        st = Staff(a[:, 0], _smooth(a[:, 1]), np.full(len(a), np.median(a[:, 2])), float(sum(q[4] for q in c)))
        mid = lambda t, x: float(t.line(np.array([x]), 2)[0])  # noqa: E731
        clash = [t for t in out if abs(mid(t, x := float(np.median(st.x))) - mid(st, x)) < 4.5 * usual]
        if not clash:
            out.append(st)
        else:  # a piece of a staff already found: it may reach further left
            t = clash[0]
            add = st.x < t.x[0]
            if add.sum() >= 3:
                t.x, t.top, t.space = np.r_[st.x[add], t.x], np.r_[st.top[add], t.top], np.r_[st.space[add], t.space]
    wide = np.median([t.x[-1] - t.x[0] for t in out])
    out = [t for t in out if t.x[-1] - t.x[0] > .25 * wide]
    return sorted(out, key=lambda t: float(t.line(np.array([t.x[0]]), 2)[0]))


def _ahead(c, i):
    tail = c[-5:]
    slope = (tail[-1][2] - tail[0][2]) / max(tail[-1][0] - tail[0][0], 1) if len(tail) > 2 else 0
    return c[-1][2] + slope * (i - c[-1][0])


def _smooth(y):
    pad = np.pad(y.astype(float), 2, mode="edge")
    return np.median(np.stack([pad[i:i + len(y)] for i in range(5)]), 0)


def _path(ink, low, high):
    """For every column a height between low and high: the connected path that crosses the least ink."""
    h, w = ink.shape
    cost = np.full((h, w), 1e6, np.float32)
    rows = np.arange(h)[:, None]
    inside = (rows >= low) & (rows <= high)
    middle = (low + high) / 2
    cost[inside] = (ink * 1.0 + .02 * np.abs(rows - middle))[inside]
    total, back = cost.copy(), np.zeros((h, w), np.int8)
    for x in range(1, w):
        p = np.pad(total[:, x - 1], 1, constant_values=1e9)
        three = np.stack([p[:-2], p[1:-1], p[2:]]) + np.array([[.3], [0], [.3]])
        k = three.argmin(0)
        back[:, x], total[:, x] = k - 1, cost[:, x] + three[k, np.arange(h)]
    y = np.zeros(w, int)
    y[-1] = total[:, -1].argmin()
    for x in range(w - 1, 0, -1):
        y[x - 1] = y[x] + back[y[x], x]
    return y


def starts(gray, staves, source=None, left=2.0, right=20.0, room=5.0):
    """[(picture, facts)] for each staff. `source`: the same page larger (the original photo), from which the pictures are cut. Sizes are in staff spaces."""
    source = gray if source is None else source
    grow = source.shape[1] / gray.shape[1]
    even = _even(gray)
    ink = np.clip(185 - even.astype(np.float32), 0, None)
    clean = _even(source)
    thin = _thin_lines(gray)
    begin = [_begin(thin, t) for t in staves]
    begin = [min(b, round(np.median(near))) if (near := begin[max(i - 2, 0):i] + begin[i + 1:i + 3]) and b - np.median(near) > 1.2 * staves[i].space[0] else b for i, b in enumerate(begin)]  # staves begin under each other
    out = []
    for i, t in enumerate(staves):
        s = float(np.median(t.space))
        x0, x1 = max(int(begin[i] - left * s), 0), min(int(begin[i] + right * s), gray.shape[1])
        xs = np.arange(x0, x1)
        top, bottom = t.line(xs, 0), t.line(xs, 4)
        above, below = top - room * s, bottom + room * s
        near = lambda j: staves[j] if 0 <= j < len(staves) else None  # noqa: E731
        up, down = near(i - 1), near(i + 1)
        lo = np.maximum(above, up.line(xs, 4) + .25 * s) if up else above
        hi = np.minimum(below, down.line(xs, 0) - .25 * s) if down else below
        lo, hi = np.minimum(lo, top - .3 * s), np.maximum(hi, bottom + .3 * s)
        y0, y1 = max(int(lo.min()) - 2, 0), min(int(hi.max()) + 3, gray.shape[0])
        part = ink[y0:y1, x0:x1]
        cut_top = _path(part, np.clip(lo - y0, 0, None), np.maximum(np.maximum(top - 1.7 * s, np.minimum((lo + top) / 2, top - .3 * s)) - y0, 1)) if up and (up.line(xs, 4) > above - s).any() else np.clip(lo - y0, 0, None).astype(int)
        cut_bottom = _path(part, np.minimum(np.minimum(bottom + 1.7 * s, np.maximum((hi + bottom) / 2, bottom + .3 * s)) - y0, y1 - y0 - 2), np.clip(hi - y0, None, y1 - y0 - 1)) if down and (down.line(xs, 0) < below + s).any() else np.clip(hi - y0, None, y1 - y0 - 1).astype(int)
        # the same cut in the larger photo
        X0, X1, Y0, Y1 = (round(v * grow) for v in (x0, x1, y0, y1))
        big = clean[Y0:Y1, X0:X1].copy()
        gx = (np.arange(big.shape[1]) + .5) / grow - .5
        rows = np.arange(big.shape[0])[:, None]
        a, b = (np.interp(gx, np.arange(len(c)), c) * grow for c in (cut_top, cut_bottom))
        big[(rows < a) | (rows > b + grow)] = 255
        through = sum(bool(((q.line(xs, 0) - y0 <= c) & (c <= q.line(xs, 4) - y0)).any()) for q in staves for c in (cut_top, cut_bottom))
        crossed = [float((part[c, np.arange(len(xs))] > 30).mean()) for c in (cut_top, cut_bottom)]
        # for homr the staff is laid level: every column moved up or down so that the middle line is straight
        mid = np.interp(gx, np.arange(len(xs)), t.line(xs, 2)) * grow - Y0
        tall = int(16 * s * grow)
        yy, xx = np.meshgrid(np.arange(tall, dtype=np.float32), np.arange(big.shape[1], dtype=np.float32), indexing="ij")
        level = cv2.remap(big, xx, yy - tall / 2 + mid.astype(np.float32), cv2.INTER_CUBIC, borderValue=255)
        keep = np.where(((big < 255) | (rows >= a) & (rows <= b)).any(1))[0]
        if not len(keep):  # a "staff" off the edge of the page: nothing to show
            continue
        big = big[keep[0]:keep[-1] + 1]
        out.append((big, {"level": level, "top_line": tall / 2 - 2 * s * grow, "staff": i + 1, "box": [x0, y0 + int(cut_top.min()), x1, y0 + int(cut_bottom.max())], "space": round(s * grow, 2), "middle": round(float(t.line(np.array([begin[i]]), 2)[0]) / gray.shape[0], 4),
                          "left": round(float(begin[i])), "cuts_through_staves": through, "ink_crossed": [round(c, 3) for c in crossed]}))
    return out


def _even(gray):
    """The paper's brightness divided out: paper near 245, ink as dark as it is next to the paper around it."""
    small = cv2.resize(gray, None, fx=.25, fy=.25, interpolation=cv2.INTER_AREA)
    k = max(small.shape) // 60 | 1
    paper = cv2.resize(cv2.GaussianBlur(cv2.medianBlur(cv2.dilate(small, np.ones((5, 5), np.uint8)), k), (0, 0), 3), (gray.shape[1], gray.shape[0])).astype(np.float32)
    return np.clip(gray / np.maximum(paper, 1) * 245, 0, 255).astype(np.uint8)


def _begin(thin, t):
    """Where the five lines begin. The windows that found them may start late behind a clef or early on bare paper, so the lines are followed column by column."""
    s = float(np.median(t.space))
    start = int(np.clip(t.x[min(6, len(t.x) - 1)], 0, thin.shape[1] - 1))
    xs = np.arange(0, start + 1)
    seen = np.zeros(len(xs))
    for k in range(5):
        ys = np.clip(np.round(t.line(xs, k)).astype(int), 3, thin.shape[0] - 4)
        on = np.max([thin[ys + d, xs] for d in (-2, -1, 0, 1, 2)], 0)
        seen += np.convolve(on > 14, np.ones(7) / 7, "same") > .6
    last, gone = start, 0
    for x in range(start, -1, -1):
        if seen[x] >= 3:
            last, gone = x, 0
        else:
            gone += 1
            if gone > 3 * s:
                break
    return last


# --- Reading them ------------------------------------------------------------------------------------------------------------------------

READ_AT = 10  # a staff space in pixels, on the 1280 x 256 strip homr reads from
CLEFS = ("bass", "treble", "alto", "tenor")
SURE = 0.85  # the least sure homr may be of a clef
FITS = 3.0  # staff spaces between a staff of this page and the same staff as another finder has it, at most
TIMEOUT_S = 60.0


def canvas(crop, lines, space, size):
    """The crop on the 1280x256 white strip homr reads from, its staff `size` pixels from line to line and in the middle. Returns (strip, top line on it)."""
    k = size / space
    small = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
    out = np.full((256, 1280), 255, np.uint8)
    top = lines * k
    dy = round(128 - 2 * size - top)
    y0, y1 = max(dy, 0), min(dy + small.shape[0], 256)
    w = min(small.shape[1], 1280)
    out[y0:y1, :w] = small[y0 - dy:y1 - dy, :w]
    return out, top + dy


@dataclass
class Start:
    """One staff of the page (upright, in the pixels the app works on)."""
    line: list[tuple[float, float]]  # its middle line, from where it starts
    space: float
    looks: list[dict]  # homr's, as it is and then sharpened: {"clef": [name, how sure] or None, "key": [sharps, how sure] or None}
    clef: str | None = None
    sharps: int | None = None
    staff: int = 0  # its number from the top, among all that were found
    by: str = ""  # "homr", "sharpened", "claude", or "" when nothing is known

    def y_at(self, x: float) -> float:
        return float(np.interp(x, [p[0] for p in self.line], [p[1] for p in self.line]))


def _as_a_page(gray):
    """`find` expects staves of a size that goes with the height of a whole page, so a picture of a few lines gets white paper under it."""
    h, w = gray.shape
    return gray if h >= 1.2 * w else np.vstack([gray, np.full((round(w * 4 / 3) - h, w), 255, np.uint8)])


def look(page, full, settings) -> list[Start]:
    """Every staff of an upright page and what homr makes of its start. `full`: the same page at the photo's full size, if there is one."""
    gray, big = _as_a_page(np.asarray(page.convert("L"))), _as_a_page(np.asarray(full.convert("L"))) if full is not None else None
    staves = find(gray)
    cut = starts(gray, staves, big)
    if not cut:
        return []
    with tempfile.TemporaryDirectory(prefix="mt-starts-") as tmp:
        np.save(Path(tmp) / "strips.npy", np.stack([canvas(f["level"], f["top_line"], f["space"], READ_AT)[0] for _, f in cut]))
        python = Path(settings.homr_bin).with_name("python")
        command = [str(python) if python.exists() else sys.executable, str(Path(__file__).with_name("starts_reader.py")), "strips.npy", "looks.json", str(SURE)]
        with timed("starts_read", staves=len(cut)):
            try:
                done = progress.run(command, timeout=TIMEOUT_S, cwd=tmp)
            except TimeoutExpired:
                log_event("starts_failed", error="took too long")
                return []
        if done.returncode != 0:
            log_event("starts_failed", error=(done.stdout + done.stderr)[-500:])
            return []
        looks = json.loads((Path(tmp) / "looks.json").read_text())
    out = []
    for (_, f), seen in zip(cut, looks):
        t = staves[f["staff"] - 1]
        xs = np.linspace(f["left"], max(float(t.x[-1]), f["left"] + 1), 24)
        out.append(Start([(round(float(x), 1), round(float(y), 1)) for x, y in zip(xs, t.line(xs, 2))], float(np.median(t.space)), seen, staff=f["staff"]))
    return out


def settle(found: list[Start], claude: list, boxes: list) -> list[Start]:
    """Gives every start its clef and key. `claude`: its answer for each numbered staff of `boxes` (recheck.start_pictures), which are the page's staves as
    another finder has them."""
    clefs: dict[int, str] = {}
    for a in claude:
        if not 1 <= a.line <= len(boxes):
            continue
        b = boxes[a.line - 1]
        # a box spans the staff's whole tilt, so its middle is the staff's height half way along
        away = [abs(s.y_at(min((b.left + b.right) / 2, s.line[-1][0])) - (b.top + b.bottom) / 2) for s in found]
        i = int(np.argmin(away)) if away else -1
        if i >= 0 and i not in clefs and away[i] < FITS * found[i].space and b.left < found[i].line[-1][0]:
            clefs[i] = a.clef or ""  # a second piece of the same staff, further right, isn't its start
    for i, s in enumerate(found):
        s.clef, s.sharps, s.by = None, None, ""
        for seen, by in zip(s.looks, ("homr", "sharpened")):
            if seen["clef"] and seen["clef"][1] >= SURE and seen["clef"][0] in CLEFS:
                s.clef, s.sharps, s.by = seen["clef"][0], seen["key"][0] if seen["key"] else 0, by
                break
        if not s.by and clefs.get(i):
            keys = [seen["key"] for seen in s.looks if seen["key"]]
            s.clef, s.sharps, s.by = clefs[i], max(keys, key=lambda k: k[1])[0] if keys else 0, "claude"
    return found


# --- Handing them on ---------------------------------------------------------------------------------------------------------------------

_page: ContextVar[tuple[list[Start], int] | None] = ContextVar("starts", default=None)
_rows: ContextVar[dict[tuple[str, int], list[dict | None]] | None] = ContextVar("starts_of_rows", default=None)


def remember(found: list[Start], rotation: int) -> None:
    """For the rest of this reading. `rotation`: how far the picture given to the note reader has to be turned to stand as these starts have it."""
    _page.set((found, rotation % 360))
    _rows.set(None)


def known(rotation: int | None = None) -> list[Start]:
    now = _page.get()
    return [s for s in now[0] if s.clef] if now and rotation in (None, now[1]) else []


def first() -> Start | None:
    """The topmost start that is known: what a page of single staves opens with."""
    return min(known(), key=lambda s: s.line[0][1], default=None)


def for_page(rotation: int) -> dict[str, str]:
    """What homr_run.py is told for the whole page, as environment variables."""
    there = known(rotation % 360)
    return {"MT_STARTS": json.dumps({"by": "place", "starts": [{"line": s.line, "clef": s.clef, "sharps": s.sharps} for s in there]})} if there else {}


def keys_of_parts(parts: int, lines: int) -> list[int | None]:
    """The key printed at the start of each staff of a system, top staff first, on a page where every line has all its staves. It is the
    first line's: a change further on is for changes.py to judge. None where it isn't known. A solo may be in another key
    than the piano under it: one for a double bass tuned a tone higher is."""
    now = _page.get()
    found = sorted(now[0], key=lambda s: s.line[0][1]) if now else []
    if not parts or len(found) != parts * lines:
        return [None] * parts
    return [found[k].sharps if found[k].clef else None for k in range(parts)]


def near(x: float, y: float, space: float) -> Start | None:
    """The known start of the staff whose middle line is at this height there."""
    best = min(known(), key=lambda s: abs(s.y_at(x) - y), default=None)
    return best if best is not None and abs(best.y_at(x) - y) < 2 * space else None


def of_staff(st: dict) -> Start | None:
    """The known start of a staff as systems.placed has it."""
    return near(st["min_x"], (st["tl"] + st["bl"]) / 2, st["unit"]) if known() else None


def between(x: float, top: float, bottom: float) -> Start | None:
    """The known start of the one staff between these heights."""
    there = [s for s in known() if top < s.y_at(x) < bottom]
    return there[0] if len(there) == 1 else None


def rows(pieces: dict[tuple[str, int], list[Start | None]]) -> None:
    """The starts on each piece the page is about to be cut into: {(kind, tag): [top staff first]}."""
    _rows.set({k: [{"clef": s.clef, "sharps": s.sharps} if s else None for s in v] for k, v in pieces.items() if any(v)})


def for_row(kind: str, tag: int) -> tuple[dict[str, str], bool]:
    """(what homr_run.py is told for a piece cut from the page, whether all its staves are known)."""
    there = (_rows.get() or {}).get((kind, tag))
    return ({"MT_STARTS": json.dumps({"by": "order", "starts": there})}, all(there)) if there else ({}, False)
