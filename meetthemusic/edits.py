"""Changes to a reading that the person asks for in the chat ("bar 30 starts with a quarter rest", "the key has two flats").

They are never offered: the chat only acts when the person asks. Claude turns the request into a short list of edits (EDIT_PROMPT); everything after that is
done here. An edit names a bar and a staff, so nothing outside them can change. In a bar whose notes are given anew, every note that stays the same is
kept as it was, with its ties. The reply is worked out from what the music was before and is after, not from what Claude says it did.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from fractions import Fraction
from typing import Literal

from music21 import chord, clef, harmony, key, meter, note, stream
from music21 import layout as m21_layout
from pydantic import BaseModel, Field

from . import best, changes, layout, recheck
from .analysis import chord_info
from .readings import MAX_PER_MEASURE, is_chord_name

MOST_EDITS = 40
MOST_ITEMS = 64  # notes and rests in one bar of one staff
_NOTE = re.compile(r"([A-G])(##|#|bb|b|)([0-8])")
_NAMES = {Fraction(6): "dotted whole", Fraction(4): "whole", Fraction(3): "dotted half", Fraction(2): "half", Fraction(3, 2): "dotted quarter", Fraction(1): "quarter",
          Fraction(3, 4): "dotted eighth", Fraction(1, 2): "eighth", Fraction(1, 4): "sixteenth", Fraction(1, 3): "eighth triplet", Fraction(2, 3): "quarter triplet"}


class Edit(BaseModel):
    action: Literal["notes", "chords", "key", "time", "clef", "add_bar", "delete_bar"]
    bar: int
    staff: int = 1  # from the top; 0 for all of them (a key)
    voice: int = 1
    notes: list[str] = Field(default_factory=list)
    chords: list[str] = Field(default_factory=list)
    sharps: int = 0
    time: str = ""
    clef: Literal["", "treble", "bass", "alto", "tenor"] = ""


class EditPlan(BaseModel):
    edits: list[Edit]
    unclear: str = ""  # what has to be known first, as a question


class CannotEdit(Exception):
    """The text is for the person."""


# --- Bars in words --------------------------------------------------------------------------------------------------------------------


def _hidden(n) -> bool:
    return n.isRest and n.style.hideObjectOnPrint


def _voices(m: stream.Measure) -> list:
    return list(m.voices) or [m]


def _items(voice) -> list:
    """The notes and rests of a voice, without the rests at the end that aren't on the page (the app fills short bars with them). One further in stays: it holds
    the place of what comes after it."""
    items: list = []
    end = Fraction(0)
    for n in sorted((n for n in voice.notesAndRests if not isinstance(n, harmony.ChordSymbol)), key=lambda n: n.offset):
        at = Fraction(n.offset).limit_denominator(48)
        if at > end:  # nothing at all stands there
            items += _rests(at - end, True)
        items.append(n)
        end = max(end, at + _length(n))
    while items and _hidden(items[-1]):
        items.pop()
    return items


def _length(n) -> Fraction:
    return Fraction(n.duration.quarterLength).limit_denominator(48)


def _spelled(p) -> str:
    return f"{p.step}{(p.accidental.modifier if p.accidental is not None else '').replace('-', 'b')}{p.octave if p.octave is not None else 4}"


def token(n) -> str:
    """A note as Claude reads and writes it: F#3:1/2, C4+E4:1, r:2. s:1 is a gap: nothing is printed there."""
    return f"{'s' if _hidden(n) else 'r' if n.isRest else '+'.join(_spelled(p) for p in n.pitches)}:{_length(n)}"


def _numbers(parts: list) -> list[int]:
    return [m.number for m in changes.bars_of(parts[0])]


