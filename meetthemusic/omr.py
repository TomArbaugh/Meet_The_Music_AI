"""Optical music recognition with homr, run as a subprocess.

A subprocess gives a hard timeout and keeps a crash in the OMR models from taking down the
API process. homr writes <name>.musicxml next to the input image.
"""
from __future__ import annotations

import contextvars
import re
import os
import json
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from .analysis import parse_musicxml, reading_quality
from .prepare import prepare
from .config import Settings
from .errors import AppError, ErrorCode
from . import progress, starts, trace
from .logging_setup import log_event, timed
from .orientation import axis_candidates, rotate
from .validation import to_png_bytes

_STAFFS_RE = re.compile(r"Found (\d+) staffs")


@dataclass
class OmrAttempt:
    rotation: int
    musicxml: str | None
    staffs: int
    measures: int = 0
    notes: int = 0
    wrong_ratio: float = 1.0
    error: str | None = None
    printed: dict | None = None  # the clef and key homr saw printed at the start of a single-line page
    key_guess: int | None = None  # the key it read there without being sure anything is printed
    staves: dict | None = None  # where every staff on the page is, for cutting it into rows (systems.placed)

    @property
    def usable(self) -> bool:
        return self.musicxml is not None and self.notes > 0


@dataclass
class OmrResult:
    musicxml: str
    rotation: int  # total degrees CCW applied to the normalized upload
    staffs: int
    upright_image: Image.Image
    attempts: list[OmrAttempt] = field(default_factory=list)
    printed: dict | None = None
    key_guess: int | None = None
    staves: dict | None = None


_TELLING = ("Staff ", "Staffs ", "Staves:", "Systems after", "Found ", "No staffs", "Time signature", "homr_run:", "Traceback")


def log_homr(call: str, output: str, returncode: int, **fields) -> None:
    """What homr itself said: the staves it found, the clef and key it used on each, where it put the key back. All of it goes to a file
    when files are kept."""
    lines = [line.strip() for line in output.splitlines() if line.strip().startswith(_TELLING)]
    log_event("homr_output", call=call, returncode=returncode, lines=[line[:300] for line in lines][:80], tail=output[-800:] if returncode else None,
              file=trace.save(f"homr-{call}.log", output), **fields)


def _homr_command(settings: Settings, path: Path) -> list[str]:
    """homr via homr_run.py (keeps the clef across staves that print none), using the python next to homr."""
    python = Path(settings.homr_bin).with_name("python")
    if not python.exists():
        return [settings.homr_bin, str(path)]
    return [str(python), str(Path(__file__).with_name("homr_run.py")), str(path)]


def run_homr(img: Image.Image, settings: Settings, staves: int | None = None, page_layout: dict | None = None, rotation: int = 0) -> tuple[str | None, int, str, dict | None, dict | None]:
    """Run homr on one image. Returns (musicxml or None, staffs found, log tail, printed layout, where every staff is, as homr_run.py writes it). `staves` is the number of staves per system
    the page has (read from the photo); 1 tells homr not to pair staves into grand staves. `page_layout` (single-line pages only) is the
    clef and key Claude read; homr then puts back the sharps and flats it forgot, and what it saw printed is returned too."""
    with tempfile.TemporaryDirectory(prefix="mt-omr-") as tmp:
        path = Path(tmp) / "page.png"
        path.write_bytes(to_png_bytes(img))
        report, everything = Path(tmp) / "layout.json", Path(tmp) / "all-staves.json"
        try:
            started = time.perf_counter()
            proc = progress.run(
                _homr_command(settings, path),
                timeout=settings.homr_timeout_s,
                cwd=tmp,
                env={**os.environ, "MT_ALL_STAVES_JSON": str(everything), **starts.for_page(rotation), **({"MT_STAVES_PER_SYSTEM": str(staves)} if staves else {}),
                     **({"MT_PAGE_LAYOUT": json.dumps(page_layout), "MT_LAYOUT_JSON": str(report)} if page_layout else {})},
            )
        except subprocess.TimeoutExpired as exc:
            raise AppError(ErrorCode.OMR_TIMEOUT, "Reading the music took too long.") from exc
        except FileNotFoundError as exc:
            raise AppError(ErrorCode.INTERNAL, "The music reader (homr) is not installed.") from exc
        output = proc.stdout + proc.stderr
        log_homr("page", output, proc.returncode, duration_ms=round((time.perf_counter() - started) * 1000))
        staffs = max((int(n) for n in _STAFFS_RE.findall(output)), default=0)
        xml_path = path.with_suffix(".musicxml")
        xml = xml_path.read_text(encoding="utf-8") if proc.returncode == 0 and xml_path.exists() else None
        printed = json.loads(report.read_text(encoding="utf-8")) if report.exists() else None
        found = json.loads(everything.read_text(encoding="utf-8")) if everything.exists() else None
        return xml, staffs, output[-2000:], printed, found


