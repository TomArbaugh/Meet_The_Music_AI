"""Second look at hard-to-read pages: the note reader's bars go to a vision model, which corrects them against the photo.

Asking a model to transcribe a page from scratch was tried and fails (wrong pitches in nearly every bar). So the note reader reads
the notes, and the model only checks the accidentals on them: it may change the sharp, flat or natural of a note that is already
there, and nothing else. `apply` throws the whole answer away if it changes anything more.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from music21 import converter, note, pitch, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter

_ITEM = re.compile(r"^(?P<name>[A-G][#b]{0,2}\d|r)(?P<tie1>~?):(?P<beats>\d+(?:\.\d+)?|\d+/\d+)(?P<tie2>~?)$")  # the tie may sit on either side of the beats

Item = tuple[str, Fraction, bool]  # (pitch name or "r", beats, tied to the next note)


@dataclass
class Correction:
    musicxml: str
    changed: list[str]  # the bars whose accidentals were changed: "7", or "2.7" (staff 2, bar 7) on a page with several staves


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


def _label(part_number: int, bar: int, several: bool) -> str:
    return f"{part_number}.{bar}" if several else str(bar)


def _staves(xml: str):
    score = converter.parse(xml)
    parts = list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]
    bars = {}
    for number, part in enumerate(parts, start=1):
        for m in part.getElementsByClass(stream.Measure):
            bars[(number, m.number)] = m
    return score, bars, len(parts) > 1


def to_lines(xml: str) -> str:
    """"7: A3:1 F3:3" for every bar, in the format the model is asked to answer in ("2.7: ..." for staff 2 when there are several)."""
    _, bars, several = _staves(xml)
    return "\n".join(
        f"{_label(p, n, several)}: " + " ".join(f"{name}:{float(beats):g}{'~' if tied else ''}" for name, beats, tied in _items(m))
        for (p, n), m in bars.items()
    )


def parse_lines(text: str) -> dict[tuple[int, int], list[Item]] | None:
    """{(staff, bar): items}; None if any line isn't in the format."""
    out: dict[tuple[int, int], list[Item]] = {}
    for raw in text.splitlines():
        line = raw.strip().strip("`")
        if not line:
            continue
        head, sep, rest = line.partition(":")
        m = re.fullmatch(r"\s*(?:(\d+)\.)?(\d+)\s*", head)
        if not sep or not m:
            return None
        items: list[Item] = []
        for token in rest.split():
            t = _ITEM.match(token)
            if not t:
                return None
            items.append((t["name"], Fraction(t["beats"]).limit_denominator(12), bool(t["tie1"] or t["tie2"])))
        out[(int(m[1] or 1), int(m[2]))] = items
    return out or None


def _plain(name: str) -> str:
    """The note without its sharp or flat: Bb3 -> B3."""
    return name if name == "r" else re.sub("[#b]", "", name)


def apply(xml: str, corrected_text: str) -> Correction | None:
    """The page with the model's accidental corrections, or None when they can't be trusted. Only accidentals can change:
    - the answer isn't in the format, or names a bar the page doesn't have (bars it leaves out count as unchanged);
    - a bar it returns has a different number of notes, a different letter or octave, a different rhythm or a rest where there
      was a note (or the reverse): then the whole answer is thrown away.
    A change sets the sharp, flat or natural of a note that is already there. Nothing else about the music is touched."""
    if corrected_text.strip().strip("`").strip().upper() == "NONE":
        return Correction(xml, [])
    parsed = parse_lines(corrected_text)
    if parsed is None:
        return None
    score, bars, several = _staves(xml)
    if not set(parsed) <= set(bars):
        return None  # it names a bar the page doesn't have
    for spot, items in parsed.items():
        now = _items(bars[spot])
        if len(items) != len(now) or any(_plain(a[0]) != _plain(b[0]) or a[1] != b[1] for a, b in zip(items, now)):
            return None
    changed = []
    for spot in sorted(parsed):
        flipped = False
        notes_in_bar = [e for e in bars[spot].notesAndRests]
        for element, (name, _, _) in zip(notes_in_bar, parsed[spot]):
            if isinstance(element, note.Note) and _name(element.pitch) != name:
                element.pitch.accidental = pitch.Pitch(name.replace("b", "-")).accidental  # None when natural
                flipped = True
        if flipped:
            changed.append(_label(spot[0], spot[1], several))
    return Correction(GeneralObjectExporter(score).parse().decode("utf-8"), changed)
