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
    edges: tuple[float, float, float, float] | None = None  # the band's upper edge and lower edge, each as its y at the page's left and right sides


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


def make_band_crop(page: Image.Image, tag: int, edges: tuple[float, float, float, float]) -> Crop | None:
    image = cut_band(page, edges)
    return None if image is None else Crop(tag=tag, top=int((edges[0] + edges[1]) / 2), bottom=int((edges[2] + edges[3]) / 2), image=image, edges=edges)
_PROCESSING = re.compile(r"Processing\s+\S*system-(\d+)\.png")


def _read_crop(crop: Crop, settings: Settings, bar_beats: float | None = None, staves: int = 1) -> Piece:
    piece = Piece(tag=crop.tag, top=crop.top)
    with tempfile.TemporaryDirectory(prefix="mt-system-") as tmp:
        path = Path(tmp) / f"system-{crop.tag:02d}.png"  # the tag is in the file name homr is given
        path.write_bytes(omr.to_png_bytes(crop.image))
        env = {**os.environ, "MT_STAVES_PER_SYSTEM": str(staves)}  # 1: a single staff; 2: a grand staff is kept together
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
    reread_bad_bars(pieces, crops, page, settings, bar_beats)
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


# homr's reading of a band depends on exactly where the cut is made, so a band with a bad bar is cut again a little differently.
RECUTS = ((40, 0), (0, 40), (-40, -30), (-40, 0), (20, 20), (-20, 30))


def reread_bad_bars(pieces: list[Piece], crops: list[Crop], page: Image.Image, settings: Settings, bar_beats: float | None = None, target_bars: int | None = None, staves: int = 1) -> int:
    """Each band that holds bars which don't add up to the time signature is cut again with its top and bottom edges moved a little
    and read again. A new reading replaces the old one only if it has the same number of bars and fewer bad ones. Returns how many
    bands were improved. `target_bars` (the bars the whole line should have, when known) also lets a reading with a different number of
    bars replace the old one if every bar of it fits and the total gets closer to the target."""
    by_tag = {c.tag: c for c in crops}
    improved = 0
    for p in pieces:
        if p.musicxml is None or p.bars <= p.full_bars or p.tag not in by_tag:
            continue
        before, crop = p.bars - p.full_bars, by_tag[p.tag]
        for d_top, d_bottom in RECUTS:
            if crop.edges is not None:
                e = crop.edges
                cut = make_band_crop(page, crop.tag, (e[0] + d_top, e[1] + d_top, e[2] + d_bottom, e[3] + d_bottom))
            else:
                top, bottom = max(0, crop.top + d_top), min(page.size[1], crop.bottom + d_bottom)
                cut = None if bottom - top < 40 else Crop(crop.tag, top, bottom, ImageOps.expand(page.crop((0, top, page.size[0], bottom)), border=(0, PAD_PX, 0, PAD_PX), fill=(255, 255, 255)))
            if cut is None:
                continue
            again = _read_crop(cut, settings, bar_beats, staves)
            bad = again.bars - again.full_bars
            log_event("reread_band", tag=p.tag, recut=[d_top, d_bottom], bars=again.bars, bad_before=before, bad_after=bad if again.musicxml else None)
            total = sum(q.bars for q in pieces if q.musicxml is not None)
            closer = target_bars is not None and bad <= before and abs(total - p.bars + again.bars - target_bars) < abs(total - target_bars)
            if again.musicxml and again.from_tag == p.tag and ((again.bars == p.bars and bad < before) or closer):
                for f in ("bars", "full_bars", "notes", "parts", "musicxml"):
                    setattr(p, f, getattr(again, f))
                before = bad
                improved += 1
                if bad == 0:
                    break
    return improved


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


