"""Stock songs: a few public-domain tunes visitors can open without a photo of their own.

Each one is a page this app has read. It got in by scoring over 93 in every category, both by the app's own estimate and against a typed answer key. What is
kept is the picture (web/stock/<id>.jpg) and the reading as it came out (stock_songs/<id>.json), so what a visitor sees is what the app really does with
that page. It is signed afresh on every request; opening one costs no model call and doesn't use up any of the visitor's songs.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .analysis import Analysis, Playback

IMAGE_DIR = Path(__file__).resolve().parent.parent / "web" / "stock"
READINGS = Path(__file__).resolve().parent / "stock_songs"


@dataclass(frozen=True)
class StockSong:
    id: str
    title: str
    by: str  # who wrote it, and when, for the list


STOCK: tuple[StockSong, ...] = (
    StockSong("cant-help-lovin-dat-man", "Can't Help Lovin' Dat Man", "Jerome Kern and Oscar Hammerstein II, 1927"),
    StockSong("limehouse-blues", "Limehouse Blues", "Philip Braham and Douglas Furber, 1922"),
    StockSong("ode-to-joy", "Ode to Joy", "Beethoven, 1824 (Symphony No. 9)"),
    StockSong("frere-jacques", "Frère Jacques", "French round, 18th century"),
)

BY_ID = {s.id: s for s in STOCK}


def listing() -> list[dict[str, str]]:
    return [{"id": s.id, "title": s.title, "by": s.by} for s in STOCK]


@lru_cache(maxsize=None)
def _read(song_id: str) -> tuple[Analysis, str, Playback]:
    saved = json.loads((READINGS / f"{song_id}.json").read_text(encoding="utf-8"))
    return Analysis.model_validate(saved["analysis"]), saved["musicxml"], Playback.model_validate(saved["playback"])


def open_song(song_id: str) -> tuple[Analysis, str, Playback, str]:
    """Returns the analysis, MusicXML (with the chord symbols), playback timings and the picture as base64 JPEG."""
    analysis, xml, playback = _read(song_id)
    return analysis.model_copy(deep=True), xml, playback, base64.b64encode((IMAGE_DIR / f"{song_id}.jpg").read_bytes()).decode("ascii")
