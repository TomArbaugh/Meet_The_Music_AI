"""Second look at hard-to-read pages: the note reader's bars go to a vision model, which corrects them against the photo.

Asking a model to transcribe a page from scratch was tried and fails (wrong pitches in nearly every bar). Asking it to correct
the note reader's own transcription works: it fixed a bar that didn't add up and a wrong ending, and left the rest alone.
So the model only ever edits bars that already exist, and its edits are accepted only if they pass the checks in `apply`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from music21 import converter, duration, note, pitch, stream, tie
from music21.musicxml.m21ToXml import GeneralObjectExporter

_ITEM = re.compile(r"^(?P<name>[A-G][#b]{0,2}\d|r)(?P<tie1>~?):(?P<beats>\d+(?:\.\d+)?|\d+/\d+)(?P<tie2>~?)$")  # the tie may sit on either side of the beats

Item = tuple[str, Fraction, bool]  # (pitch name or "r", beats, tied to the next note)


@dataclass
class Correction:
    musicxml: str
    changed: list[int]  # bar numbers the model changed


def _name(p: pitch.Pitch) -> str:
    return p.nameWithOctave.replace("-", "b")


def _items(measure: stream.Measure) -> list[Item]:
    out: list[Item] = []
    for e in measure.notesAndRests:
        beats = Fraction(float(e.duration.quarterLength)).limit_denominator(12)
        if isinstance(e, note.Rest):
            out.append(("r", beats, False))
        else:
            p = e.pitches[0] if len(getattr(e, "pitches", ())) else e.pitch  # a chord: its lowest written note
            out.append((_name(p), beats, e.tie is not None and e.tie.type in ("start", "continue")))
    return out


def _bar_text(measure: stream.Measure) -> str:
    return " ".join(f"{name}:{float(beats):g}{'~' if tied else ''}" for name, beats, tied in _items(measure))


def single_line(xml: str) -> stream.Part | None:
    """The page's one melody line, or None for pages with more than one staff (piano, quartet), which this does not handle."""
    score = converter.parse(xml)
    parts = list(score.parts) if hasattr(score, "parts") else [score]
    return parts[0] if len(parts) == 1 else None


def to_lines(xml: str) -> str | None:
    """"7: A3:1 F3:3" for every bar of a single-line page, in the format the model is asked to answer in."""
    part = single_line(xml)
    if part is None:
        return None
    return "\n".join(f"{m.number}: {_bar_text(m)}" for m in part.getElementsByClass(stream.Measure))


def parse_lines(text: str) -> dict[int, list[Item]] | None:
    """{bar: items}; None if any line isn't in the format."""
    out: dict[int, list[Item]] = {}
    for raw in text.splitlines():
        line = raw.strip().strip("`")
        if not line:
            continue
        head, sep, rest = line.partition(":")
        if not sep or not head.strip().isdigit():
            return None
        items: list[Item] = []
        for token in rest.split():
            m = _ITEM.match(token)
            if not m:
                return None
            items.append((m["name"], Fraction(m["beats"]).limit_denominator(12), bool(m["tie1"] or m["tie2"])))
        out[int(head)] = items
    return out or None


def _notes_only(items: list[Item]) -> list[tuple[str, Fraction]]:
    return [(name, beats) for name, beats, _ in items]


def apply(xml: str, corrected_text: str) -> Correction | None:
    """The page with the model's corrections, or None when they can't be trusted:
    - the answer isn't in the format, or names a bar the page doesn't have (bars it leaves out count as unchanged);
    - a changed bar doesn't add up to the time signature."""
    part = single_line(xml)
    if part is None:
        return None
    if corrected_text.strip().strip("`").strip().upper() == "NONE":
        return Correction(xml, [])
    parsed = parse_lines(corrected_text)
    if parsed is None:
        return None
    bars = {m.number: m for m in part.getElementsByClass(stream.Measure)}
    if not set(parsed) <= set(bars):
        return None  # it names a bar the page doesn't have
    changed = [n for n in sorted(parsed) if _notes_only(parsed[n]) != _notes_only(_items(bars[n]))]  # bars it left out are unchanged
    for n in changed:
        ts = bars[n].getContextByClass("TimeSignature")
        length = Fraction(ts.barDuration.quarterLength if ts else 4).limit_denominator(12)
        if sum((beats for _, beats, _ in parsed[n]), Fraction(0)) != length:
            return None
    for n in changed:
        _replace_bar(bars[n], parsed[n])
    if changed:
        part.makeAccidentals(inPlace=True)  # accidentals follow the key signature and the bar, not the model's spelling
    return Correction(GeneralObjectExporter(part).parse().decode("utf-8"), changed)


def _replace_bar(measure: stream.Measure, items: list[Item]) -> None:
    for old in list(measure.notesAndRests):
        measure.remove(old)
    offset = Fraction(0)
    previous: note.Note | None = None
    for name, beats, tied in items:
        if name == "r":
            element: note.GeneralNote = note.Rest()
        else:
            element = note.Note(name.replace("b", "-"))  # names start with a capital letter, so only flats change
            if previous is not None and previous.tie is not None and previous.tie.type == "start" and previous.pitch == element.pitch:
                element.tie = tie.Tie("stop")
            if tied:
                element.tie = tie.Tie("continue" if element.tie is not None else "start")
        element.duration = duration.Duration(float(beats))
        measure.insert(float(offset), element)
        offset += beats
        previous = element if isinstance(element, note.Note) else None