def _edge(st: dict, which: str, width: float, shift: float = 0.0) -> tuple[float, float]:
    """A staff's top or bottom line, carried across the whole page width (it is slanted), moved by `shift`: (y at the left, y at the right)."""
    y0, y1 = (st["tl"], st["tr"]) if which == "top" else (st["bl"], st["br"])
    slope = (y1 - y0) / max(st["max_x"] - st["min_x"], 1.0)
    return y0 + (0 - st["min_x"]) * slope + shift, y0 + (width - st["min_x"]) * slope + shift


def solo_bands(staves: list[dict], width: float) -> list[tuple[float, float, float, float]]:
    """Where the solo line of each system sits, as a band between two slanted lines: from just under the system above to just over the
    piano's top staff. homr often misses the solo staff (its notes are heavy) but finds the piano's two staves; the last two staves of
    a system are the piano. The cuts run parallel to the staff lines, so a tilted page is cut as cleanly as a level one."""
    bands, previous = [], None
    for g in system_groups(staves):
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


def piano_bands(staves: list[dict], width: float) -> list[tuple[float, float, float, float]]:
    """The piano of each system (its last two staves) as a band between two slanted lines, a little above the upper staff and below
    the lower one. The solo line above is left out."""
    bands = []
    for g in system_groups(staves):
        if len(g) >= 2:
            up, lo = _edge(g[-2], "top", width, -0.5 * g[-2]["unit"]), _edge(g[-1], "bottom", width, 0.8 * g[-1]["unit"])
            bands.append((up[0], up[1], lo[0], lo[1]))
    return bands


def read_solo_line(img: Image.Image, settings: Settings, clef_name: str = "bass", target_bars: int | None = None) -> tuple[str, int] | None:
    """The solo line of a solo-and-piano page, read on its own: each system's solo band is cut out, read by homr as a single
    staff, and the bands are put back in order into one part with the clef Claude read from the page. (musicxml, bars) or None."""
    page = prepare(img) if settings.prepare_pages else img
    bands = solo_bands(find_staves(page, settings), page.size[0])
    return _read_solo_bands(page, bands, settings, clef_name, target_bars) if bands else None


def _read_solo_bands(page: Image.Image, bands: list[tuple[float, float, float, float]], settings: Settings, clef_name: str, target_bars: int | None) -> tuple[str, int] | None:
    from .layout import Layout, apply_layout

    crops = [c for i, e in enumerate(bands) if (c := make_band_crop(page, i + 1, e)) is not None]
    if not crops:
        return None
    contexts = [contextvars.copy_context() for _ in crops]
    with timed("solo_read") as note, ThreadPoolExecutor(max_workers=min(len(crops), 4)) as pool:
        pieces = list(pool.map(lambda c, crop: c.run(_read_crop, crop, settings, None), contexts, crops))
        note["crops"] = len(pieces)
    reread_bad_bars(pieces, crops, page, settings, None, target_bars)
    kept = sorted((p for p in pieces if p.musicxml is not None and p.bars > 0), key=lambda p: p.tag)
    for p in pieces:
        log_event("solo_system", tag=p.tag, top=p.top, bars=p.bars, notes=p.notes, from_tag=p.from_tag, kept=p in kept)
    if not kept or any(p.from_tag != p.tag for p in kept):
        return None  # a reading that cannot be tied to its band is not used
    xml, bars = _stitch(kept)
    xml, _ = apply_layout(xml, Layout(clef=clef_name))  # the opening clef only; later clef changes stay as homr read them
    return xml, bars


def stack_parts(solo_xml: str, piano_xml: str) -> str:
    """One score: the solo part on top, then the piano's parts."""
    solo, piano = converter.parse(solo_xml), converter.parse(piano_xml)
    solo_part = copy.deepcopy(solo.parts[0])
    solo_part.partName = "Solo"
    parts = list(piano.parts) if len(piano.parts) else [piano]
    return GeneralObjectExporter(stream.Score([solo_part, *[copy.deepcopy(p) for p in parts]])).parse().decode("utf-8")


