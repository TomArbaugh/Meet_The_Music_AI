"""The page's layout, as read from the photo, replaces what the note reader guessed.

The vision model reads what is printed at the start of the first staff (clef, key signature, time signature, staves per system).
The note reader (homr) reads the notes. Where the two disagree about the layout, the photo wins and the note is shown to the person:

- clef: every note was decoded under the clef homr guessed, so its position on the staff is right and its name is not. Each note is
  moved by the difference between the two clefs, then the clef is replaced.
- key signature: replaced. The notes are not touched. A change partway stays if the notes agree with it (changes.py); so does one of the time signature.
- time signature: the one the bars add up to (fitting_time), Claude's when it fits as well as any. Note lengths are not touched.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from music21 import clef, converter, key, meter, pitch, stream
from music21 import layout as music21_layout
from music21.musicxml.m21ToXml import GeneralObjectExporter

from . import changes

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


_clef_name = changes.clef_name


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


def apply_layout(xml: str, layout: Layout, page: changes.Page | None = None) -> tuple[str, list[str]]:
    """(the music with the layout applied, a plain-words note for each thing that was changed). `page`: the changes partway that are printed."""
    if layout.clef is None and layout.sharps is None and layout.time is None:
        return xml, []
    score = converter.parse(xml)
    notes_made: list[str] = []
    parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
    for part in parts:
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

    notes_made += _apply_signatures(parts, layout.sharps, layout.time, page)
    return GeneralObjectExporter(score).parse().decode("utf-8"), notes_made


def _apply_signatures(parts: list, sharps: int | None, time: tuple[int, int] | None, page: changes.Page | None) -> list[str]:
    """Puts the page's key and time signature on the staves, with the changes partway that the notes agree with (changes.py) and no others."""
    said: list[str] = []
    if time is not None:
        old = {t.ratioString for part in parts for t in part.recurse().getElementsByClass(meter.TimeSignature)}
        new = changes.times(parts, time, page)
        changes.write_times(parts, new)
        names = [f"{a}/{b}" for _, (a, b) in new]
        if old != set(names):
            said.append(f"time signature: the note reader had {' and '.join(sorted(old)) or 'none'}, the page has {' and then '.join(names)}")
    if sharps is not None:
        for staff, part in enumerate(parts):
            old_keys = {k.sharps for k in part.recurse().getElementsByClass(key.KeySignature)}
            now = changes.keys(part, sharps, page, staff)
            changes.write_keys(part, now)
            if old_keys != {s for _, s in now}:
                said.append(f"key signature: the note reader had {' and '.join(_key_text(s) for s in sorted(old_keys)) or 'none'}, "
                            f"the page has {' and then '.join(_key_text(s) for _, s in now)}")
    return said


def drop_unproven_changes(xml: str, page: changes.Page | None = None, printed_keys=None) -> tuple[str, dict]:
    """(the music without the changes of key or time that the notes don't agree with, what was kept and what was dropped). For the signatures that
    apply_layout had nothing to say about, such as the keys of a page with several staves. `printed_keys(staves, lines)`: the key each staff is known to
    start with, or None for one that isn't (starts.keys_of_parts). It opens that staff, whatever the note reader has there: a line where it missed the
    staff is filled with rests, under the key of the staff below."""
    score = converter.parse(xml)
    parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]

    def written(part: stream.Stream, kind: type, value) -> list:
        """[(bar, signature)] where it really changes; the same one written again is no change."""
        out: list = []
        for i, m in enumerate(part.getElementsByClass(stream.Measure)):
            for s in m.getElementsByClass(kind):
                if not out or out[-1][1] != value(s):
                    out.append((i + (s.offset > 0), value(s)))
        return out

    dropped: list[str] = []
    altered = False
    had = [written(p, meter.TimeSignature, lambda t: (t.numerator, t.denominator)) for p in parts]
    times = changes.times(parts, None, page)
    if times and any(h != times for h in had):
        altered = True
        dropped += [f"{a}/{b} at bar {i + 1}" for i, (a, b) in sorted({x for h in had for x in h} - set(times))]
        changes.write_times(parts, times)
    kept_keys = []
    opening = printed_keys(len(parts), len(changes.line_starts(parts))) if printed_keys else [None] * len(parts)
    for k, part in enumerate(parts):
        had_keys, keys = written(part, key.KeySignature, lambda s: s.sharps), changes.keys(part, opening[k], page, k)
        kept_keys.append(keys)
        if keys and had_keys != keys:
            altered = True
            dropped += [f"{_key_text(s)} at bar {i + 1} of staff {k + 1}" for i, s in had_keys if (i, s) not in keys]
            changes.write_keys(part, keys)
    kept = {"times": [[i + 1, f"{a}/{b}"] for i, (a, b) in times], "keys": [[[i + 1, s] for i, s in ks] for ks in kept_keys], "dropped": dropped}
    if not altered:
        return xml, kept
    exporter = GeneralObjectExporter(score)
    exporter.makeNotation = False  # every bar as it is
    return exporter.parse().decode("utf-8"), kept