def listing(xml: str, chords: dict[int, list[str]]) -> str:
    """The whole piece, bar by bar, for Claude."""
    _score, parts = best.parts_of(xml)
    bars = [changes.bars_of(p) for p in parts]
    out = []
    for i, first in enumerate(bars[0]):
        for k, staff in enumerate(bars):
            if i >= len(staff):
                continue
            m = staff[i]
            signs = [f"clef {changes.clef_name(c)}" for c in m.recurse().getElementsByClass(clef.Clef)] + [f"key {s.sharps}" for s in m.getElementsByClass(key.KeySignature)]
            signs += [f"time {t.ratioString}" for t in m.getElementsByClass(meter.TimeSignature)]
            for v, voice in enumerate(_voices(m), 1):
                where = f"bar {first.number}" + (f" staff {k + 1}" if len(parts) > 1 else "") + (f" voice {v}" if len(m.voices) else "")
                out.append(f"{where}:{' [' + ', '.join(signs) + ']' if signs and v == 1 else ''} {' '.join(map(token, _items(voice))) or '(empty)'}")
        if chords.get(first.number):
            out.append(f"bar {first.number} chords: {' '.join(chords[first.number])}")
    return "\n".join(out)


def _said(text: str) -> str:
    """"F# (half)", for the person: no octaves."""
    pitch, _, length = text.partition(":")
    beats = Fraction(length)
    name = "gap" if pitch == "s" else "rest" if pitch == "r" else "+".join(re.sub(r"\d$", "", p) for p in pitch.split("+"))
    return f"{name} ({_NAMES.get(beats) or f'{beats} beat' + ('s' if beats > 1 else '')})"


# --- Making the changes ---------------------------------------------------------------------------------------------------------------


def _made(text: str):
    """The note, chord or rest of a token."""
    pitches, _, length = text.strip().partition(":")
    try:
        beats = Fraction(length)
    except (ValueError, ZeroDivisionError):
        raise CannotEdit("I couldn't tell how long one of the notes should be.") from None
    if not 0 < beats <= 16 or beats.denominator > 48:
        raise CannotEdit("I couldn't tell how long one of the notes should be.")
    names = pitches.split("+")
    if names in (["r"], ["s"]):
        made = note.Rest()
        made.style.hideObjectOnPrint = names == ["s"]
    else:
        found = [_NOTE.fullmatch(p) for p in names]
        if not all(found) or len(names) > 10:
            raise CannotEdit("I couldn't make out one of the notes.")
        plain = [f"{m[1]}{m[2].replace('b', '-')}{m[3]}" for m in found]
        made = note.Note(plain[0]) if len(plain) == 1 else chord.Chord(plain)
    made.duration.quarterLength = beats
    if made.duration.type == "complex" and not made.isRest:
        raise CannotEdit("One of the notes would have a length that can't be written as a single note.")
    return made


def _rests(beats: Fraction, hidden: bool) -> list:
    """A rest of any length, as rests that can be written."""
    out = []
    for size in (Fraction(4), Fraction(2), Fraction(1), Fraction(1, 2), Fraction(1, 4), Fraction(1, 8), Fraction(1, 16)):
        while beats >= size:
            out.append(size)
            beats -= size
    if beats:
        out.append(beats)  # part of a triplet
    made = [note.Rest(quarterLength=size) for size in out]
    for r in made:
        r.style.hideObjectOnPrint = hidden
    return made