def _stitch_parts(pieces: list[Piece]) -> tuple[str, int]:
    """The piano systems put back in order, part by part (right hand, left hand), bars numbered 1..N. A part with fewer bars than its
    sister in a system is filled out with empty bars so the systems stay lined up."""
    from music21 import note

    scores = [converter.parse(p.musicxml) for p in pieces]
    count = max((len(sc.parts) or 1 for sc in scores), default=0)
    outs = [stream.Part() for _ in range(count)]
    number = 0
    for piece, sc in zip(pieces, scores):
        parts = list(sc.parts) if len(sc.parts) else [sc]
        bars = [list(pt.getElementsByClass(stream.Measure)) for pt in parts]
        width = max(len(b) for b in bars)
        piece.first_bar = number + 1
        for k, out in enumerate(outs):
            mine = bars[k] if k < len(bars) else []
            for n in range(width):
                if n < len(mine):
                    m = copy.deepcopy(mine[n])
                else:
                    m = stream.Measure()
                    m.append(note.Rest(quarterLength=float(bars[0][min(n, len(bars[0]) - 1)].barDuration.quarterLength)))
                m.number = number + n + 1
                out.append(m)
        number += width
        piece.last_bar = number
    return GeneralObjectExporter(stream.Score(outs)).parse().decode("utf-8"), number


def read_solo_and_piano(img: Image.Image, settings: Settings, clef_name: str = "bass"):
    """A solo-and-piano page split from the start along clean lines. homr finds the staves and which way each is slanted; every system
    is cut into the solo band and the piano band along lines parallel to the staff lines, and each band is straightened. The solo
    bands are read as single staves, the piano bands as grand staves, each is put back in order, and the two are stacked.
    Returns (musicxml, solo bars, piano bars, piano parts per band) or None if the page can't be split."""
    page = prepare(img) if settings.prepare_pages else img
    staves = find_staves(page, settings)
    solo, piano = solo_bands(staves, page.size[0]), piano_bands(staves, page.size[0])
    if not solo or not piano:
        return None
    crops = [c for i, e in enumerate(piano) if (c := make_band_crop(page, i + 1, e)) is not None]
    contexts = [contextvars.copy_context() for _ in crops]
    with timed("piano_read") as note, ThreadPoolExecutor(max_workers=min(len(crops), 4)) as pool:
        pieces = list(pool.map(lambda c, crop: c.run(_read_crop, crop, settings, None, 2), contexts, crops))
        note["crops"] = len(pieces)
    reread_bad_bars(pieces, crops, page, settings, None, None, 2)
    kept = sorted((p for p in pieces if p.musicxml is not None and p.bars > 0), key=lambda p: p.tag)
    for p in pieces:
        log_event("piano_system", tag=p.tag, top=p.top, bars=p.bars, notes=p.notes, parts=p.parts, from_tag=p.from_tag, kept=p in kept)
    if not kept or any(p.from_tag != p.tag for p in kept):
        return None
    piano_xml, piano_bars = _stitch_parts(kept)
    solo_read = _read_solo_bands(page, solo, settings, clef_name, piano_bars)
    if solo_read is None:
        return None
    return stack_parts(solo_read[0], piano_xml), solo_read[1], piano_bars, [p.parts for p in kept]


def replace_solo_part(main_xml: str, solo_xml: str) -> str:
    """The page's reading with its first part (the solo line homr read badly) swapped for the separately read solo part. If homr
    found only the piano's two parts, the solo part is added on top."""
    main, solo = converter.parse(main_xml), converter.parse(solo_xml)
    parts = list(main.parts) if len(main.parts) else [main]
    rest = parts[1:] if len(parts) >= 3 else parts
    solo_part = copy.deepcopy(solo.parts[0])
    solo_part.partName = "Solo"
    return GeneralObjectExporter(stream.Score([solo_part, *[copy.deepcopy(p) for p in rest]])).parse().decode("utf-8")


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
