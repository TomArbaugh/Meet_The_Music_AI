"""Read a page one system at a time, then put the systems back together in order.

This is the fall back for a page whose bar count came out wrong (Claude counted the bars on the page; the first reading found a
different number). It costs one homr run per system, so it is not the first choice, and lines the first reading got right are not read again.

  1. The first reading noted where the staves are. Without that, homr is asked for them alone.
  2. The page is cut into one crop per staff, top to bottom. Each crop gets a number (its tag).
  3. homr reads each crop on its own, so it cannot pair staves into grand staves or drop a system.
  4. The readings are put back together in tag order into one part, and the bars are numbered 1..N.
  5. The order is checked: every tag is used once; each reading came from the crop that carries its tag (homr's own log names the
     file it processed, and the file name holds the tag); the crops' positions on the page run top to bottom; the bars of the
     stitched part run on without a gap.

A crop that holds no full bar (the ruled lines of a title, for instance) is left out, and its tag is listed so it is not hidden.
The page itself is never cropped for the user: these crops are only what the reader is shown.
"""
from __future__ import annotations

import contextvars
import copy
import json
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from music21 import converter, layout, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter
from PIL import Image, ImageOps

from . import changes, cuts, omr, pagecheck, progress, retries, starts, trace
from .config import Settings
from .errors import AppError, ErrorCode
from .layout import Layout, apply_layout, closing_clef
from .logging_setup import log_event, timed
from .prepare import prepare



@dataclass
class Crop:
    tag: int  # 1 is the top staff of the page
    top: int
    bottom: int
    image: Image.Image
    inside: tuple[float, float] | None = None  # the rows of `image` that belong to this band; a staff centred outside them is a neighbour's
    edges: tuple[float, float, float, float] | None = None  # the band's upper edge and lower edge, each as its y at the page's left and right sides
    layout: dict | None = None  # for a line of a single-line page: the clef and key it opens with, unless it prints its own
    path: tuple[np.ndarray, np.ndarray, tuple[float, float]] | None = None  # cut along paths that go round the notes (cuts.py): over it, under it, and its slant
    kind: str = "line"  # what the band holds, for the log: "line", "solo" or "piano"


@dataclass
class Piece:
    tag: int
    top: int
    bars: int = 0
    full_bars: int = 0
    notes: int = 0
    parts: int = 0
    musicxml: str | None = None
    from_tag: int | None = None  # the tag homr's own log says it processed
    clef_printed: bool | None = None  # whether homr saw a clef at the start of the line (it misses many)
    settled: bool = False  # read under the clef and key that are known to be at its start (starts.py)
    strayed: bool = False  # the cut took in a neighbouring staff and homr read that too
    kept: bool = False
    first_bar: int | None = None
    last_bar: int | None = None


@dataclass
class SystemsResult:
    musicxml: str
    bars: int
    pieces: list[Piece]
    order_ok: bool
    order_checks: list[str] = field(default_factory=list)
    again: str | None = None  # when only some lines were read again: those lines alone, as far as they could be read

    @property
    def dropped(self) -> list[int]:
        return [p.tag for p in self.pieces if not p.kept]


def count_bars(xml: str) -> int:
    """The bars on the page as the app counts them: those of the longest part."""
    score = converter.parse(xml)
    parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
    return max((len(list(p.getElementsByClass(stream.Measure))) for p in parts), default=0)


def find_staves(img: Image.Image, settings: Settings) -> list[dict]:
    """[{min_x, max_x, min_y, max_y}] in the pixels of `img`, top to bottom. Asks homr where the staves are and stops there."""
    with tempfile.TemporaryDirectory(prefix="mt-staves-") as tmp:
        path = Path(tmp) / "page.png"
        path.write_bytes(omr.to_png_bytes(img))
        sidecar = Path(tmp) / "staves.json"
        env = {**os.environ, "MT_STAFF_JSON": str(sidecar), "MT_DETECT_ONLY": "1", "MT_STAVES_PER_SYSTEM": "1"}
        try:
            started = time.perf_counter()
            proc = progress.run(omr._homr_command(settings, path), timeout=settings.homr_timeout_s, cwd=tmp, env=env)
        except subprocess.TimeoutExpired as exc:
            raise AppError(ErrorCode.OMR_TIMEOUT, "Reading the music took too long.") from exc
        omr.log_homr("find-staves", proc.stdout + proc.stderr, proc.returncode, duration_ms=round((time.perf_counter() - started) * 1000))
        if not sidecar.exists():
            return []
        found = json.loads(sidecar.read_text(encoding="utf-8"))
    return placed(found, img.size)


def placed(found: dict, size: tuple[int, int]) -> list[dict]:
    """The staves homr_run.py wrote down, in the pixels of a picture of this size."""
    sx, sy = size[0] / found["image_w"], size[1] / found["image_h"]
    out = []
    for b in found["staffs"]:
        top, bottom = b["min_y"] * sy, b["max_y"] * sy
        out.append({
            "min_x": b["min_x"] * sx, "max_x": b["max_x"] * sx, "min_y": top, "max_y": bottom,
            # the staff's own top and bottom lines at its left and right ends (level if the reader gave none)
            "tl": b.get("tl", b["min_y"]) * sy, "tr": b.get("tr", b["min_y"]) * sy,
            "bl": b.get("bl", b["max_y"]) * sy, "br": b.get("br", b["max_y"]) * sy,
            "unit": b.get("unit", (b["max_y"] - b["min_y"]) / 4) * sy,
        })
    log_event("staves_found", count=len(out), boxes=[[round(b[k]) for k in ("min_x", "min_y", "max_x", "max_y")] for b in out])
    return out


