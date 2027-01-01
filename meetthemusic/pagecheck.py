"""Look at the photo before any note is read: what will spoil the reading, what can be put right, and when to ask for a new photo.

Everything here is measured from the staves themselves, in units of the distance between two staff lines ("space"), so the numbers mean
the same on a close photo and a far one:

  1. even out the light (divide by the paper's own brightness), which also tells how dark or washed out the page is,
  2. find the staff lines and the staves they make up,
  3. tell the main page's staves from those of a page beside it.

What is found leads to one of three things (check()):

  - a fix, only on a page that shows that very fault. Each one was tried on 14 real photos: turning a page that leans less than MAX_LEAN,
    evening the light of a page that isn't dim, or cropping a page that isn't faint made some of them read worse.
  - a note on the result, when the photo can be read but a better one would read better,
  - PhotoFault: nothing here can put it right, so ask for a new photo. The person can still have it read as it is.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np
from PIL import Image

from .logging_setup import log_event
from .orientation import axis_candidates, rotate

LINE = 5.0  # the shortest run of ink that counts as a staff line, in spaces
SLOPES = (-0.12, -0.06, 0.0, 0.06, 0.12)  # how a line may lean: about 7 degrees each way, for tilted and curled pages
STEEP = tuple(round(-0.36 + 0.06 * i, 2) for i in range(13))  # 20 degrees each way, while the tilt isn't known yet
DIM = 110  # paper darker than this (0 to 255) makes a dim photo
MIN_RULED = 0.3  # the share of a staff's width that must show evenly spaced lines; cloth, tables and titles show next to none
MAX_STAFF_HEIGHT = 9.0  # in spaces, on top of what a lean adds: ledger lines and beams count too
MIN_STAFF_WIDTH = 12.0  # in spaces: a shorter piece of ruled lines isn't a staff


@dataclass
class Staff:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left


@dataclass
class Page:
    space: float  # pixels between two staff lines
    staves: list[Staff] = field(default_factory=list)  # the main page's, top to bottom
    beside: list[Staff] = field(default_factory=list)  # those of a page next to it


def paper_light(gray: np.ndarray) -> np.ndarray:
    """How bright the paper is at every pixel, with the ink taken away."""
    h, w = gray.shape
    k = max(1, w // 450)
    small = cv2.resize(gray, (max(1, w // k), max(1, h // k)), interpolation=cv2.INTER_AREA)
    paper = cv2.GaussianBlur(cv2.morphologyEx(small, cv2.MORPH_CLOSE, np.ones((19, 19), np.uint8)), (0, 0), 5)
    return np.maximum(cv2.resize(paper, (w, h)), 1)


def even(gray: np.ndarray) -> np.ndarray:
    """The page as if lit evenly: 1 is paper, 0 is black."""
    return np.clip(gray / paper_light(gray), 0, 1)


def ink_of(gray: np.ndarray) -> np.ndarray:
    """1 where there is ink. A dim photo is grainy, so its grain is smoothed first."""
    if np.median(paper_light(gray)) < DIM:
        gray = cv2.GaussianBlur(gray, (0, 0), 1.2)
    return (even(gray) < 0.85).astype(np.uint8)


def staff_space(ink: np.ndarray) -> int:
    """Pixels between two staff lines: the commonest distance from the top of one stroke to the top of the next, going down the page."""
    counts = np.zeros(120, int)
    for x in range(0, ink.shape[1], 3):
        edges = np.flatnonzero(np.diff(ink[:, x].astype(np.int8)))
        if len(edges) < 3:
            continue
        runs, black = np.diff(edges), ink[edges[:-1] + 1, x] > 0
        thick, gap = runs[:-1][black[:-1]], runs[1:][black[:-1]]
        step = (thick + gap)[(thick < gap) & (thick + gap < 118)]
        counts += np.bincount(step, minlength=120)
    counts[:5] = 0
    return int(np.convolve(counts, [1, 1, 1], "same").argmax())


def staff_lines(ink: np.ndarray, space: int, slopes: tuple[float, ...] = SLOPES) -> np.ndarray:
    """Only the ink that is part of a long, nearly level stroke."""
    n = max(9, int(LINE * space))
    out = np.zeros_like(ink)
    for slope in slopes:
        rise = int(round(abs(slope) * n))
        kernel = np.zeros((rise + 1, n), np.uint8)
        for x in range(n):
            y = int(round(rise * x / (n - 1)))
            kernel[rise - y if slope < 0 else y, x] = 1
        out |= cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel)
    return out


def find_page(gray: np.ndarray) -> Page | None:
    """The staves in the photo, or None if there are none."""
    ink = ink_of(gray)
    space = staff_space(ink)
    if space < 5:
        return None
    lines = staff_lines(ink, space)
    joined = cv2.morphologyEx(lines, cv2.MORPH_CLOSE, np.ones((int(1.3 * space), int(1.5 * space)), np.uint8))
    joined = cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((int(2.5 * space), int(2 * space)), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(joined)
    staves = [Staff(int(x), int(y), int(x + w), int(y + h)) for x, y, w, h, _ in stats[1:count] if w >= MIN_STAFF_WIDTH * space]
    staves = [s for s in staves if s.bottom - s.top <= MAX_STAFF_HEIGHT * space + 0.12 * s.width and ruled(lines, s, space) >= MIN_RULED]
    if not staves:
        return None
    main, beside = split_pages(staves)
    return Page(space, sorted(main, key=lambda s: s.top), beside)


def ruled(lines: np.ndarray, staff: Staff, space: int) -> float:
    """The share of the staff's width where at least four lines (of the five) are seen the same distance apart: about one space, or less on
    a staff printed smaller, such as a solo line above the piano."""
    columns = np.linspace(staff.left, staff.right - 1, 60).astype(int)
    good = 0
    for x in columns:
        starts = np.flatnonzero(np.diff(lines[max(staff.top - 2, 0):staff.bottom + 2, x].astype(np.int8), prepend=0) == 1)
        steps = np.diff(starts)
        good += any(max(three) - min(three) <= max(2, 0.2 * space) and 0.6 * space <= np.mean(three) <= 1.25 * space
                    for three in zip(steps, steps[1:], steps[2:]))
    return good / len(columns)


def split_pages(staves: list[Staff]) -> tuple[list[Staff], list[Staff]]:
    """(the staves of the page that holds the most music, the rest). Staves side by side belong to different pages; those above one another
    to the same one."""
    pages: list[list[Staff]] = []
    for s in sorted(staves, key=lambda s: -s.width):
        for page in pages:
            left, right = min(p.left for p in page), max(p.right for p in page)
            if min(right, s.right) - max(left, s.left) > 0.5 * s.width:
                page.append(s)
                break
        else:
            pages.append([s])
    main = max(pages, key=lambda page: sum(s.width for s in page))
    return main, [s for page in pages if page is not main for s in page]


def _runs_through(ink: np.ndarray, x: int, top: int, bottom: int) -> float:
    """How much of the way from `top` down to `bottom` one stroke near column x covers, 0 to 1. It may lean 6 degrees."""
    rows = np.arange(top, bottom)
    if len(rows) < 4:
        return 0.0
    best = 0.0
    for slope in np.linspace(-0.1, 0.1, 9):
        at = (x + slope * (rows - top)).round().astype(int)
        if at.min() >= 1 and at.max() < ink.shape[1] - 1:
            best = max(best, float((ink[rows, at] | ink[rows, at - 1] | ink[rows, at + 1]).mean()))
    return best


def joined_staves(img: Image.Image) -> int | None:
    """How many staves are joined in each system, when the page shows it beyond doubt. Joined: a line runs unbroken from one staff to the next
    at their left end, in two or more groups of the same size. The right end says nothing: a solo line above a piano is often not joined to it there.
    (The shadow of a fold runs past every staff, which makes one group.) 1: nothing near a joining line is seen at the left of any staff.
    None: the photo doesn't settle it."""
    gray = _gray(img)
    page = find_page(gray)
    if page is None or len(page.staves) < 4:
        return None
    ink, space = (ink_of(gray) > 0).astype(np.uint8), int(page.space)
    lines = staff_lines(ink, space)

    def held(a: Staff, b: Staff, x0: int, x1: int, columns: range) -> float:
        """How well a stroke in these columns fills the gap from the lowest line of a to the highest of b, both found between x0 and x1."""
        low = np.flatnonzero(lines[a.top:a.bottom, x0:x1].any(axis=1))
        high = np.flatnonzero(lines[b.top:b.bottom, x0:x1].any(axis=1))
        top, bottom = (a.top + int(low[-1]) if len(low) else a.bottom) + 2, b.top + (int(high[0]) if len(high) else 0) - 2
        return max((_runs_through(ink, x, top, bottom) for x in columns), default=0.0)

    groups, most = [1], 0.0
    for a, b in zip(page.staves, page.staves[1:]):
        left = max(a.left, b.left)
        at_left = held(a, b, left + 2 * space, left + 5 * space, range(max(min(a.left, b.left) - space // 2, 1), left + 3 * space))
        most = max(most, at_left)
        if at_left >= JOINED:
            groups[-1] += 1
        else:
            groups.append(1)
    if most < APART:
        return 1
    size = max(groups)
    return size if size > 1 and groups.count(size) >= 2 and groups.count(size) * size >= len(page.staves) / 2 else None


def count_staves(img: Image.Image) -> int:
    """How many staves are seen on the page."""
    page = find_page(_gray(img))
    return len(page.staves) if page else 0


def left_line(ink: np.ndarray, x: float, unit: float, top: float, bottom: float) -> float:
    """How much of the way from `top` to `bottom` a line runs near `x`, where the staff lines begin: the edge of the paper and the shadow of a fold lie further left."""
    top, bottom = max(int(top), 0), min(int(bottom), ink.shape[0])
    return max((_runs_through(ink, c, top, bottom) for c in range(max(int(x - 0.5 * unit), 1), min(int(x + 1.5 * unit), ink.shape[1] - 1))), default=0.0)


def joined_at_left(img: Image.Image, staves: list[dict]) -> list[bool] | None:
    """For every staff but the last: does the line at the far left of the music, before the clef, run on to the staff below? That line joins the
    staves that are played together and stops between two rows. `staves` as systems.find_staves gives them. None when the photo doesn't settle it:
    a gap that is neither filled nor open, or a line that runs past everything (the shadow of a fold, or the edge of the paper)."""
    if len(staves) < 2:
        return None
    ink = (ink_of(_gray(img)) > 0).astype(np.uint8)
    usual = float(np.median([s["min_x"] for s in staves]))

    covers, ends = [], []
    for s in staves:
        ends.append(s["min_x"] if abs(s["min_x"] - usual) <= 5 * s["unit"] else usual)  # the note reader misses where a staff begins now and then
    for (a, xa), (b, xb) in zip(zip(staves, ends), zip(staves[1:], ends[1:])):
        unit = min(a["unit"], b["unit"])
        covers.append(left_line(ink, (xa + xb) / 2, unit, a["bl"] - 0.5 * unit, b["tl"] + 0.5 * unit))
    joined = [c >= JOINED for c in covers]
    unclear = any(APART <= c < JOINED for c in covers)
    past = False
    if all(joined):  # one row, unless the line runs on above the first staff or below the last
        first, last = staves[0], staves[-1]
        past = max(left_line(ink, ends[0], first["unit"], first["tl"] - 4 * first["unit"], first["tl"] - first["unit"]),
                   left_line(ink, ends[-1], last["unit"], last["bl"] + last["unit"], last["bl"] + 4 * last["unit"])) >= APART
    log_event("left_line", covers=[round(c, 2) for c in covers], unclear=unclear, runs_past=past)
    return None if unclear or past or not any(joined) else joined


def line_depth(evened: np.ndarray, lines: np.ndarray, staves: list[Staff], space: float) -> float:
    """How far the staff lines stand out from the paper beside them, 0 to 1. Blur and distance wash them out."""
    reach = np.ones((int(round(space)) | 1, 1), np.uint8)
    contrast = cv2.dilate(evened, reach) - cv2.erode(evened, reach)  # over one space, up and down, there is one line and one gap
    found = [contrast[s.top:s.bottom, s.left:s.right][lines[s.top:s.bottom, s.left:s.right] > 0] for s in staves]
    found = [f for f in found if len(f)]
    return float(np.median(np.concatenate(found))) if found else 0.0


def lean(gray: np.ndarray) -> float:
    """The page's tilt in degrees, from every stroke long enough to be a staff line (plus: the right side is lower). 0 if none is seen."""
    ink = ink_of(gray)
    space = staff_space(ink)
    if space < 5:
        return 0.0
    paper = paper_light(gray)
    lines = staff_lines(ink, space, STEEP)
    lines[paper < 0.45 * np.percentile(paper, 95)] = 0  # cloth and tables have strokes of their own
    count, labels, stats, _ = cv2.connectedComponentsWithStats(lines)
    found = []
    for i in range(1, count):
        x, y, w, h, area = stats[i]
        if w < 8 * space or area > 0.5 * w * space:  # too short to tell, or several lines joined by a barline
            continue
        end = max(4, w // 10)
        piece = labels[y:y + h, x:x + w] == i
        left, right = np.flatnonzero(piece[:, :end].any(axis=1)), np.flatnonzero(piece[:, -end:].any(axis=1))
        if len(left) and len(right):
            found.append((float(np.degrees(np.arctan2(right.mean() - left.mean(), w - end))), int(w)))
    if not found:
        return 0.0
    found.sort()
    half, seen = sum(w for _, w in found) / 2, 0
    for angle, width in found:
        seen += width
        if seen >= half:
            return angle
    return 0.0


MAX_LEAN = 4.0  # degrees: the note reader copes with less (3.3 is the most among the real photos); at 4 to 6 it lost 5 notes in 6
FAINT = 0.45  # line_depth: sharp photos show 0.6 to 0.8; the one blurry, far photo 0.32
UNREADABLE = 0.22  # line_depth: below this a third of the notes or more were wrong
CROP_GAIN = 1.15  # crop only if the music comes out at least this much larger
SOME_GLARE, WASHED_OUT = 0.03, 0.15  # the share of the music under glare that is worth a note, and that is too much: at 0.12 one page still read 99% right, at 0.17 another 85%
JOINED = 0.95  # how much of the gap between two staves a line must cover to join them
APART = 0.75  # with less than this at the left of every gap, no staves are joined: single-staff pages show 0.6 at most, joined ones 0.96 and up
SIDES, ABOVE = 8, 20  # what a crop keeps around the staves, in spaces: the title and the copyright line stay in


class PhotoFault(Exception):
    """The photo can't be read well and can't be put right. The message says what to do."""


@dataclass
class Checked:
    image: Image.Image  # the photo, with what could be put right put right
    fixed: list[tuple[str, str]] = field(default_factory=list)  # (what was done, detail)
    notes: list[tuple[str, str]] = field(default_factory=list)  # (what is still wrong, detail)


def _gray(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L"))


def _sized(img: Image.Image, long_side: int) -> Image.Image:
    copy = img.copy()
    copy.thumbnail((long_side, long_side), Image.Resampling.LANCZOS)
    return copy


def _straight(img: Image.Image, degrees: float) -> Image.Image:
    """Turned so the staves are level. The corners that open up get the picture's middle brightness, not black."""
    middle = tuple(int(v) for v in np.median(np.asarray(_sized(img, 400)).reshape(-1, 3), axis=0))
    return img.rotate(degrees, Image.Resampling.BICUBIC, expand=True, fillcolor=middle)


def _look(img: Image.Image) -> tuple[float, Page | None]:
    """(the page's tilt, its staves once it is level)."""
    tilt = lean(_gray(img))
    return tilt, find_page(_gray(_straight(img, tilt) if abs(tilt) >= MAX_LEAN else img))


def _music_width(page: Page | None) -> int:
    return sum(s.width for s in page.staves) if page else 0


def _cut_off(page: Page, width: int, height: int) -> tuple[bool, bool]:
    """(most staves run off one side of the photo, a line of music runs off the top or bottom). Staves that touch both sides are a tight
    crop, such as a screenshot of a few bars, not a page that was missed."""
    edge = 0.4 * page.space
    left = sum(s.left <= edge for s in page.staves) > len(page.staves) / 2
    right = sum(s.right >= width - edge for s in page.staves) > len(page.staves) / 2
    return left != right, any(s.top <= edge or s.bottom >= height - edge for s in page.staves)


def _washed_out(gray: np.ndarray, page: Page) -> float:
    """The share of the music under glare: paper gone pure white beside paper that hasn't, where staves break off. 0 on a scan, which is
    white all over with its staves whole."""
    left, right = min(s.left for s in page.staves), max(s.right for s in page.staves)
    paper = paper_light(gray)[page.staves[0].top:max(s.bottom for s in page.staves), left:right]
    whole = np.mean([s.width for s in page.staves]) / (right - left)
    return 0.0 if whole >= 0.8 or np.percentile(paper, 2) >= 240 else float((paper >= 250).mean())


def check(img: Image.Image, full: Image.Image | None = None, insist: bool = False) -> Checked:
    """Look the photo over and put right what can be put right. `full`: the same photo at full size, to crop from. `insist`: the person wants
    it read as it is, so faults only leave a note. Raises PhotoFault."""
    full = full or img
    axes = axis_candidates(img)
    looks = {axis: _look(rotate(img, axis)) for axis in axes}
    axis = max(axes, key=lambda a: _music_width(looks[a][1]))
    tilt, page = looks[axis]
    done = Checked(img)

    def fault(kind: str, advice: str, **facts) -> None:
        log_event("photo_fault", kind=kind, insisted=insist, **facts)
        if not insist:
            raise PhotoFault(f"{kind}. {advice}")
        done.notes.append((kind, advice))

    if page is None:
        log_event("page_check", staves=0, rotation=axis, tilt=round(tilt, 1))
        fault("No staff lines can be made out in this photo", "Retake it closer, in focus, with the page flat and in good light")
        return done

    upright, tilted = rotate(img, axis), abs(tilt) >= MAX_LEAN
    if tilted:
        upright = _straight(upright, tilt)
    gray = _gray(upright)
    height, width = gray.shape
    evened, light = even(gray), paper_light(gray)
    lines = staff_lines(ink_of(gray), int(page.space))
    depth = line_depth(evened, lines, page.staves, page.space)
    brightness = float(np.median([np.median(light[s.top:s.bottom, s.left:s.right]) for s in page.staves]))
    one_side, top_or_bottom = _cut_off(page, width, height) if not tilted else (False, False)  # turning moves the edges
    washed = _washed_out(gray, page)
    log_event("page_check", staves=len(page.staves), staves_beside=len(page.beside), rotation=axis, tilt=round(tilt, 1), space=page.space,
              line_depth=round(depth, 2), brightness=round(brightness), glare=round(washed, 3), cut_off_side=one_side, cut_off_line=top_or_bottom)

    if depth < UNREADABLE:
        fault("The photo is too blurry to read", "Hold the phone still, tap the page to focus, and retake it", line_depth=round(depth, 2))
    if washed > WASHED_OUT:
        fault("Glare hides part of the music", "Retake it with the light coming from the side", glare=round(washed, 3))
    elif washed > SOME_GLARE:
        done.notes.append(("There is some glare on the music", f"over {washed:.0%} of it"))
    if one_side:
        fault("The side of the page is cut off", "Retake it with the whole page in view")
    if top_or_bottom:
        done.notes.append(("A line of music runs off the photo", "the line at the top or bottom edge is only partly in view"))

    left, right = min(s.left for s in page.staves), max(s.right for s in page.staves)
    top, bottom = page.staves[0].top, max(s.bottom for s in page.staves)
    box = [max(0, left - SIDES * page.space), max(0, top - ABOVE * page.space), min(width, right + SIDES * page.space), min(height, bottom + ABOVE * page.space)]
    gain = max(width, height) / max(box[2] - box[0], box[3] - box[1])
    crop = UNREADABLE <= depth < FAINT and gain >= CROP_GAIN
    if tilted or crop:
        big = rotate(full, axis)
        if tilted:
            big = _straight(big, tilt)
            done.fixed.append(("Photo turned straight", f"the page leaned {abs(tilt):.0f} degrees"))
        if crop:
            scale = big.width / width
            big = big.crop(tuple(int(v * scale) for v in box))
            done.fixed.append(("Photo cropped to the music", f"the music was small in the photo; it is now {gain:.1f} times as large"))
        upright = _sized(big, max(img.size))
    if brightness < DIM:
        evened = np.uint8(np.round(even(_gray(upright)) * 245))
        upright = Image.fromarray(evened).convert("RGB")
        done.fixed.append(("Light evened out", f"the photo was dim (brightness {brightness:.0f} of 255)"))
    if UNREADABLE <= depth < FAINT:
        done.notes.append(("The photo is a little soft; a closer, sharper one would read better", f"line depth {depth:.2f}"))
    if done.fixed:
        done.image = rotate(upright, -axis)  # as it came, so that everything after this finds the way up as usual
        log_event("photo_fixed", fixes=[f"{what}: {detail}" for what, detail in done.fixed], size=list(done.image.size))
    return done
