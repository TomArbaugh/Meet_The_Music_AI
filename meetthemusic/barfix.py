"""Bars that don't add up to the time signature.

A bar that is too short makes every later bar start too early when the piece is played. When a bar could not be re-read into one that
fits, a rest is added at its end so the next bar starts where it should. A bar that is too long cannot be fixed this way (nothing
is invented or cut), so it is only counted, unless it is long because of filler rests that aren't on the page: those are taken out.
"""
from __future__ import annotations

from music21 import bar, clef, converter, note, spanner, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter


def pad_short_bars(xml: str) -> tuple[str, int, int]:
    """(the music with a rest added to the end of each short bar, bars padded, bars still too long). The first bar of a part is left
    alone: it may be a pickup."""
    score = converter.parse(xml)
    padded = long = 0
    for part in (score.parts if hasattr(score, "parts") and len(score.parts) else [score]):
        for i, m in enumerate(part.getElementsByClass(stream.Measure)):
            want, have = float(m.barDuration.quarterLength), float(m.highestTime)
            if abs(have - want) < 1e-6:
                continue
            if have > want:
                long += 1
            elif i > 0:
                rest = note.Rest(quarterLength=want - have)
                rest.style.hideObjectOnPrint = True  # a gap the page does not have is not drawn
                m.insert(have, rest)
                padded += 1
    if not padded:
        return xml, 0, long
    return GeneralObjectExporter(score).parse().decode("utf-8"), padded, long


def _parts(score) -> list:
    return list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]


def _is_stray_tie(n, items: list) -> bool:
    """A note said to be held over from an earlier one, in the middle of a bar, with no such note ending where it starts."""
    if n.isRest or n.isChord or n.tie is None or n.tie.type != "stop" or n.offset < 1e-6:
        return False
    return not any(abs(float(o.offset + o.duration.quarterLength - n.offset)) < 1e-6 and n.pitch in o.pitches for o in items if not o.isRest)


def drop_filler(xml: str) -> tuple[str, int]:
    """(the music with the filler taken out of voices that are too long for their bar, voices fixed). Where the note reader loses its
    place among a piano's voices it leaves a gap, or a note tied to nothing. Neither is on the page, and they push the notes after them
    past the bar line. A voice is changed only when taking them out makes it fit exactly."""
    score = converter.parse(xml)
    fixed = 0
    for part in _parts(score):
        bars = list(part.getElementsByClass(stream.Measure))
        for b, m in enumerate(bars):
            want = float(m.barDuration.quarterLength)
            for voice in (list(m.voices) or [m]):
                over = float(voice.highestTime) - want
                if over < 1e-6:
                    continue
                notes = list(voice.notesAndRests)
                strays = [n for n in notes if _is_stray_tie(n, notes)]
                filler = strays + [r for r in notes if r.isRest and r.style.hideObjectOnPrint]
                items = sorted((n for n in voice.getElementsByClass([note.GeneralNote, clef.Clef]) if not any(n is f for f in filler)), key=lambda n: n.offset)
                gaps = {}
                for i in range(1, len(items)):
                    gap = float(items[i].offset) - max(float(n.offset + n.duration.quarterLength) for n in items[:i])
                    if gap > 1e-6:
                        gaps[i] = gap
                if not items:
                    continue
                tail = float(voice.highestTime) - max(float(n.offset + n.duration.quarterLength) for n in items)
                if sum(gaps.values()) + tail < over - 1e-6:
                    continue
                voice.remove(filler)
                left = over - min(tail, over)
                for i in sorted(gaps, reverse=True):  # the last gap first: the notes before it are where they belong
                    cut = min(left, gaps[i])
                    if cut > 1e-6:
                        for n in items[i:]:
                            voice.setElementOffset(n, float(n.offset) - cut)
                        left -= cut
                for n in strays:  # the note it was tied to is not held either
                    for o in bars[b - 1].recurse().notes if b else ():
                        if o.tie is not None and o.tie.type == "start" and n.pitch in o.pitches:
                            o.tie = None
                fixed += 1
    return (GeneralObjectExporter(score).parse().decode("utf-8"), fixed) if fixed else (xml, 0)


def drop_false_endings(xml: str) -> tuple[str, int]:
    """(the music without first and second ending brackets when it has no repeat sign, brackets removed). An ending needs a repeat to
    go back to; without one the note reader took something else on the page for the bracket, and drew a heavy bar line with it."""
    score = converter.parse(xml)
    found = 0
    for part in _parts(score):
        brackets = list(part.recurse().getElementsByClass(spanner.RepeatBracket))
        if not brackets or any(b.direction == "end" for b in part.recurse().getElementsByClass(bar.Repeat)):
            continue
        for b in brackets:
            for m in b.getSpannedElements():
                if isinstance(m, stream.Measure) and m.rightBarline is not None and m.rightBarline.type == "heavy-heavy":
                    m.rightBarline = bar.Barline("regular")
            part.remove(b, recurse=True)
            found += 1
    return (GeneralObjectExporter(score).parse().decode("utf-8"), found) if found else (xml, 0)