def make_crops(img: Image.Image, staves: list[dict]) -> list[Crop]:
    """One full-width crop per staff, top to bottom, tagged 1..N. The crop takes in the chord symbols above the staff, but stops
    before the neighbouring staves."""
    crops = []
    for i, st in enumerate(staves):
        height = st["max_y"] - st["min_y"]
        gap_above = st["min_y"] - staves[i - 1]["max_y"] if i else None
        gap_below = staves[i + 1]["min_y"] - st["max_y"] if i + 1 < len(staves) else None
        above = min(1.1 * height, 0.5 * gap_above) if gap_above is not None else 1.1 * height
        below = min(0.7 * height, 0.5 * gap_below) if gap_below is not None else 0.7 * height
        top, bottom = max(0, int(st["min_y"] - above)), min(img.size[1], int(st["max_y"] + below))
        # White space above and below: homr does not find a staff that touches the edge of the picture.
        crops.append(Crop(tag=i + 1, top=top, bottom=bottom, image=ImageOps.expand(img.crop((0, top, img.size[0], bottom)), border=(0, PAD_PX, 0, PAD_PX), fill=(255, 255, 255))))
    return crops


PAD_PX = 150


def cut_band(page: Image.Image, edges: tuple[float, float, float, float]) -> Image.Image | None:
    """The band between two slanted lines, straightened: its upper and lower edges are given by their y at the page's left and right
    sides, and the band is stretched into a level strip, so a tilted page comes out with level staves and a clean cut."""
    width, height = page.size
    up0, upw, lo0, low = (min(max(v, 0), height) for v in edges)
    h = int(max(lo0 - up0, low - upw))
    if h < 20:
        return None
    strip = page.convert("RGB").transform((width, h), Image.QUAD, (0, up0, 0, lo0, width, low, width, upw), resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    return ImageOps.expand(strip, border=(0, PAD_PX, 0, PAD_PX), fill=(255, 255, 255))


def make_band_crop(page: Image.Image, tag: int, edges: tuple[float, float, float, float], d_top: float = 0, d_bottom: float = 0,
                   kind: str = "line") -> Crop | None:
    """The band between `edges`, cut with its upper and lower edge moved by `d_top` and `d_bottom`."""
    up0, upw, lo0, low = edges
    image = cut_band(page, (up0 + d_top, upw + d_top, lo0 + d_bottom, low + d_bottom))
    if image is None:
        return None
    top, bottom = (up0 + upw) / 2, (lo0 + low) / 2
    cut_top = max(top + d_top, 0)
    return Crop(tag=tag, top=int(cut_top), bottom=int(bottom + d_bottom), image=image, edges=edges, inside=(PAD_PX + top - cut_top, PAD_PX + bottom - cut_top), kind=kind)


# How a band cut along a path is shown again. Moving the cut would slice notes, so the picture stays whole: more paper is put above or below
# it, or it is made a little larger or smaller, which is enough to make the note reader look afresh. (above, below, size)
SHOWN_AGAIN = ((60, 0, 1.0), (0, 60, 1.0), (0, 0, 1.15), (0, 0, 0.87), (90, 90, 1.0), (30, 30, 1.3))


def make_path_crop(page: Image.Image, tag: int, path: tuple[np.ndarray, np.ndarray, tuple[float, float]], kind: str, above: int = 0, below: int = 0, size: float = 1.0) -> Crop:
    """A band cut along the paths over and under it, so every note that belongs to it is whole and none of a neighbour's is in it."""
    image, top = cuts.strip(page, *path)
    if size != 1.0:
        image = image.resize((round(image.width * size), round(image.height * size)), Image.Resampling.LANCZOS)
    image = ImageOps.expand(image, border=(0, PAD_PX + above, 0, PAD_PX + below), fill=(255, 255, 255))
    return Crop(tag=tag, top=top, bottom=int(path[1].max()), image=image, path=path, kind=kind)


def band_paths(page: Image.Image, rows: list[list[dict]], with_solo: bool = True) -> tuple[list, list] | None:
    """Where the solo and the piano of every system are cut, as paths between the staves: ([solo], [piano]), or None when a system's solo staff
    can't be seen, and the straight cuts have to do. Without `with_solo` only the piano is cut, unless a staff is seen above a piano: Claude
    misses a solo line now and then. A system printed without a solo (the piano plays alone at first) has None in its place."""
    groups = [g for g in rows if len(g) >= 2]
    if not groups:
        return None
    width, height = page.size
    ink = cuts.Ink(page, float(np.median([st["unit"] for g in rows for st in g])))
    room = 12 * ink.unit
    solos = []
    for i, g in enumerate(groups):
        rh = g[-2]
        lo = _edge(rh, "top", width, -0.6 * rh["unit"])
        up = _edge(groups[i - 1][-1], "bottom", width, 0.5 * rh["unit"]) if i else (max(0.0, lo[0] - 16 * rh["unit"]), max(0.0, lo[1] - 16 * rh["unit"]))
        solos.append(cuts.staff_between(ink, up, lo, rh["min_x"], rh["max_x"]))
    if any(s is None for s in solos) and (some := _some_have_a_solo(ink, groups, solos, width)):
        solos = some
        log_event("solo_in_some_rows", solo=[s is not None for s in solos])
    elif not with_solo and any(s is None for s in solos):
        tops, lows = [_edge(g[0], "top", width) for g in groups], [_edge(g[-1], "bottom", width) for g in groups]
        between = [cuts.path_between(ink, tuple(max(0.0, y - room) for y in tops[0]), tops[0]),
                   *[cuts.path_between(ink, low, top) for low, top in zip(lows, tops[1:])],
                   cuts.path_between(ink, lows[-1], tuple(min(height - 1.0, y + room) for y in lows[-1]))]
        log_event("cut_paths", outcome="ok", ink_crossed=[cuts.crossed(ink, path) for path in between])
        return [], [(over, under, low) for over, under, low in zip(between, between[1:], lows)]
    elif any(s is None for s in solos):
        log_event("cut_paths", outcome="no solo staff seen", systems=[i + 1 for i, s in enumerate(solos) if s is None])
        return None
    solo, piano, said = [], [], []
    tops = [s[0] if s else _edge(g[-2], "top", width) for g, s in zip(groups, solos)]  # the highest line of every system
    over = cuts.path_between(ink, tuple(max(0.0, y - room) for y in tops[0]), tops[0])
    for i, g in enumerate(groups):
        between = cuts.path_between(ink, solos[i][1], _edge(g[-2], "top", width)) if solos[i] else over
        low = _edge(g[-1], "bottom", width)
        under = cuts.path_between(ink, low, tops[i + 1] if i + 1 < len(groups) else tuple(min(height - 1.0, y + room) for y in low))
        solo.append((over, between, solos[i][1]) if solos[i] else None)
        piano.append((between, under, low))
        said.append({"tag": i + 1, "ink_crossed_above": cuts.crossed(ink, over), "ink_crossed_between": cuts.crossed(ink, between), "ink_crossed_below": cuts.crossed(ink, under),
                     "solo_highest": int(over.min()), "between_highest": int(between.min()), "between_lowest": int(between.max()), "piano_lowest": int(under.max())})
        over = under
    log_event("cut_paths", outcome="ok", systems=said)
    return solo, piano


def _some_have_a_solo(ink: cuts.Ink, groups: list[list[dict]], seen: list, width: int) -> list | None:
    """The solo staff of every system, None for a system that is printed without one; or None when that can't be told, or no system has one. The line at the
    far left decides: a staff above the piano that it reaches is the solo, and where it stops at the piano's upper staff there is none."""
    black, out = (ink.ink > 0).astype(np.uint8), []
    for g, staff in zip(groups, seen):
        rh = g[-2]
        x, u, y = rh["min_x"], rh["unit"], rh["tl"]
        if len(g) >= 3:
            out.append(staff or (_edge(g[-3], "top", width), _edge(g[-3], "bottom", width)))
        elif staff and pagecheck.left_line(black, x, u, staff[1][0] + (staff[1][1] - staff[1][0]) * x / width - 0.5 * u, y + 0.5 * u) >= pagecheck.JOINED:
            out.append(staff)
        elif pagecheck.left_line(black, x, u, y - 4 * u, y - u) >= pagecheck.APART:
            return None  # it runs on up to a staff that can't be made out
        else:
            out.append(None)
    return out if any(out) else None


def ink_on_edges(image: Image.Image) -> dict[str, float]:
    """The share of a band's upper and lower edge that is ink: near 0 when the cut runs through white paper, more when it goes through notes,
    beams or words."""
    gray = np.asarray(image.convert("L"))[PAD_PX:-PAD_PX]
    if gray.shape[0] < 20:
        return {}
    ink = pagecheck.ink_of(gray)
    return {"top": round(float(ink[:4].max(axis=0).mean()), 3), "bottom": round(float(ink[-4:].max(axis=0).mean()), 3)}


def _log_band(crop: Crop, piece: Piece, found: list[dict], bar_beats: float | None) -> None:
    """Everything one reading of one band gave, bar by bar, so two readings of a band, or the bands of two pages, can be compared."""
    try:
        staves = trace.outline(piece.musicxml) if piece.musicxml else []
        log_event(
            "band_read", kind=crop.kind, tag=crop.tag, top=crop.top, bottom=crop.bottom, height=crop.image.height - 2 * PAD_PX, ink_on_edges=ink_on_edges(crop.image),
            staves_seen=[{"y": round((b["min_y"] + b["max_y"]) / 2) - PAD_PX, "height": round(b["max_y"] - b["min_y"]), "clef": b.get("clef")} for b in found],
            strayed=piece.strayed, bars=piece.bars, full_bars=piece.full_bars, judged_by="the page's time signature" if bar_beats else "the note reader's own, band by band",
            staves=[{"clefs": st["clefs"], "keys": st["keys"], "times": st["times"], "beats": [[b["have"], b["want"]] for b in st["bars"]],
                     "notes": [sum(len(e["names"]) for v in b["voices"] for e in v if e["names"][0] not in ("r", "x")) for b in st["bars"]],
                     "wrong_bars": {b["n"]: trace.bar_text(b) for b in st["bars"] if (bar_beats or b["want"]) and abs(b["have"] - (bar_beats or b["want"])) > 0.01}} for st in staves],
        )
    except Exception as exc:  # noqa: BLE001 - a log must not stop a reading
        log_event("trace_failed", step="band-read", error=str(exc)[:200])


_PROCESSING = re.compile(r"Processing\s+\S*system-(\d+)\.png")


def _read_crop(crop: Crop, settings: Settings, bar_beats: float | None = None, staves: int = 1) -> Piece:
    piece = Piece(tag=crop.tag, top=crop.top)
    told, all_told = starts.for_row(crop.kind, crop.tag)  # the clef and key its staves are known to start with
    with tempfile.TemporaryDirectory(prefix="mt-system-") as tmp:
        path = Path(tmp) / f"system-{crop.tag:02d}.png"  # the tag is in the file name homr is given
        path.write_bytes(omr.to_png_bytes(crop.image))
        sidecar = Path(tmp) / "staves.json"
        env = {**os.environ, "MT_STAFF_JSON": str(sidecar), "MT_STAVES_PER_SYSTEM": str(staves), **told, **({"MT_PAGE_LAYOUT": json.dumps(crop.layout)} if crop.layout else {})}  # 1: a single staff; 2: a grand staff is kept together
        try:
            started = time.perf_counter()
            proc = progress.run(omr._homr_command(settings, path), timeout=settings.homr_timeout_s, cwd=tmp, env=env)
        except subprocess.TimeoutExpired as exc:
            if progress.time_left() < 1:  # the photo's time is up, not this row's: the rows read so far still count
                return piece
            raise AppError(ErrorCode.OMR_TIMEOUT, "Reading the music took too long.") from exc
        omr.log_homr(f"crop-{crop.tag}", proc.stdout + proc.stderr, proc.returncode, duration_ms=round((time.perf_counter() - started) * 1000), tag=crop.tag, top=crop.top, bottom=crop.bottom, picture=trace.save(f"crop-{crop.tag}.jpg", crop.image))
        said = _PROCESSING.findall(proc.stdout + proc.stderr)
        piece.from_tag = int(said[-1]) if said else None
        found = json.loads(sidecar.read_text(encoding="utf-8"))["staffs"] if sidecar.exists() else []
        piece.settled = all_told
        piece.clef_printed = True if all_told else found[0].get("clef") if found else None
        if crop.inside is not None:
            piece.strayed = any(not crop.inside[0] <= (b["min_y"] + b["max_y"]) / 2 <= crop.inside[1] for b in found)
        xml_path = path.with_suffix(".musicxml")
        if proc.returncode != 0 or not xml_path.exists():
            _log_band(crop, piece, found, bar_beats)
            return piece
        piece.musicxml = xml_path.read_text(encoding="utf-8")
        trace.save(f"crop-{crop.tag}.musicxml", piece.musicxml)
    _count(piece, bar_beats)
    _log_band(crop, piece, found, bar_beats)
    return piece


def _as_read(crop: Crop, xml: str, bar_beats: float | None) -> Piece:
    """A line of the first reading, as if it had been read from its crop."""
    piece = Piece(tag=crop.tag, top=crop.top, musicxml=xml, from_tag=crop.tag, clef_printed=True)
    _count(piece, bar_beats)
    return piece


def _count(piece: Piece, bar_beats: float | None) -> None:
    score = converter.parse(piece.musicxml)
    parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
    piece.parts = len(parts)
    main = max(parts, key=lambda p: len(p.recurse().notes))
    bars = list(main.getElementsByClass(stream.Measure))
    piece.bars = len(bars)
    piece.notes = len(main.recurse().notes)
    # A full bar is one that fills the time signature Claude read from the photo (or, with none, the one homr read for that crop).
    piece.full_bars = sum(1 for m in bars if abs(m.duration.quarterLength - (bar_beats or m.barDuration.quarterLength)) < 1e-6)


def _stitch(pieces: list[Piece]) -> tuple[str, int]:
    out = stream.Part()
    number = 0
    for piece in pieces:
        score = converter.parse(piece.musicxml)
        parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
        main = max(parts, key=lambda p: len(p.recurse().notes))
        piece.first_bar = number + 1
        for i, m in enumerate(main.getElementsByClass(stream.Measure)):
            number += 1
            bar = copy.deepcopy(m)
            bar.number = number
            bar.removeByClass(layout.SystemLayout)
            if i == 0:  # each piece is one line of the page
                bar.insert(0, layout.SystemLayout(isNew=True))
            out.append(bar)
        piece.last_bar = number
    return GeneralObjectExporter(stream.Score([out])).parse().decode("utf-8"), number


def read_by_systems(img: Image.Image, settings: Settings, bar_beats: float | None = None, staves: list[dict] | None = None, clef_name: str | None = None,
                    clef_once: bool = False, printed: dict | None = None, page_lines: tuple[int, ...] = (),
                    good: dict[int, str] | None = None) -> SystemsResult | None:
    """The page read system by system and put back together, or None if no staves could be found or nothing could be read.
    `img` is the page the reader works on (turned upright). `bar_beats` is the length of a bar in quarter notes from the time
    signature Claude read (4 for 4/4); a crop with no bar of that length is not music and is left out, unless there are exactly as many crops as
    one of `page_lines`, the lines of music Claude and the first reading counted (then every crop is one, and may belong to a piece in another time). `clef_name` is the clef Claude
    read at the start of the page; `clef_once` says the page prints its clef on the first line only. `printed` is the clef and key homr saw at the
    start of the page: on a page that prints them once, every line opens with them and the key's sharps and flats are put back.
    `good`: {tag: musicxml} of the lines the first reading got right, which are taken from it and not read again."""
    good = good or {}
    with timed("systems_find") as note:
        page = prepare(img) if settings.prepare_pages else img
        staves = find_staves(page, settings) if staves is None else staves
        note["staves"] = len(staves)
    if not staves:
        return None
    crops = make_crops(page, staves)
    starts.rows({("line", i + 1): [starts.of_staff(st)] for i, st in enumerate(staves)})
    if printed and clef_once and printed["one_key"]:
        for c in crops:
            c.layout = printed
    wanted = [c for c in crops if c.tag not in good]
    contexts = [contextvars.copy_context() for _ in wanted]
    with timed("systems_read") as note, ThreadPoolExecutor(max_workers=max(1, min(len(wanted), 4))) as pool:
        read = list(pool.map(lambda c, crop: c.run(_read_crop, crop, settings, bar_beats), contexts, wanted))
        note.update(crops=len(read), lines=[c.tag for c in wanted], left_as_read=sorted(good))
    reread_bad_bars(read, wanted, page, settings, bar_beats)
    pieces = sorted([*read, *(_as_read(c, good[c.tag], bar_beats) for c in crops if c.tag in good)], key=lambda p: p.tag)
    for p in pieces:
        p.kept = p.musicxml is not None and (p.full_bars > 0 or (len(pieces) in page_lines and p.notes >= MIN_LINE_NOTES))
        log_event("system", tag=p.tag, top=p.top, bars=p.bars, full_bars=p.full_bars, notes=p.notes, parts=p.parts, from_tag=p.from_tag, kept=p.kept)
    kept = sorted((p for p in pieces if p.kept), key=lambda p: p.tag)
    if not kept:
        return None
    continue_clefs(kept, clef_name, clef_once)
    fresh = [p for p in kept if p.tag not in good]
    again = _stitch(fresh)[0] if good and fresh else None
    xml, bars = _stitch(kept)  # after the lines read again were stitched alone, as it numbers the bars of the page
    checks, ok = _verify(pieces, kept, bars)
    trace.fact(bars_per_line=[p.bars for p in kept])
    log_event("systems_order", ok=ok, checks=checks, order=[[p.tag, p.first_bar, p.last_bar] for p in kept])
    return SystemsResult(musicxml=xml, bars=bars, pieces=pieces, order_ok=ok, order_checks=checks, again=again)


# homr's reading of a band depends on exactly where the cut is made, so a band with a bad bar is cut again a little differently.
RECUTS = ((40, 0), (0, 40), (-40, -30), (-40, 0), (20, 20), (-20, 30))


READS_AT_ONCE = 4
MIN_LINE_NOTES = 4


def reread_bad_bars(pieces: list[Piece], crops: list[Crop], page: Image.Image, settings: Settings, bar_beats: float | None = None,
                    targets: dict[int, int] | None = None, staves: int = 1, retry_unread: bool = False) -> int:
    """Each band that holds bars which don't add up to the time signature is cut again with its top and bottom edges moved a little
    and read again, a few at a time, until a reading fits or the cuts run out. Returns how many bands were improved.
    - Without `targets`, a new reading must have the same number of bars and fewer bad ones.
    - `targets` ({tag: bars}, when the number of bars in each band is known) puts the right number of bars first, then fewer bad ones.
    - `retry_unread` also cuts again the bands homr could read nothing from.
    A reading that took in a staff of the neighbouring band is never used, however well its bars add up."""
    targets = targets or {}

    def faults(p: Piece) -> tuple[float, float]:
        if p.musicxml is None or p.bars == 0:
            return float("inf"), float("inf")
        return abs(p.bars - targets.get(p.tag, p.bars)), p.bars - p.full_bars

    def recut(crop: Crop, d_top: int, d_bottom: int, size: float = 1.0) -> Crop | None:
        if crop.path is not None:
            return make_path_crop(page, crop.tag, crop.path, crop.kind, d_top, d_bottom, size)
        if crop.edges is not None:
            return make_band_crop(page, crop.tag, crop.edges, d_top, d_bottom, crop.kind)
        top, bottom = max(0, crop.top + d_top), min(page.size[1], crop.bottom + d_bottom)
        if bottom - top < 40:
            return None
        return Crop(crop.tag, top, bottom, ImageOps.expand(page.crop((0, top, page.size[0], bottom)), border=(0, PAD_PX, 0, PAD_PX), fill=(255, 255, 255)), layout=crop.layout, kind=crop.kind)

    by_tag = {c.tag: c for c in crops}
    left = {p.tag: list(SHOWN_AGAIN if by_tag[p.tag].path is not None else RECUTS) for p in pieces
            if p.tag in by_tag and faults(p) != (0, 0) and (retry_unread or faults(p)[0] != float("inf"))}
    kind = crops[0].kind if crops else "line"  # each kind has retries of its own
    wanted, tried, fixed = {t: len(cuts) for t, cuts in left.items()}, {t: 0 for t in left}, set()
    if any(left.values()):
        # About two seconds each, several at a time. The estimate counts only the re-reads this photo is still allowed.
        progress.expect(2 * min(sum(map(len, left.values())), retries.left(kind)), reread=True)
    by_piece, improved, allowed = {p.tag: p for p in pieces}, set(), True
    with ThreadPoolExecutor(max_workers=READS_AT_ONCE) as pool:
        while any(left.values()) and allowed:
            batch: list[tuple[int, tuple[int, int], Crop]] = []
            while len(batch) < READS_AT_ONCE and any(left.values()) and allowed:  # one more cut for each band in turn
                for tag in [t for t, cuts in left.items() if cuts][: READS_AT_ONCE - len(batch)]:
                    move = left[tag].pop(0)
                    cut = recut(by_tag[tag], *move)
                    if cut is None:  # nothing to read: not a retry, so the allowance is not used
                        continue
                    if retries.take(1, kind) == 0:  # this part's retries are all used up, or the time is: the bands keep their first readings
                        allowed = False
                        break
                    batch.append((tag, move, cut))
            if not batch:
                break
            contexts = [contextvars.copy_context() for _ in batch]
            readings = list(pool.map(lambda c, job: c.run(_read_crop, job[2], settings, bar_beats, staves), contexts, batch))
            for (tag, move, _), again in zip(batch, readings):
                p = by_piece[tag]
                before, after = faults(p), faults(again)
                same_bars = tag in targets or before[0] == float("inf") or again.bars == p.bars
                used = again.from_tag == tag and not again.strayed and same_bars and after < before
                tried[tag] += 1
                refused = [] if used else [why for why, so in (
                    ("nothing could be read", again.musicxml is None or again.bars == 0), ("it took in a neighbouring staff", again.strayed),
                    (f"{again.bars} bars instead of {targets.get(tag, p.bars)}", not same_bars or after[0] > before[0]),
                    ("no fewer wrong bars", after >= before)) if so]
                log_event("reread_band", kind=by_tag[tag].kind, tag=tag, recut=list(move), bars=again.bars, full_bars=again.full_bars, had_bars=p.bars, had_full_bars=p.full_bars,
                          target=targets.get(tag), strayed=again.strayed, used=used, refused=refused)
                if used:
                    for f in ("bars", "full_bars", "notes", "parts", "musicxml", "from_tag", "clef_printed", "settled"):
                        setattr(p, f, getattr(again, f))
                    improved.add(tag)
                    if after == (0, 0):
                        fixed.add(tag)
                        left[tag] = []
    if wanted:
        allowance = retries.left(kind)
        log_event("retries_summary", kind=kind, bands=[
            {"tag": t, "tried": tried[t], "of": wanted[t], "result": "fixed" if t in fixed else "better, still wrong" if t in improved else "never tried: no retries left" if not tried[t]
             else "no better, and cut short: no retries left" if left[t] else "no better after every cut"} for t in wanted],
            tried=sum(tried.values()), helped=len(improved), left_for_part=None if allowance == float("inf") else allowance)
    return len(improved)


def _lines(part: stream.Part) -> list[list[stream.Measure]]:
    """The bars of a part, line by line, from the line breaks the note reader marked."""
    lines: list[list[stream.Measure]] = []
    for m in part.getElementsByClass(stream.Measure):
        if not lines or any(x.isNew for x in m.getElementsByClass(layout.SystemLayout)):
            lines.append([])
        lines[-1].append(m)
    return lines


def _sound(m: stream.Measure) -> list[tuple[float, float, tuple[int, ...]]]:
    return [(float(n.offset), float(n.duration.quarterLength), tuple(p.midi for p in n.pitches)) for n in m.notes]


def _filled(m: stream.Measure) -> float:
    """How far into the bar what was read reaches; a hidden rest is only filler, added where nothing was read."""
    return max((float(n.offset + n.duration.quarterLength) for n in m.notesAndRests if not (n.isRest and n.style.hideObjectOnPrint)), default=0.0)


MAX_LINES_REREAD = 3


def refill_short_bars(xml: str, img: Image.Image, settings: Settings, bar_beats: float | None, printed: dict | None = None,
                      without: list[int] | None = None, staves: list[dict] | None = None) -> tuple[str, list[int]]:
    """(the music with short bars filled in, their numbers). For a single-line page: a bar that comes out short has lost a note, so its line
    is cut out a few ways and read again. A reading is used only if the bar now adds up, still holds every note it had, in order, and the
    rest of the line reads as it did before; of those, the one with the least silence wins (a lost note can also come back as a rest).
    `without`: lines (counted from 0) that were read but dropped since, because they aren't music on the page."""
    score = converter.parse(xml)
    parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
    if bar_beats is None or len(parts) != 1:
        log_event("short_bars_skipped", reason="no time signature was read" if bar_beats is None else f"{len(parts)} staves, not one")
        return xml, []
    lines = _lines(parts[0])
    first = lines[0][0] if lines else None
    short = {i: [k for k, m in enumerate(line) if m is not first and _filled(m) < bar_beats - 1e-6 and len(m.notes) and not m.voices] for i, line in enumerate(lines)}
    # A bar that fits the time signature it changed to is not short. (Claude hasn't been asked yet; at the start of a line the note reader alone proves nothing.)
    at_starts = {id(line[0]) for line in lines}
    changed, all_bars = changes.times(parts, (bar_beats, 4), changes.Page({x for x in changes.detected(parts, (bar_beats, 4), None)[0] if id([m for line in lines for m in line][x[0]]) not in at_starts})), [m for line in lines for m in line]
    now = {id(m): [t for at, t in changed if at <= i][-1] for i, m in enumerate(all_bars)}
    short = {i: [k for k in bars if abs(_filled(lines[i][k]) - now[id(lines[i][k])][0] * 4 / now[id(lines[i][k])][1]) > 1e-6] for i, bars in short.items()}
    short = {i: bars for i, bars in short.items() if bars}
    numbers_short = [lines[i][k].number for i, bars in short.items() for k in bars]
    if not short or len(short) > MAX_LINES_REREAD:
        log_event("short_bars_skipped", reason=f"{len(short)} lines have short bars, more than {MAX_LINES_REREAD}" if short else "no bar is short", short=numbers_short)
        return xml, []
    if retries.ran_out():
        log_event("short_bars_skipped", reason="no retries left for this photo", short=numbers_short)
        return xml, []
    page = prepare(img) if settings.prepare_pages else img
    staves = find_staves(page, settings) if staves is None else staves
    crops = make_crops(page, staves)
    starts.rows({("line", i + 1): [starts.of_staff(st)] for i, st in enumerate(staves)})
    if without and len(crops) == len(lines) + len(without):
        crops = [c for i, c in enumerate(crops) if i not in without]
    if len(crops) != len(lines):
        log_event("short_bars_skipped", reason=f"the music has {len(lines)} line(s) marked and the page {len(crops)} staves, so they can't be matched", short=numbers_short)
        return xml, []  # the lines can't be matched to the page
    # Every reading here is a retry, the uncut one included. With fewer retries than cuts, they are shared out in turn: the first cut of
    # every short line, then the second of each, and so on, so no line gets all of them while another gets none.
    order = [(i, move) for move in ((0, 0), *RECUTS) for i in short]
    order = order[:retries.take(len(order))]
    if not order:
        log_event("short_bars_skipped", reason="no retries left for this photo", short=numbers_short)
        return xml, []
    jobs = []
    for i, (d_top, d_bottom) in order:
        top, bottom = max(0, crops[i].top + d_top), min(page.size[1], crops[i].bottom + d_bottom)
        image = ImageOps.expand(page.crop((0, top, page.size[0], bottom)), border=(0, PAD_PX, 0, PAD_PX), fill=(255, 255, 255))
        jobs.append((i, Crop(crops[i].tag, top, bottom, image, layout=printed if printed and printed["one_key"] else None)))
    contexts = [contextvars.copy_context() for _ in jobs]
    with ThreadPoolExecutor(max_workers=READS_AT_ONCE) as pool:
        readings = list(pool.map(lambda c, job: c.run(_read_crop, job[1], settings, bar_beats), contexts, jobs))
    best: dict[tuple[int, int], tuple[float, stream.Measure]] = {}
    refused: dict[str, int] = {}

    def refuse(why: str) -> None:
        refused[why] = refused.get(why, 0) + 1

    for (i, _), piece in zip(jobs, readings):
        if piece.musicxml is None or piece.from_tag != piece.tag:
            refuse("nothing was read")
            continue
        again = list(converter.parse(piece.musicxml).recurse().getElementsByClass(stream.Measure))
        others = [k for k in range(len(lines[i])) if k not in short[i]]
        if len(again) != len(lines[i]) or not others or any(_sound(again[k]) != _sound(lines[i][k]) for k in others):
            refuse(f"{len(again)} bars instead of {len(lines[i])}" if len(again) != len(lines[i]) else "the rest of the line read differently")
            continue
        for k in short[i]:
            had, has = [n[2] for n in _sound(lines[i][k])], iter(n[2] for n in _sound(again[k]))
            sounding = sum(n[1] for n in _sound(again[k]))
            if abs(_filled(again[k]) - bar_beats) < 1e-6 and all(n in has for n in had) and sounding > best.get((i, k), (0.0,))[0]:
                best[i, k] = (sounding, again[k])
    for (i, k), (_, new) in best.items():
        old = lines[i][k]
        old.remove(list(old.notesAndRests))
        for n in new.notesAndRests:
            old.insert(n.offset, copy.deepcopy(n))
    numbers = sorted(lines[i][k].number for i, k in best)
    log_event("short_bars_reread", short=numbers_short, filled=numbers, readings=len(jobs), refused=refused)
    return (GeneralObjectExporter(score).parse().decode("utf-8"), numbers) if best else (xml, [])


def continue_clefs(pieces: list[Piece], first_clef: str | None, clef_once: bool = False) -> None:
    """Lines read one at a time, put under the right clef. The first opens with the page's clef (`first_clef`). Where the page prints
    its clef on the first line only (`clef_once`), a later line carries on with the clef the line before ended in, unless a clef was
    seen at its start. A line whose start is settled is left alone. Everywhere else a line keeps the clef homr read, since homr misses many clefs that are there."""
    carried = first_clef
    for i, p in enumerate(pieces):
        forced = bool(carried and not p.settled and (i == 0 or (clef_once and p.clef_printed is False)))
        said: list[str] = []
        if forced:
            p.musicxml, said = apply_layout(p.musicxml, Layout(clef=carried))
        ends = closing_clef(p.musicxml)
        log_event("line_clef", tag=p.tag, printed=p.clef_printed, put_under=carried if forced else None, changed=said, ends_in=ends)
        carried = ends or carried


def system_groups(staves: list[dict]) -> list[list[dict]]:
    """The staves grouped into systems, by the big gaps between systems (the gaps fall into two sets: small ones inside a system,
    big ones between systems; the split is at the biggest jump)."""
    if not staves:
        return []
    gaps = sorted(max(cur["min_y"] - prev["max_y"], 20) for prev, cur in zip(staves, staves[1:]))
    jump = max(range(len(gaps) - 1), key=lambda i: gaps[i + 1] / gaps[i], default=None)
    # With nothing to compare (one gap), or no clear jump, the staves are one system.
    split = (gaps[jump] + gaps[jump + 1]) / 2 if jump is not None and gaps[jump + 1] / gaps[jump] >= 1.5 else float("inf")
    groups: list[list[dict]] = [[staves[0]]]
    for prev, cur in zip(staves, staves[1:]):
        (groups.append([cur]) if cur["min_y"] - prev["max_y"] > split else groups[-1].append(cur))
    return groups


def whole_staves(staves: list[dict]) -> list[dict]:
    """The staves, with one that was found in two pieces side by side put back together."""
    out: list[dict] = []
    for st in staves:
        prev = out[-1] if out else None
        beside = prev and (st["min_x"] >= prev["max_x"] or st["max_x"] <= prev["min_x"])
        level = prev and min(prev["max_y"], st["max_y"]) - max(prev["min_y"], st["min_y"]) > 0.4 * min(prev["max_y"] - prev["min_y"], st["max_y"] - st["min_y"])
        if beside and level:
            left, right = (prev, st) if prev["min_x"] < st["min_x"] else (st, prev)
            out[-1] = {"min_x": left["min_x"], "max_x": right["max_x"], "min_y": min(prev["min_y"], st["min_y"]), "max_y": max(prev["max_y"], st["max_y"]),
                       "tl": left["tl"], "bl": left["bl"], "tr": right["tr"], "br": right["br"], "unit": (prev["unit"] + st["unit"]) / 2}
        else:
            out.append(st)
    return out


def page_rows(page: Image.Image, staves: list[dict]) -> tuple[list[list[dict]], str]:
    """(the staves grouped into rows, what decided it). The line at the far left of the music joins the staves of a row; the gaps between the staves
    decide only when that line can't be made out."""
    joined = pagecheck.joined_at_left(page, staves)
    if joined is None:
        return system_groups(staves), "gaps"
    groups = [[staves[0]]]
    for st, on in zip(staves[1:], joined):
        (groups[-1].append(st) if on else groups.append([st]))
    return groups, "left line"


def _edge(st: dict, which: str, width: float, shift: float = 0.0) -> tuple[float, float]:
    """A staff's top or bottom line, carried across the whole page width (it is slanted), moved by `shift`: (y at the left, y at the right)."""
    y0, y1 = (st["tl"], st["tr"]) if which == "top" else (st["bl"], st["br"])
    slope = (y1 - y0) / max(st["max_x"] - st["min_x"], 1.0)
    return y0 + (0 - st["min_x"]) * slope + shift, y0 + (width - st["min_x"]) * slope + shift


def solo_bands(groups: list[list[dict]], width: float) -> list[tuple[float, float, float, float]]:
    """Where the solo line of each system sits, as a band between two slanted lines: from just under the system above to just over the
    piano's top staff. homr often misses the solo staff (its notes are heavy) but finds the piano's two staves; the last two staves of
    a system are the piano. The cuts run parallel to the staff lines, so a tilted page is cut as cleanly as a level one."""
    bands, previous = [], None
    for g in groups:
        if len(g) < 2:
            continue
        rh = g[-2]
        u = rh["unit"]
        lo = _edge(rh, "top", width, -0.5 * u)
        up = _edge(previous, "bottom", width, 0.8 * u) if previous else (max(0.0, lo[0] - 16 * u), max(0.0, lo[1] - 16 * u))
        if min(lo[0] - up[0], lo[1] - up[1]) > 10:
            bands.append((up[0], up[1], lo[0], lo[1]))
        previous = g[-1]
    return bands


def piano_bands(groups: list[list[dict]], width: float) -> list[tuple[float, float, float, float]]:
    """The piano of each system (its last two staves) as a band between two slanted lines, a little above the upper staff and below
    the lower one. The solo line above is left out."""
    bands = []
    for g in groups:
        if len(g) >= 2:
            up, lo = _edge(g[-2], "top", width, -0.5 * g[-2]["unit"]), _edge(g[-1], "bottom", width, 0.8 * g[-1]["unit"])
            bands.append((up[0], up[1], lo[0], lo[1]))
    return bands


def _read_bands(crops: list[Crop], page: Image.Image, settings: Settings, bar_beats: float | None, staves: int, targets: dict[int, int] | None = None) -> list[Piece]:
    """Every band read on its own, then the bad ones again."""
    kind = crops[0].kind
    contexts = [contextvars.copy_context() for _ in crops]
    with timed(f"{kind}_read") as note, ThreadPoolExecutor(max_workers=min(len(crops), READS_AT_ONCE)) as pool:
        pieces = list(pool.map(lambda c, crop: c.run(_read_crop, crop, settings, bar_beats, staves), contexts, crops))
        note["crops"] = len(pieces)
    with timed(f"{kind}_reread"):
        reread_bad_bars(pieces, crops, page, settings, bar_beats, targets, staves=staves, retry_unread=True)
    for p in pieces:
        p.kept = p.musicxml is not None and p.bars > 0 and p.from_tag == p.tag  # a reading that cannot be tied to its band is not used
        log_event(f"{kind}_system", tag=p.tag, top=p.top, bars=p.bars, full_bars=p.full_bars, target=(targets or {}).get(p.tag), notes=p.notes, parts=p.parts,
                  clef_printed=p.clef_printed, from_tag=p.from_tag, kept=p.kept)
    return pieces


def read_rows(img: Image.Image, settings: Settings, clef_name: str | None = "bass", bar_beats: float | None = None, with_solo: bool = True,
              staves: list[dict] | None = None, good: dict[int, int] | None = None, page_rows_read: int = 0) -> dict[str, dict[int, str]] | None:
    """A page with a piano, and maybe a solo line above it (`with_solo`), cut into its rows. homr finds the staves; every system is cut into the solo and
    the piano along paths that go round the notes (cuts.py), or, when a solo staff can't be seen, along lines parallel to the staff lines. The solo is
    read as a single staff, the piano as a grand staff. Returns {"piano": {row: musicxml}, "solo": {row: musicxml}} with the rows that could be read,
    "" for the solo of a row that is printed without one
    (best.py puts them together with the reading of the whole page), or None if the page can't be cut.
    `staves`: where they are, if the first reading noted it. `good`: {row: bars} of the rows the reading of the whole page got right, out of its
    `page_rows_read` rows. They aren't read again, and are left out of the answer, as long as the page is cut into that many rows too."""
    page = prepare(img) if settings.prepare_pages else img
    trace.save("page-split.jpg", page)
    rows, by = page_rows(page, whole_staves(find_staves(page, settings) if staves is None else staves))
    groups = [g for g in rows if len(g) >= 2]
    good = good if good and len(groups) == len(rows) == page_rows_read else {}  # a page cut another way: its rows can't be matched
    solo, piano = solo_bands(rows, page.size[0]) if with_solo else [], piano_bands(rows, page.size[0])
    log_event("system_groups", staves_per_system=[len(g) for g in rows], by=by, solo_bands=len(solo), piano_bands=len(piano))
    if with_solo and len(solo) == len(piano):  # where each system was cut, and whether the note reader saw its solo staff at all (it finds most by the gap above the piano)
        log_event("bands_cut", systems=[{"tag": i + 1, "solo_staff_seen": len(g) >= 3, "staff_space": round(g[-1]["unit"], 1), "solo_height": round(((a[2] - a[0]) + (a[3] - a[1])) / 2),
                                         "piano_height": round(((b[2] - b[0]) + (b[3] - b[1])) / 2)} for i, (g, a, b) in enumerate(zip(groups, solo, piano))])
    if not piano or (with_solo and len(solo) != len(piano)):
        log_event("split_failed", reason="no piano was found" if not piano else f"{len(solo)} solo bands and {len(piano)} piano bands")
        return None
    paths = band_paths(page, rows, with_solo)
    if paths and paths[0] and not with_solo:
        log_event("solo_line_found", systems=len(paths[0]))
        with_solo, clef_name = True, None  # the clef Claude named may be the piano's

    told: dict[tuple[str, int], list] = {}
    for i, g in enumerate(groups):
        upper = g[-2]
        told["piano", i + 1] = [starts.of_staff(st) for st in g[-2:]]
        above = (groups[i - 1][-1]["bl"] + upper["unit"]) if i else 0.0
        told["solo", i + 1] = [starts.of_staff(g[-3]) if len(g) >= 3 else starts.between(upper["min_x"], above, upper["tl"] - upper["unit"])]
    starts.rows(told)

    def crops_of(kind: str, bands: list, along: list | None) -> list[Crop]:
        if along:
            return [make_path_crop(page, i + 1, path, kind) for i, path in enumerate(along) if path and i + 1 not in good]
        return [c for i, e in enumerate(bands) if i + 1 not in good and (c := make_band_crop(page, i + 1, e, kind=kind)) is not None]

    read = {"piano": _read_bands(crops_of("piano", piano, paths and paths[1]), page, settings, bar_beats, 2)}
    if with_solo:
        targets = {p.tag: p.bars for p in read["piano"] if p.kept}
        bands = crops_of("solo", solo, paths and paths[0])
        solos = _read_bands(bands, page, settings, bar_beats, 1, targets) if bands else []
        log_event("solo_and_piano_compared", systems=[{"tag": p.tag, "solo_bars": p.bars, "piano_bars": targets.get(p.tag), "match": p.bars == targets.get(p.tag),
                                                       "solo_wrong_bars": p.bars - p.full_bars} for p in solos])
        continue_clefs([p for p in solos if p.kept], clef_name)
        read["solo"] = solos
    found = {kind: {p.tag: p.musicxml for p in pieces if p.kept} for kind, pieces in read.items()}
    if with_solo and paths:
        found["solo"].update({i + 1: "" for i, path in enumerate(paths[0]) if path is None and i + 1 not in good})
    if good:
        log_event("rows_left_as_read", rows=sorted(good))
    return found


def _verify(pieces: list[Piece], kept: list[Piece], bars: int) -> tuple[list[str], bool]:
    """The end-of-run check that the readings went back in the order of the page. Returns (what was checked, all passed)."""
    checks, ok = [], True

    def check(name: str, passed: bool) -> None:
        nonlocal ok
        ok = ok and passed
        checks.append(f"{name}: {'ok' if passed else 'FAILED'}")

    check("every tag used once, 1..N", sorted(p.tag for p in pieces) == list(range(1, len(pieces) + 1)))
    check("each reading came from the crop that carries its tag", all(p.from_tag == p.tag for p in pieces if p.musicxml is not None))
    check("crops run top to bottom with their tags", all(a.top < b.top for a, b in zip(pieces, pieces[1:])))
    check("stitched in tag order", [p.tag for p in kept] == sorted(p.tag for p in kept))
    check("bars run on without a gap", all(a.last_bar + 1 == b.first_bar for a, b in zip(kept, kept[1:])) and bars == (kept[-1].last_bar or 0))
    return checks, ok
