"""Changes of key or time signature partway through the music.

The rule: a written change has to be there, and the notes after it have to match. Otherwise nothing changes.
  written  the note reader detected a new signature at that bar, and Claude, shown that line of the photo and not told what to look for, reads the same one
           there (recheck.printed_signs). The note reader alone is no proof: at the start of a line it names a signature whether one is printed or not, and
           takes it from the notes.
  time     the bar with the sign, and more than half of the bars up to the next sign, add up to the new time signature. The notes can't tell two of the
           same length apart (4/4 and 2/2, 3/4 and 6/8), so a change between those is not made.
  key      most of the notes that the two keys treat differently are as the new key has them, up to the next sign and in the bar with the sign itself.
  clef     nothing in the notes can confirm it, so the printed sign alone decides (layout.drop_unprinted_clefs).
With no notes to go by there is no agreement, and nothing changes. Bars are counted from 0 here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from music21 import clef, harmony, key, layout, meter, stream

Time = tuple[int, int]


@dataclass
class Page:
    """The changes that Claude saw printed. Without a Page (None) every sign in the music is taken as printed: music that was checked before."""
    times: set[tuple[int, Time]] = field(default_factory=set)  # (bar, time signature)
    keys: set[tuple[int, int, int]] = field(default_factory=set)  # (bar, staff from the top, sharps)
    clefs: set[tuple[int, float, int, str]] | None = None  # (bar, place in the bar, staff, clef). None: Claude couldn't look, and the clefs stay as they are


def line_starts(parts: list) -> list[int]:
    """The first bar of every line. The line breaks may stand in any one of the staves."""
    marks = [[i for i, m in enumerate(bars_of(p)) if i and any(x.isNew for x in m.getElementsByClass(layout.SystemLayout))] for p in parts]
    return [0, *max(marks, key=len, default=[])]


def altered(sharps: int) -> dict[str, int]:
    """The notes a key signature changes, and by how many half steps."""
    return dict.fromkeys("FCGDAEB"[:sharps], 1) if sharps > 0 else dict.fromkeys("BEADGCF"[:-sharps], -1) if sharps < 0 else {}


def bars_of(part: stream.Stream) -> list[stream.Measure]:
    return list(part.getElementsByClass(stream.Measure))


def _signs(bars: list[stream.Measure], kind: type, value, printed) -> list[tuple[int, object]]:
    """[(bar, signature)] of the opening one and those that are printed. One written after the notes of a bar, as at the end of a line, is for the bar after."""
    found = [(i + (s.offset > 0), value(s)) for i, m in enumerate(bars) for s in m.getElementsByClass(kind)]
    return [(i, v) for i, v in found if i < len(bars) and (i == 0 or printed(i, v))]


def _time(t: meter.TimeSignature) -> Time:
    return t.numerator, t.denominator


def detected(parts: list, opening: Time | None, sharps: int | None) -> tuple[list[tuple[int, Time]], list[tuple[int, int, int]]]:
    """(changes of time [(bar, time signature)], changes of key [(bar, staff, sharps)]) as the note reader has them, true or not. `opening`, `sharps`: the
    page's own signatures, where they are known. Going back to those is a change too. The same signature written again is none."""
    def changed(signs: list[tuple[int, object]], first: object, same) -> list[tuple[int, object]]:
        out, now = [], first
        for i, v in signs:
            if now is None:
                now = first = v
            if i and not (same(v, now) and same(v, first)):
                out.append((i, v))
            now = v
        return out

    times = [_signs(bars_of(p), meter.TimeSignature, _time, lambda *_: True) for p in parts]
    found = sorted({x for signs in times for x in changed(signs, opening, lambda a, b: _length(a) == _length(b))})
    keys = [(i, k, s) for k, p in enumerate(parts) for i, s in changed(_signs(bars_of(p), key.KeySignature, lambda x: x.sharps, lambda *_: True), sharps, lambda a, b: a == b)]
    return found, keys


def clef_name(c: clef.Clef) -> str:
    return {"G": "treble", "F": "bass", "C": "alto" if getattr(c, "line", 3) == 3 else "tenor"}.get(c.sign, c.sign)


def clefs_of(part: stream.Stream) -> list[tuple[int, float, clef.Clef]]:
    """[(bar, place in the bar, clef)] of a staff, in order. One that stands at the end of a bar is for the bar after."""
    bars = bars_of(part)
    out = [(i, float(c.getOffsetInHierarchy(m)), c) for i, m in enumerate(bars) for c in m.recurse().getElementsByClass(clef.Clef)]
    return sorted(((i + 1, 0.0, c) if at and at >= bars[i].highestTime else (i, at, c) for i, at, c in out), key=lambda x: x[:2])


