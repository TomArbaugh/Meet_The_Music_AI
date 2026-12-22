"""Read a page one system at a time, then put the systems back together in order.

This is the fall back for a page whose bar count came out wrong (Claude counted the bars on the page; the first reading found a
different number). It costs one extra homr run to find the staves plus one run per system, so it is not the first choice.

  1. homr finds where the staves are (nothing is read yet).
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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from music21 import converter, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter
from PIL import Image, ImageOps

from . import omr
from .config import Settings
from .errors import AppError, ErrorCode
from .logging_setup import log_event, timed
from .prepare import prepare



@dataclass
class Crop:
    tag: int  # 1 is the top staff of the page
    top: int
    bottom: int
    image: Image.Image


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
            subprocess.run(omr._homr_command(settings, path), capture_output=True, text=True, timeout=settings.homr_timeout_s, cwd=tmp, env=env)
        except subprocess.TimeoutExpired as exc:
            raise AppError(ErrorCode.OMR_TIMEOUT, "Reading the music took too long.") from exc
        if not sidecar.exists():
            return []
        found = json.loads(sidecar.read_text(encoding="utf-8"))
    sx, sy = img.size[0] / found["image_w"], img.size[1] / found["image_h"]
    return [
        {"min_x": b["min_x"] * sx, "max_x": b["max_x"] * sx, "min_y": b["min_y"] * sy, "max_y": b["max_y"] * sy}
        for b in found["staffs"]
    ]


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
_PROCESSING = re.compile(r"Processing\s+\S*system-(\d+)\.png")


def _read_crop(crop: Crop, settings: Settings, bar_beats: float | None = None) -> Piece:
    piece = Piece(tag=crop.tag, top=crop.top)
    with tempfile.TemporaryDirectory(prefix="mt-system-") as tmp:
        path = Path(tmp) / f"system-{crop.tag:02d}.png"  # the tag is in the file name homr is given
        path.write_bytes(omr.to_png_bytes(crop.image))
        env = {**os.environ, "MT_STAVES_PER_SYSTEM": "1"}
        try:
            proc = subprocess.run(omr._homr_command(settings, path), capture_output=True, text=True, timeout=settings.homr_timeout_s, cwd=tmp, env=env)
        except subprocess.TimeoutExpired as exc:
            raise AppError(ErrorCode.OMR_TIMEOUT, "Reading the music took too long.") from exc
        said = _PROCESSING.findall(proc.stdout + proc.stderr)
        piece.from_tag = int(said[-1]) if said else None
        xml_path = path.with_suffix(".musicxml")
        if proc.returncode != 0 or not xml_path.exists():
            return piece
        piece.musicxml = xml_path.read_text(encoding="utf-8")
    score = converter.parse(piece.musicxml)
    parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
    piece.parts = len(parts)
    main = max(parts, key=lambda p: len(p.recurse().notes))
    bars = list(main.getElementsByClass(stream.Measure))
    piece.bars = len(bars)
    piece.notes = len(main.recurse().notes)
    # A full bar is one that fills the time signature Claude read from the photo (or, with none, the one homr read for that crop).
    piece.full_bars = sum(1 for m in bars if abs(m.duration.quarterLength - (bar_beats or m.barDuration.quarterLength)) < 1e-6)
    return piece


def _stitch(pieces: list[Piece]) -> tuple[str, int]:
    out = stream.Part()
    number = 0
    for piece in pieces:
        score = converter.parse(piece.musicxml)
        parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
        main = max(parts, key=lambda p: len(p.recurse().notes))
        piece.first_bar = number + 1
        for m in main.getElementsByClass(stream.Measure):
            number += 1
            bar = copy.deepcopy(m)
            bar.number = number
            out.append(bar)
        piece.last_bar = number
    return GeneralObjectExporter(stream.Score([out])).parse().decode("utf-8"), number


def read_by_systems(img: Image.Image, settings: Settings, bar_beats: float | None = None, staves: list[dict] | None = None) -> SystemsResult | None:
    """The page read system by system and put back together, or None if no staves could be found or nothing could be read.
    `img` is the page the reader works on (turned upright). `bar_beats` is the length of a bar in quarter notes from the time
    signature Claude read (4 for 4/4); a crop with no bar of that length is not music and is left out."""
    with timed("systems_find") as note:
        page = prepare(img) if settings.prepare_pages else img
        staves = find_staves(page, settings) if staves is None else staves
        note["staves"] = len(staves)
    if not staves:
        return None
    crops = make_crops(page, staves)
    contexts = [contextvars.copy_context() for _ in crops]
    with timed("systems_read") as note, ThreadPoolExecutor(max_workers=min(len(crops), 4)) as pool:
        pieces = list(pool.map(lambda c, crop: c.run(_read_crop, crop, settings, bar_beats), contexts, crops))
        note["crops"] = len(pieces)
    for p in pieces:
        p.kept = p.musicxml is not None and p.full_bars > 0
        log_event("system", tag=p.tag, top=p.top, bars=p.bars, full_bars=p.full_bars, notes=p.notes, parts=p.parts, from_tag=p.from_tag, kept=p.kept)
    kept = sorted((p for p in pieces if p.kept), key=lambda p: p.tag)
    if not kept:
        return None
    xml, bars = _stitch(kept)
    checks, ok = _verify(pieces, kept, bars)
    log_event("systems_order", ok=ok, checks=checks, order=[[p.tag, p.first_bar, p.last_bar] for p in kept])
    return SystemsResult(musicxml=xml, bars=bars, pieces=pieces, order_ok=ok, order_checks=checks)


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