def _set_notes(m: stream.Measure, which: int, wanted: list[str]) -> None:
    voices = _voices(m)
    if not 1 <= which <= len(voices):
        raise CannotEdit(f"Bar {m.number} doesn't have that many voices.")
    if not 0 < len(wanted) <= MOST_ITEMS:
        raise CannotEdit(f"I couldn't tell what bar {m.number} should hold.")
    voice, new = voices[which - 1], [_made(t) for t in wanted]
    room, total = Fraction(m.barDuration.quarterLength).limit_denominator(48), sum(map(_length, new))
    old = _items(voice)
    if total > room and total > sum(map(_length, old)):
        raise CannotEdit(f"That would put {float(total):g} beats in bar {m.number}, which has room for {float(room):g}.")
    kept: list = []
    for kind, a, b, c, d in SequenceMatcher(None, [token(n) for n in old], [token(n) for n in new], autojunk=False).get_opcodes():
        kept += old[a:b] if kind == "equal" else [p for n in new[c:d] for p in (_rests(_length(n), _hidden(n)) if n.isRest and n.duration.type == "complex" else [n])]
    for n in [n for n in voice.notesAndRests if not isinstance(n, harmony.ChordSymbol)]:
        voice.remove(n)
    at = Fraction(0)
    for i, n in enumerate(kept):
        if not n.isRest and n.tie is not None and n.tie.type in ("start", "continue") and i + 1 < len(kept) and not set(n.pitches) & set(getattr(kept[i + 1], "pitches", ())):
            n.tie = None  # it was tied to a note that is gone
        voice.insert(at, n)
        at += _length(n)
    if len(voices) == 1 and at < room:
        _fill(m)


def _fill(m: stream.Measure) -> None:
    have, room = float(m.highestTime), float(m.barDuration.quarterLength)
    if have < room - 1e-6:
        for rest in _rests(Fraction(room - have).limit_denominator(48), True):  # a gap that isn't on the page isn't drawn
            m.insert(have, rest)
            have += float(rest.duration.quarterLength)


def _set_key(part: stream.Part, at: int, sharps: int) -> None:
    """From this bar to the next change. A note that only had what the old signature gave it gets what the new one gives."""
    bars = changes.bars_of(part)
    under = [s.sharps if (s := recheck._key_at(m)) is not None else 0 for m in bars]
    end = next((i for i in range(at, len(bars)) if under[i] != under[at]), len(bars))
    was, now = changes.altered(under[at]), changes.altered(sharps)
    for m in bars[at:end]:
        for n in m.recurse().notes:
            for p in n.pitches:
                before, after = was.get(p.step, 0), now.get(p.step, 0)
                alter = p.accidental.alter if p.accidental is not None else 0
                if before != after and alter == before:
                    p.accidental = layout.pitch.Accidental(after) if after else None
    signs = [(i, s) for i, s in enumerate([*under[:at], *[sharps] * (end - at), *under[end:]])]
    changes.write_keys(part, [(i, s) for i, s in signs if not i or s != signs[i - 1][1]])


def _set_clef(part: stream.Part, at: int, name: str) -> None:
    """From this bar to the next change of clef. The notes keep their place on the staff, so their names change."""
    bars, found = changes.bars_of(part), changes.clefs_of(part)
    now = [c for i, off, c in found if i < at or (i == at and off == 0)]
    old = now[-1] if now else None
    want = layout.CLEFS[name]()
    if old is not None and changes.clef_name(old) == name:
        return
    end = next(((i, off) for i, off, c in found if (i, off) > (at, 0.0) and old is not None and changes.clef_name(c) != changes.clef_name(old)), (len(bars), 0.0))
    inside = [(i, off, c) for i, off, c in found if (at, 0.0) <= (i, off) < end]
    if old is not None:
        for i, m in enumerate(bars):
            for n in m.recurse().notes:
                if (at, 0.0) <= (i, float(n.getOffsetInHierarchy(m))) < end:
                    for p in n.pitches:
                        layout._move(p, want.lowestLine - old.lowestLine)
    for _i, _off, c in inside:
        c.activeSite.remove(c)
    bars[at].insert(0, want)
    if end[0] < len(bars) and not any(i == end[0] and off == end[1] for i, off, _c in found):  # pragma: no cover - `end` always stands on a clef
        bars[end[0]].insert(end[1], type(old)())


