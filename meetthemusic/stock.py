"""Stock songs: a few public-domain tunes visitors can open without a photo.

The notes below were typed in for this app from the well-known melodies (the composers died long ago and the tunes are folk
tunes), so there is no edition or encoding with its own copyright. The chord symbols are a plain harmonization written for
this app. Each song goes through the same analysis as a photographed page, and is signed fresh on every request, so opening
one costs no model call and doesn't use up any of the visitor's songs.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from music21 import converter, key, metadata, stream

from .analysis import Analysis, Playback, analyze

IMAGE_DIR = Path(__file__).resolve().parent.parent / "web" / "stock"


@dataclass(frozen=True)
class StockSong:
    id: str
    title: str
    by: str  # who wrote it, and when, for the list
    composer: str  # printed above the staff
    sharps: int  # key signature
    notes: str  # music21 tiny notation, 4/4 throughout
    chords: tuple[tuple[int, tuple[str, ...]], ...]  # (measure, symbols)


STOCK: tuple[StockSong, ...] = (
    StockSong(
        id="ode-to-joy",
        title="Ode to Joy",
        by="Beethoven, 1824 (Symphony No. 9)",
        composer="Ludwig van Beethoven",
        sharps=2,
        notes=(
            "4/4 f#4 f# g a a g f# e d d e f# f#4. e8 e2 "
            "f#4 f# g a a g f# e d d e f# e4. d8 d2 "
            "e4 e f# d e f#8 g f#4 d e f#8 g f#4 e d e A2 "
            "f#4 f# g a a g f# e d d e f# e4. d8 d2"
        ),
        chords=(
            (1, ("D",)), (2, ("A7",)), (3, ("D",)), (4, ("A7", "D")),
            (5, ("D",)), (6, ("A7",)), (7, ("D",)), (8, ("A7", "D")),
            (9, ("Em",)), (10, ("A7",)), (11, ("Em",)), (12, ("A7",)),
            (13, ("D",)), (14, ("A7",)), (15, ("D",)), (16, ("A7", "D")),
        ),
    ),
    StockSong(
        id="twinkle",
        title="Twinkle, Twinkle, Little Star",
        by="French folk tune, 1761 (Mozart wrote variations on it)",
        composer="French folk tune",
        sharps=0,
        notes=(
            "4/4 c4 c g g a a g2 f4 f e e d d c2 "
            "g4 g f f e e d2 g4 g f f e e d2 "
            "c4 c g g a a g2 f4 f e e d d c2"
        ),
        chords=(
            (1, ("C",)), (2, ("F", "C")), (3, ("F", "C")), (4, ("G", "C")),
            (5, ("C", "F")), (6, ("C", "G")), (7, ("C", "F")), (8, ("C", "G")),
            (9, ("C",)), (10, ("F", "C")), (11, ("F", "C")), (12, ("G", "C")),
        ),
    ),
    StockSong(
        id="frere-jacques",
        title="Frère Jacques",
        by="French round, 18th century",
        composer="Traditional",
        sharps=0,
        notes=(
            "4/4 c4 d e c c d e c e f g2 e4 f g2 "
            "g8 a g f e4 c g8 a g f e4 c c G c2 c4 G c2"
        ),
        chords=(
            (1, ("C",)), (2, ("C",)), (3, ("C",)), (4, ("C",)),
            (5, ("C",)), (6, ("C",)), (7, ("C", "G7", "C")), (8, ("C", "G7", "C")),
        ),
    ),
)

BY_ID = {s.id: s for s in STOCK}


def listing() -> list[dict[str, str]]:
    return [{"id": s.id, "title": s.title, "by": s.by} for s in STOCK]


def _score(song: StockSong) -> stream.Score:
    part = converter.parse("tinyNotation: " + song.notes)
    part = part.parts[0] if getattr(part, "parts", None) else part
    first = part.recurse().getElementsByClass("Measure").first()
    first.insert(0, key.KeySignature(song.sharps))
    score = stream.Score()
    score.insert(0, metadata.Metadata(title=song.title, composer=song.composer))
    score.insert(0, part)
    return score


@lru_cache(maxsize=None)
def _read(song_id: str) -> tuple[Analysis, str, Playback]:
    song = BY_ID[song_id]
    from music21.musicxml.m21ToXml import GeneralObjectExporter

    xml = GeneralObjectExporter(_score(song)).parse().decode("utf-8")
    return analyze(xml, [(m, list(c)) for m, c in song.chords], [song.title], 0)


def open_song(song_id: str) -> tuple[Analysis, str, Playback, str]:
    """Returns the analysis, MusicXML (with the chord symbols), playback timings and the picture as base64 JPEG ('' if none)."""
    analysis, xml, playback = _read(song_id)
    picture = IMAGE_DIR / f"{song_id}.jpg"
    return analysis.model_copy(deep=True), xml, playback, (base64.b64encode(picture.read_bytes()).decode("ascii") if picture.exists() else "")
