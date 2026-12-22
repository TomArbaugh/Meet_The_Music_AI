"""The page's layout, as read from the photo, replaces what the note reader guessed.

The vision model reads what is printed at the start of the first staff (clef, key signature, time signature, staves per system).
The note reader (homr) reads the notes. Where the two disagree about the layout, the photo wins and the note is shown to the person:

- clef: every note was decoded under the clef homr guessed, so its position on the staff is right and its name is not. Each note is
  moved by the difference between the two clefs, then the clef is replaced.
- key signature: replaced. The notes are not touched.
- time signature: replaced. Note lengths are not touched.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from music21 import clef, converter, key, meter, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter

CLEFS = {"treble": clef.TrebleClef, "bass": clef.BassClef, "alto": clef.AltoClef, "tenor": clef.TenorClef}
_STEPS = "CDEFGAB"


@dataclass
class Layout:
    clef: str | None = None
    sharps: int | None = None
    time: tuple[int, int] | None = None


def parse_time(text: str | None) -> tuple[int, int] | None:
    if not text:
        return None
    t = text.strip().lower()
    if t in ("c", "common", "common time"):
        return 4, 4
    if t in ("cut", "c|", "¢", "alla breve", "cut time"):
        return 2, 2
    m = re.fullmatch(r"(\d{1,2})\s*/\s*(\d{1,2})", t)
    if m and int(m[2]) in (1, 2, 4, 8, 16) and 1 <= int(m[1]) <= 16:
        return int(m[1]), int(m[2])
    return None


def from_reading(reading) -> Layout:
    one_staff = reading.staves_per_system in (None, 1)
    # On a page with several staves each can print its own key signature (a solo part written in another key), so the one read
    # from the first staff is not imposed on all of them.
    sharps = reading.key_sharps if one_staff and reading.key_sharps is not None and -7 <= reading.key_sharps <= 7 else None
    # The clef read is the first staff's. It is imposed only on a single-line page: on a piano page the staves have different clefs.
    clef_name = reading.clef if reading.staves_per_system in (None, 1) else None
    return Layout(clef_name, sharps, parse_time(reading.time_signature))


def fitting_time(xml: str, said: tuple[int, int] | None) -> tuple[int, int] | None:
    """Claude's time signature, or the note reader's if more of the bars add up to that one. None (none printed) stays None."""
    if said is None:
        return None
    score = converter.parse(xml)
    lengths = [float(m.highestTime) for m in score.recurse().getElementsByClass(stream.Measure)]
    read = [(t.numerator, t.denominator) for t in score.recurse().getElementsByClass(meter.TimeSignature)]

    def fits(t: tuple[int, int]) -> int:
        return sum(abs(n - t[0] * 4 / t[1]) < 0.01 for n in lengths)

    return max([said, *read], key=fits)  # the first of equals: Claude's


def _clef_name(c: clef.Clef) -> str:
    return {"G": "treble", "F": "bass", "C": "alto" if getattr(c, "line", 3) == 3 else "tenor"}.get(c.sign, c.sign)


def closing_clef(xml: str) -> str | None:
    """The clef in force at the end of the music's first part: the one a line with no printed clef carries on with."""
    score = converter.parse(xml)
    part = score.parts[0] if hasattr(score, "parts") and len(score.parts) else score
    clefs = sorted(part.recurse().getElementsByClass(clef.Clef), key=lambda c: c.getOffsetInHierarchy(part))
    name = _clef_name(clefs[-1]) if clefs else None
    return name if name in CLEFS else None


def _key_text(sharps: int) -> str:
    return "no sharps or flats" if sharps == 0 else f"{abs(sharps)} {'sharp' if sharps > 0 else 'flat'}{'s' if abs(sharps) != 1 else ''}"


def _move(p, steps: int) -> None:
    dnn = p.diatonicNoteNum + steps
    p.step = _STEPS[(dnn - 1) % 7]
    p.octave = (dnn - 1) // 7  # the sharp or flat stays on the note


def apply_layout(xml: str, layout: Layout) -> tuple[str, list[str]]:
    """(the music with the layout applied, a plain-words note for each thing that was changed)."""
    if layout.clef is None and layout.sharps is None and layout.time is None:
        return xml, []
    score = converter.parse(xml)
    notes_made: list[str] = []
    for part in (score.parts if hasattr(score, "parts") and len(score.parts) else [score]):
        measures = list(part.getElementsByClass(stream.Measure))
        if not measures:
            continue
        first = measures[0]

        if layout.clef is not None:
            # The page's clef is the one the first staff opens with. It is imposed on that opening clef only: a clef sign printed
            # later in the line (bass, a few notes in treble, bass again) is a change the page makes, and it stays as homr read it.
            want = CLEFS[layout.clef]()
            clefs = sorted(part.recurse().getElementsByClass(clef.Clef), key=lambda c: c.getOffsetInHierarchy(part))
            opening = clefs[0] if clefs else None
            moved = 0
            if opening is None:
                first.insert(0, want)
                notes_made.append(f"clef: the note reader had none, the page has {layout.clef}")
            elif _clef_name(opening) != layout.clef:
                for n in part.recurse().notes:
                    if n.getContextByClass(clef.Clef) is opening:
                        for p in n.pitches:
                            _move(p, want.lowestLine - opening.lowestLine)
                        moved += 1
                site = opening.activeSite
                site.replace(opening, want)
                notes_made.append(f"clef: the note reader had {_clef_name(opening)} at the start, the page has {layout.clef}"
                                  + (f" ({moved} notes moved to match)" if moved else ""))

        if layout.time is not None:
            old = {t.ratioString for t in part.recurse().getElementsByClass(meter.TimeSignature)}
            want_t = meter.TimeSignature(f"{layout.time[0]}/{layout.time[1]}")
            for t in list(part.recurse().getElementsByClass(meter.TimeSignature)):
                t.activeSite.remove(t)
            first.insert(0, want_t)
            if old != {want_t.ratioString}:
                notes_made.append(f"time signature: the note reader had {' and '.join(sorted(old)) or 'none'}, the page has {want_t.ratioString}")

        if layout.sharps is not None:
            old_sigs = {k.sharps for k in part.recurse().getElementsByClass(key.KeySignature)}
            for k in list(part.recurse().getElementsByClass(key.KeySignature)):
                k.activeSite.remove(k)
            first.insert(0, key.KeySignature(layout.sharps))
            if old_sigs != {layout.sharps}:
                notes_made.append(f"key signature: the note reader had {' and '.join(_key_text(s) for s in sorted(old_sigs)) or 'none'}, "
                                  f"the page has {_key_text(layout.sharps)}")
    return GeneralObjectExporter(score).parse().decode("utf-8"), notes_made