def _delete_bar(parts: list, at: int) -> None:
    for part in parts:
        bars = changes.bars_of(part)
        if len(bars) < 2:
            raise CannotEdit("The piece has only one bar, so it can't be taken out.")
        gone = bars[at]
        if at + 1 < len(bars):  # what is printed at its start still holds for the bar after it
            for s in list(gone.getElementsByClass([clef.Clef, key.KeySignature, meter.TimeSignature, m21_layout.SystemLayout])):
                if not bars[at + 1].getElementsByClass(type(s)):
                    gone.remove(s)
                    bars[at + 1].insert(0, s)
        long = float(gone.duration.quarterLength)
        part.remove(gone)
        for m in bars[at + 1:]:
            part.setElementOffset(m, float(m.getOffsetBySite(part)) - long)


def _add_bar(parts: list, after: int, staff: int, wanted: list[str]) -> None:
    for k, part in enumerate(parts):
        bars = changes.bars_of(part)
        before = bars[after]
        long = float(before.barDuration.quarterLength)
        time = before.timeSignature or before.getContextByClass(meter.TimeSignature)
        new = stream.Measure(number=0)
        start = float(before.getOffsetBySite(part)) + float(before.duration.quarterLength)
        for m in bars[after + 1:]:
            part.setElementOffset(m, float(m.getOffsetBySite(part)) + long)
        for rest in _rests(Fraction(long).limit_denominator(48), False):
            new.append(rest)
        part.insert(start, new)
        if wanted and k == staff - 1:
            new.number = before.number + 1
            if time is not None and new.getContextByClass(meter.TimeSignature) is None:
                raise CannotEdit("I couldn't add that bar.")
            _set_notes(new, 1, wanted)


def _symbols(e: Edit) -> list[str]:
    """The chord symbols of an edit. They become part of the signed analysis, so they are held to the same plain shape as those read off a photo."""
    symbols = [s.strip() for s in e.chords if s.strip()][:MAX_PER_MEASURE]
    if any(not is_chord_name(s) or chord_info(s, e.bar, None)[1] is None for s in symbols):
        raise CannotEdit("I couldn't make out one of the chord symbols.")
    return symbols


def _shifted(chords: dict[int, list[str]], at: int, by: int) -> dict[int, list[str]]:
    return {(b + by if b >= at else b): c for b, c in chords.items()}