def drop_unprinted_clefs(xml: str, page: changes.Page) -> tuple[str, list[str]]:
    """(the music without the changes of clef that Claude didn't see on the photo, what was dropped). The notes under one keep their place on the staff, so
    they get the names they have under the clef before it."""
    if page.clefs is None:
        return xml, []
    score = converter.parse(xml)
    parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
    dropped, moves, gone = [], [], []
    for k, part in enumerate(parts):
        now = None
        under: dict[int, list] = {}
        for n in part.recurse().notes:
            if (c := n.getContextByClass(clef.Clef)) is not None:
                under.setdefault(id(c), []).append(n)
        for i, at, c in changes.clefs_of(part):
            name = _clef_name(c)
            if now is None or name == _clef_name(now) or name not in CLEFS or (i, at, k, name) in page.clefs:
                now = c
                continue
            moves += [(p, now.lowestLine - c.lowestLine) for n in under.get(id(c), []) for p in n.pitches]
            gone.append(c)
            dropped.append(f"{name} clef at bar {i + 1} of staff {k + 1}")
    if not gone:
        return xml, []
    for p, steps in moves:
        _move(p, steps)
    for c in gone:
        c.activeSite.remove(c)
    exporter = GeneralObjectExporter(score)
    exporter.makeNotation = False
    return exporter.parse().decode("utf-8"), dropped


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


def set_key(part: stream.Part, sharps: int) -> bool:
    """The key signature of a staff. A note that only had what the old signature gave it gets what the new one gives; a note with a sharp, flat or natural
    of its own keeps it. Changes partway that the notes agree with stay, and so does the opening key when `sharps` is one that the staff changes to."""
    signs = list(part.recurse().getElementsByClass(key.KeySignature))
    if signs and all(k.sharps == sharps for k in signs):
        return False
    own_keys = changes.keys(part, None)
    want = own_keys if len(own_keys) > 1 and sharps in [s for _, s in own_keys] else changes.keys(part, sharps)
    moves = []
    for i, m in enumerate(part.getElementsByClass(stream.Measure)):
        now = changes.altered([s for at, s in want if at <= i][-1])
        for n in m.recurse().notes:
            sign = n.getContextByClass(key.KeySignature)
            was = changes.altered(sign.sharps if sign is not None else 0)
            for p in n.pitches:
                before, after = was.get(p.step, 0), now.get(p.step, 0)
                alter = p.accidental.alter if p.accidental is not None else 0
                own = alter == 0 and p.accidental is not None and p.accidental.displayStatus is True  # a printed natural
                if before != after and alter == before and not own:
                    moves.append((p, after))
    for p, after in moves:
        p.accidental = pitch.Accidental(after) if after else None
    changes.write_keys(part, want)
    return True


def set_time(parts: list, time: tuple[int, int]) -> None:
    """The time signature of the music, with the changes partway that the bars agree with. The note lengths are not touched."""
    changes.write_times(parts, changes.times(parts, time))
