"""Bars that don't add up to the time signature.

A bar that is too short makes every later bar start too early when the piece is played. When a bar could not be re-read into one that
fits, a rest is added at its end so the next bar starts where it should. A bar that is too long cannot be fixed this way (nothing
is invented or cut), so it is only counted.
"""
from __future__ import annotations

from music21 import converter, note, stream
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
