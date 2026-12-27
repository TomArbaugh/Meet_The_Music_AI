"""The page's layout, as read from the photo, replaces what the note reader guessed.

The vision model reads what is printed at the start of the first staff (clef, key signature, time signature, staves per system).
The note reader (homr) reads the notes. Where the two disagree about the layout, the photo wins and the note is shown to the person:

- clef: every note was decoded under the clef homr guessed, so its position on the staff is right and its name is not. Each note is
  moved by the difference between the two clefs, then the clef is replaced.
- key signature: replaced. The notes are not touched.
- time signature: the one the bars add up to (fitting_time), Claude's when it fits as well as any. Note lengths are not touched.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from music21 import clef, converter, key, meter, pitch, stream
from music21 import layout as music21_layout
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


# The usual time signature for a bar of this many quarter notes, when neither reader named one that fits.
_USUAL_TIME = {2: (2, 4), 3: (3, 4), 4: (4, 4), 5: (5, 4)}


def fitting_time(xml: str, said: tuple[int, int] | None) -> tuple[int, int] | None:
    """The time signature to use. What the bars add up to comes first: the signature the most bars fill, whether Claude read it from
    the page (`said`), the note reader read it, or most of the bars simply have that length.

    Adding up can't tell 4/4 from 2/2 (both hold four quarter notes), so there the page decides. The note reader often takes a
    printed 4/4 for 2/2, so its 2/2 only counts when Claude read it too; otherwise the music is taken as 4/4.

    None means "leave the note reader's signatures": Claude read none and they already fit at least as well (the music may change meter)."""
    score = converter.parse(xml)  # kept in a name: bars only know their time signature while the score they sit in is still in memory
    measures = list(score.recurse().getElementsByClass(stream.Measure))
    bars = [(m, float(m.highestTime)) for m in measures if m.highestTime > 0]
    read = [(t.numerator, t.denominator) for m in measures for t in m.getElementsByClass(meter.TimeSignature)]

    def length(t: tuple[int, int]) -> float:
        return t[0] * 4 / t[1]

    def fits(t: tuple[int, int]) -> int:
        return sum(abs(n - length(t)) < 0.01 for _, n in bars)

    choices = ([said] if said else []) + [(4, 4) if t == (2, 2) else t for t in read]
    usual = [t for beats, t in _USUAL_TIME.items() if fits(t) * 2 > len(bars)]  # only when more than half the bars agree
    choices += usual
    if not choices:
        return None
    best = max(choices, key=fits)  # the first of equals: Claude's, then the note reader's
    if said is None and len({length(t) for t in read}) > 1:
        as_read = sum(abs(n - m.getContextByClass(meter.TimeSignature).barDuration.quarterLength) < 0.01
                      for m, n in bars if m.getContextByClass(meter.TimeSignature) is not None)
        if as_read >= fits(best):
            return None
    return best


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


def _two_keys(measures: list[stream.Measure], sharps: int) -> list[tuple[int, int]] | None:
    """[(bar counted from 0, sharps), ...] for a page with a second key signature partway down, such as another song under the first; None if
    it has one key. A signature misread on a single line doesn't count: each key must hold for two lines or more, and be read at the start of a
    line. If neither is the one Claude read from the page (`sharps`), both must hold for three."""
    lines: list[tuple[int, int]] = []  # (first bar, the signature it is under)
    now = None
    for i, m in enumerate(measures):
        starts = i == 0 or any(s.isNew for s in m.getElementsByClass(music21_layout.SystemLayout))
        read = [k.sharps for k in m.getElementsByClass(key.KeySignature)]
        if read and not starts and read[-1] != now:
            return None
        now = read[-1] if read else now
        if starts:
            lines.append((i, now))
    signs = [s for _, s in lines]
    for i in range(1, len(signs) - 1):
        if signs[i - 1] == signs[i + 1]:
            signs[i] = signs[i - 1]
    changes = [i for i in range(1, len(signs)) if signs[i] != signs[i - 1]]
    if len(changes) != 1 or None in signs:
        return None
    at = changes[0]
    if min(at, len(signs) - at) < (2 if sharps in signs else 3):
        return None
    return [(0, signs[0]), (lines[at][0], signs[-1])]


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
            keys = _two_keys(measures, layout.sharps) or [(0, layout.sharps)]
            for k in list(part.recurse().getElementsByClass(key.KeySignature)):
                k.activeSite.remove(k)
            for bar, sharps in keys:
                measures[bar].insert(0, key.KeySignature(sharps))
            if old_sigs != {s for _, s in keys}:
                notes_made.append(f"key signature: the note reader had {' and '.join(_key_text(s) for s in sorted(old_sigs)) or 'none'}, "
                                  f"the page has {' and then '.join(_key_text(s) for _, s in keys)}")
    return GeneralObjectExporter(score).parse().decode("utf-8"), notes_made


# --- Used by the double check (recheck.py), one staff at a time ---------------------------------------------------------------------


def _starts_line(c: clef.Clef) -> bool:
    m = c.getContextByClass(stream.Measure)
    return m is not None and c.getOffsetInHierarchy(m) == 0 and any(x.isNew for x in m.getElementsByClass(music21_layout.SystemLayout))


def set_opening_clef(part: stream.Part, name: str, every_line: bool = False) -> bool:
    """Replaces the clef a staff opens with and moves the notes under it to match. A clef change printed later stays. `every_line` (a page with one
    staff to a row): the same wrong clef at the start of any later line goes too."""
    want = CLEFS[name]()
    opening = min(part.recurse().getElementsByClass(clef.Clef), key=lambda c: c.getOffsetInHierarchy(part), default=None)
    if opening is None:
        first = next(iter(part.getElementsByClass(stream.Measure)), None)
        if first is not None:
            first.insert(0, want)
        return first is not None
    was = _clef_name(opening)
    if was == name:
        return False
    # A clef repeated at the start of a later line is the same misreading, up to the first real change (or on every line).
    wrong, changed = [], False
    for c in sorted(part.recurse().getElementsByClass(clef.Clef), key=lambda c: c.getOffsetInHierarchy(part)):
        if _clef_name(c) != was:
            changed = True
        elif not changed or (every_line and _starts_line(c)):
            wrong.append(c)
    under = [n for n in part.recurse().notes if any(n.getContextByClass(clef.Clef) is c for c in wrong)]
    for n in under:
        for p in n.pitches:
            _move(p, want.lowestLine - opening.lowestLine)
    for c in wrong:
        c.activeSite.replace(c, CLEFS[name]())
    return True


def _altered(sharps: int) -> dict[str, int]:
    return dict.fromkeys("FCGDAEB"[:sharps], 1) if sharps > 0 else dict.fromkeys("BEADGCF"[:-sharps], -1) if sharps < 0 else {}


def set_key(part: stream.Part, sharps: int) -> bool:
    """One key signature for the whole staff. A note that only had what the old signature gave it gets what the new one gives; a note with a
    sharp, flat or natural of its own keeps it."""
    signs = list(part.recurse().getElementsByClass(key.KeySignature))
    if signs and all(k.sharps == sharps for k in signs):
        return False
    now = _altered(sharps)
    changes = []
    for n in part.recurse().notes:
        sign = n.getContextByClass(key.KeySignature)
        was = _altered(sign.sharps if sign is not None else 0)
        for p in n.pitches:
            before, after = was.get(p.step, 0), now.get(p.step, 0)
            alter = p.accidental.alter if p.accidental is not None else 0
            own = alter == 0 and p.accidental is not None and p.accidental.displayStatus is True  # a printed natural
            if before != after and alter == before and not own:
                changes.append((p, after))
    for p, after in changes:
        p.accidental = pitch.Accidental(after) if after else None
    for k in signs:
        k.activeSite.remove(k)
    first = next(iter(part.getElementsByClass(stream.Measure)), None)
    if first is not None:
        first.insert(0, key.KeySignature(sharps))
    return True


def set_time(part: stream.Part, time: tuple[int, int]) -> None:
    """One time signature for the whole staff. The note lengths are not touched."""
    for t in list(part.recurse().getElementsByClass(meter.TimeSignature)):
        t.activeSite.remove(t)
    first = next(iter(part.getElementsByClass(stream.Measure)), None)
    if first is not None:
        first.insert(0, meter.TimeSignature(f"{time[0]}/{time[1]}"))