def detected_clefs(parts: list, opening: str | None) -> list[tuple[int, float, int, str]]:
    """The changes of clef, as `detected` has those of key and time. `opening`: the clef the page starts with, where it is known."""
    out = []
    for k, part in enumerate(parts):
        now = first = opening
        for i, at, c in clefs_of(part):
            name = clef_name(c)
            if now is None:
                now = first = name
            if (i or at) and not name == now == first:
                out.append((i, at, k, name))
            now = name
    return out


def _until(signs: list[tuple[int, object]], at: int, same, end: int) -> int:
    """The bar where something else than the sign at `at` is written, or the end."""
    return next((i for i, v in signs if i > at and not same(v)), end)


def _length(t: Time) -> float:
    return t[0] * 4 / t[1]


def _sounding(m: stream.Measure) -> float | None:
    """The length of a bar in quarter notes, without the rests that were only added to fill it. None for a bar without notes: it says nothing."""
    items = [n for n in m.recurse().notesAndRests if not isinstance(n, harmony.ChordSymbol) and not (n.isRest and n.style.hideObjectOnPrint)]
    if all(n.isRest for n in items):
        return None
    return max(float(n.getOffsetInHierarchy(m) + n.duration.quarterLength) for n in items)


def times(parts: list, opening: Time | None, page: Page | None = None) -> list[tuple[int, Time]]:
    """[(bar, time signature)] for the whole score, starting with the opening one. `opening` is what most bars add up to when Claude or the bars named it; the
    music may still open in another one that was read there and that the bars before the first change add up to. [] when no signature is known."""
    staves = [bars_of(p) for p in parts]
    count = max(map(len, staves), default=0)
    signs = sorted({s for bars in staves for s in _signs(bars, meter.TimeSignature, _time, lambda i, t: page is None or (i, t) in page.times)})
    lengths = [[n for bars in staves if i < len(bars) and (n := _sounding(bars[i])) is not None] for i in range(count)]

    def fits(i: int, t: Time) -> bool | None:
        return 2 * sum(abs(n - _length(t)) < 0.01 for n in lengths[i]) > len(lengths[i]) if lengths[i] else None

    def agree(at: int, t: Time) -> bool:
        told = [f for i in range(at, _until(signs, at, lambda v: _length(v) == _length(t), count)) if (f := fits(i, t)) is not None]
        return 2 * sum(told) > len(told)

    first = [t for i, t in signs if i == 0]
    if opening is None:
        opening = first[0] if first else None
    else:
        opening = next((t for t in first if _length(t) != _length(opening) and any(i and _length(v) == _length(opening) and fits(i, v) and agree(i, v) for i, v in signs)
                        and agree(0, t)), opening)
    if opening is None:
        return []
    out = [(0, opening)]
    for i, t in signs:
        if i and _length(t) != _length(out[-1][1]) and fits(i, t) is not False and agree(i, t):
            out.append((i, t))
    return out


def keys(part: stream.Stream, opening: int | None, page: Page | None = None, staff: int = 0) -> list[tuple[int, int]]:
    """[(bar, sharps)] for one staff, starting with the opening key: `opening`, or the one read there. [] when no signature is known."""
    bars = bars_of(part)
    signs = _signs(bars, key.KeySignature, lambda k: k.sharps, lambda i, s: page is None or (i, staff, s) in page.keys)
    if opening is None:
        opening = next((s for i, s in signs if i == 0), None)
        if opening is None:
            return []
    out = [(0, opening)]
    for at, sharps in signs:
        old, new = altered(out[-1][1]), altered(sharps)
        if not at or sharps == out[-1][1]:
            continue
        votes = [[_vote(p, old, new) for n in m.recurse().notes if not isinstance(n, harmony.ChordSymbol) for p in n.pitches]
                 for m in bars[at:_until(signs, at, lambda s: s == sharps, len(bars))]]
        if sum(votes[0]) >= 0 and sum(map(sum, votes)) > 0:
            out.append((at, sharps))
    return out


def _vote(p, old: dict[str, int], new: dict[str, int]) -> int:
    """1 for a note as only the new key has it, -1 for one as only the old key has it."""
    alter = p.accidental.alter if p.accidental is not None else 0
    before, after = old.get(p.step, 0), new.get(p.step, 0)
    return 0 if before == after else (alter == after) - (alter == before)


def write(part: stream.Stream, kind: type, changes: list[tuple[int, object]], make) -> None:
    """Puts these signatures, and no others of this kind, on a staff."""
    for s in list(part.recurse().getElementsByClass(kind)):
        s.activeSite.remove(s)
    bars = bars_of(part)
    for at, value in changes:
        if at < len(bars):
            bars[at].insert(0, make(value))


def write_times(parts: list, changes: list[tuple[int, Time]]) -> None:
    for part in parts:
        write(part, meter.TimeSignature, changes, lambda t: meter.TimeSignature(f"{t[0]}/{t[1]}"))


def write_keys(part: stream.Stream, changes: list[tuple[int, int]]) -> None:
    write(part, key.KeySignature, changes, key.KeySignature)