def apply(xml: str, had: dict[int, list[str]], plan: EditPlan) -> tuple[str, dict[int, list[str]], list[str], set[str]]:
    """(the music, the chords, what changed in words, the categories the person settled). `xml` has no chord symbols in it. Raises CannotEdit, and then
    nothing has changed."""
    if not plan.edits or len(plan.edits) > MOST_EDITS:
        raise CannotEdit("That is too much to change at once." if plan.edits else "I couldn't tell what to change.")
    score, parts = best.parts_of(xml)
    numbers, chords = _numbers(parts), dict(had)
    said, settled = [], set()

    def place(e: Edit) -> int:
        if e.bar not in numbers:
            raise CannotEdit(f"There's no bar {e.bar}: this piece has bars {numbers[0]} to {numbers[-1]}.")
        if not (0 if e.action == "key" else 1) <= e.staff <= len(parts):
            raise CannotEdit(f"Which staff do you mean? There are {len(parts)}, counted from the top." if e.staff == 0 and len(parts) > 1 else "There's no such staff in this piece.")
        return numbers.index(e.bar)

    structure = {"add_bar", "delete_bar"}
    for e in plan.edits:
        if e.staff == 0 and len(parts) == 1:
            e.staff = 1
    for e in plan.edits:
        if e.action in structure:
            continue
        at, onwards = place(e), f" from bar {e.bar}" if e.bar != numbers[0] else ""
        named = f"Bar {e.bar}" + (f", staff {e.staff}" if len(parts) > 1 else "")
        if e.action == "notes":
            bars = changes.bars_of(parts[e.staff - 1])
            if at >= len(bars):
                raise CannotEdit("There's no such bar on that staff.")
            m = bars[at]
            before = [[token(n) for n in _items(v)] for v in _voices(m)]
            _set_notes(m, e.voice, e.notes)
            after = [[token(n) for n in _items(v)] for v in _voices(m)]
            if after != before:
                line = f"**{named}:** {', '.join(map(_said, after[e.voice - 1]))}"
                short = Fraction(m.barDuration.quarterLength).limit_denominator(48) - sum(Fraction(t.split(':')[1]) for t in after[e.voice - 1])
                said.append(line + (f". The bar is {float(short):g} beat{'' if short == 1 else 's'} short" if short > 0 else ""))
        elif e.action == "chords":
            symbols = _symbols(e)
            if chords.get(e.bar, []) != symbols:
                chords[e.bar] = symbols
                said.append(f"**Bar {e.bar}, chords:** {', '.join(symbols) or 'none'}")
        elif e.action == "key":
            if not -7 <= e.sharps <= 7:
                raise CannotEdit("A key signature has at most seven sharps or flats.")
            chosen = parts if e.staff == 0 else [parts[e.staff - 1]]
            if any((s.sharps if (s := recheck._key_at(changes.bars_of(p)[at])) is not None else None) != e.sharps for p in chosen):
                for p in chosen:
                    _set_key(p, at, e.sharps)
                said.append(f"**Key signature{onwards}{f', staff {e.staff}' if e.staff and len(parts) > 1 else ''}:** {layout._key_text(e.sharps)}")
            settled.add("key")
        elif e.action == "time":
            time = layout.parse_time(e.time)
            if time is None:
                raise CannotEdit("I couldn't make out that time signature.")
            now = changes.bars_of(parts[0])[at]
            sign = now.timeSignature or now.getContextByClass(meter.TimeSignature)
            if sign is None or (sign.numerator, sign.denominator) != time:
                for p in parts:
                    bars = changes.bars_of(p)
                    for s in list(bars[at].getElementsByClass(meter.TimeSignature)):
                        bars[at].remove(s)
                    bars[at].insert(0, meter.TimeSignature(f"{time[0]}/{time[1]}"))
                said.append(f"**Time signature{onwards}:** {time[0]}/{time[1]}")
            settled.add("time")
        elif e.action == "clef":
            if not e.clef:
                raise CannotEdit("I couldn't tell which clef you mean.")
            part = parts[e.staff - 1]
            before = [(i, off, changes.clef_name(c)) for i, off, c in changes.clefs_of(part)]
            _set_clef(part, at, e.clef)
            if before != [(i, off, changes.clef_name(c)) for i, off, c in changes.clefs_of(part)]:
                said.append(f"**Clef{onwards}{f', staff {e.staff}' if len(parts) > 1 else ''}:** {e.clef}. The notes under it were renamed to match")
            settled.add("clefs")

    for e in sorted((e for e in plan.edits if e.action in structure), key=lambda e: -e.bar):  # from the end, so the bars before keep their numbers
        at = place(e)
        if e.action == "delete_bar":
            _delete_bar(parts, at)
            chords = _shifted({b: c for b, c in chords.items() if b != e.bar}, e.bar, -1)
            said.append(f"**Bar {e.bar}:** taken out")
        else:
            _add_bar(parts, at, e.staff, e.notes)
            chords = _shifted(chords, e.bar + 1, 1)
            if e.chords:
                chords[e.bar + 1] = _symbols(e)
            said.append(f"**New bar after bar {e.bar}:** {', '.join(map(_said, e.notes)) or 'a bar of rest'}")
        settled |= {"bars", "bar_numbers"}
    if any(e.action in structure for e in plan.edits):
        for part in parts:
            for i, m in enumerate(changes.bars_of(part)):
                m.number = numbers[0] + i
    if not said:
        raise CannotEdit("The reading already has it that way, so nothing changed.")
    return recheck._write(score), {b: c for b, c in chords.items() if c}, said, settled


def in_words(said: list[str]) -> str:
    return "Done. The reading now has:\n\n" + "\n".join(f"- {line}." for line in said)