def _attempt(img: Image.Image, rotation: int, settings: Settings, staves: int | None = None, page_layout: dict | None = None) -> OmrAttempt:
    with timed("omr_attempt", rotation=rotation) as log:
        page = prepare(img) if settings.prepare_pages else img
        trace.save(f"page-{rotation}.jpg", page)
        xml, staffs, tail, printed, found = run_homr(page, settings, staves, page_layout, rotation)
        trace.save(f"page-{rotation}.musicxml", xml)
        guess = (printed or {}).get("key_guess")
        attempt = OmrAttempt(rotation=rotation, musicxml=xml, staffs=staffs, printed=printed if guess is None else None, key_guess=guess, staves=found)
        if xml is None:
            attempt.error = "no staffs found" if "No staffs found" in tail else "homr failed"
        else:
            try:
                score = parse_musicxml(xml)
                q = reading_quality(score)
                attempt.measures, attempt.wrong_ratio = q.measures, q.wrong_ratio
                attempt.notes = len(score.flatten().notes)
            except Exception as exc:  # noqa: BLE001 - unparseable output counts as a failed attempt
                attempt.error = f"unparseable output ({type(exc).__name__})"
                attempt.musicxml = None
        log.update(staffs=staffs, measures=attempt.measures, notes=attempt.notes, wrong_ratio=round(attempt.wrong_ratio, 3),
                   attempt_error=attempt.error)
    return attempt


def _better(a: OmrAttempt, b: OmrAttempt) -> OmrAttempt:
    if not a.usable:
        return b
    if not b.usable:
        return a
    # Fewer badly-timed measures wins; more staffs found breaks near-ties.
    if abs(a.wrong_ratio - b.wrong_ratio) > 0.05:
        return a if a.wrong_ratio < b.wrong_ratio else b
    return a if a.staffs >= b.staffs else b


def _run_all(img: Image.Image, rotations: list[int], settings: Settings, staves: int | None = None, page_layout: dict | None = None) -> list[OmrAttempt]:
    rotations = list(dict.fromkeys(r % 360 for r in rotations))
    # Each worker runs in a copy of this context, so its log lines keep the request_id.
    contexts = [contextvars.copy_context() for _ in rotations]
    with ThreadPoolExecutor(max_workers=min(len(rotations), 4)) as pool:
        return list(pool.map(lambda c, r: c.run(_attempt, rotate(img, r), r, settings, staves, page_layout), contexts, rotations))


def read_music(img: Image.Image, settings: Settings, upside_down_hint: bool | None = None, staves: int | None = None, page_layout: dict | None = None,
               axes: list[int] | None = None) -> OmrResult:
    """Fix orientation, run homr, and keep the best reading.

    `upside_down_hint` comes from Claude vision; None means unknown. A flipped page can still
    give plausible-looking measures (Phase 1 test: 8% vs 2% bad measures), so without a hint
    both orientations are read, in parallel, and compared. Pages whose axis is ambiguous
    (charts with many vertical lines) are also read sideways.
    `axes`: the rotations to try, when the caller already knows the page's axis. A picture cut short
    (the first song only) can look sideways or ambiguous to the axis check, which is then wrong.
    """
    if axes is None:
        axes = axis_candidates(img)
    if upside_down_hint is None:
        attempts = _run_all(img, [a + flip for a in axes for flip in (0, 180)], settings, staves, page_layout)
    else:
        attempts = _run_all(img, [a + (180 if upside_down_hint else 0) for a in axes], settings, staves, page_layout)
    best = attempts[0]
    for other in attempts[1:]:
        best = _better(best, other)
    if upside_down_hint is not None and (not best.usable or best.wrong_ratio > settings.flip_retry_threshold):
        # The hint may be wrong: try the flipped reading too.
        flipped = _run_all(img, [a.rotation + 180 for a in attempts], settings, staves, page_layout)
        attempts += flipped
        for other in flipped:
            best = _better(best, other)

    if not best.usable:
        raise AppError(
            ErrorCode.OMR_FAILED,
            "No music could be read from this photo. Try a flat page, even lighting, and one page per photo.",
            {"attempts": [{"rotation": a.rotation, "error": a.error, "notes": a.notes} for a in attempts]},
        )
    log_event("omr_chosen", rotation=best.rotation, axes=axes, upside_down_hint=upside_down_hint, wrong_ratio=round(best.wrong_ratio, 3),
              others=[{"rotation": a.rotation, "measures": a.measures, "wrong_ratio": round(a.wrong_ratio, 3), "error": a.error} for a in attempts if a is not best])
    return OmrResult(
        musicxml=best.musicxml,
        rotation=best.rotation,
        staffs=best.staffs,
        upright_image=rotate(img, best.rotation),
        attempts=attempts,
        printed=best.printed,
        key_guess=best.key_guess,
        staves=best.staves,
    )
