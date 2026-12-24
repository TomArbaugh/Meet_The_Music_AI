"""Get a page ready for the music reader: erase the words, keep the music.

The reader (homr) treats text it finds near the music, such as a title or lyrics, as staves of its own, and
that makes up bars (with their own key and time signature). So before it sees the page, every printed word
is painted over with the page's background colour, in any language, except:

  - words on the music-terms list (meetthemusic/music_terms.txt: crescendo, ritardando, ...),
  - boxes that hold only numbers (triplet "3"s, fingerings, bar numbers),
  - chord symbols (F6, A-7, Bbmaj7, E-7b5 A7b9, Db7): they sit right on top of the staff, so painting
    around them cuts into staff lines and notes, and the reader then reads the page worse,
  - anything the text finder isn't confident is a word (a single letter, or a low score), so that notes
    it mistakes for text are left alone.

The page is never cropped or resized.

The words that are erased are not thrown away: printed_text() returns them (title, composer, dates, notes in the margin) so the chat can
answer questions about the history of the piece from what the page says.
"""
from __future__ import annotations

import hashlib
import re
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from .logging_setup import log_event

TERMS_PATH = Path(__file__).with_name("music_terms.txt")
MIN_CONFIDENCE = 0.9  # the text finder's score; real words score 0.95+, while rows of notes and chords it misreads as text score 0.5-0.86
MIN_LETTERS = 2  # a box with fewer letters than this is left alone
PAD_RATIO = 0.35  # each box is painted this much of its height wider on every side: letter strokes run past the box

_engine = None
_lock = threading.Lock()


@lru_cache(maxsize=1)
def music_terms() -> frozenset[str]:
    lines = TERMS_PATH.read_text(encoding="utf-8").splitlines() if TERMS_PATH.exists() else []
    return frozenset(w.strip().lower() for w in lines if w.strip() and not w.lstrip().startswith("#"))


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^\w]+", text.lower().replace("_", " ")) if t]


def is_chord_text(text: str) -> bool:
    """True for text made only of chord symbols: each word starts with a capital A-G and is short and has a
    digit, sharp, flat, plus or minus in it (so "Fmaj7", "A-7", "G-7C7", "E-7b5A", but not "BOB" or "AFTER")."""
    words = text.split()
    return bool(words) and all(
        len(w) <= 9 and re.match(r"^[A-G]", w) and re.search(r"[0-9#♯♭+\-]|[A-G][b♭]", w) for w in words
    )


def _letters(text: str) -> int:
    return sum(ch.isalpha() for ch in text)


def should_erase(text: str, confidence: float) -> bool:
    if confidence < MIN_CONFIDENCE or _letters(text) < MIN_LETTERS or is_chord_text(text):
        return False
    return not any(t in music_terms() for t in _tokens(text))


_seen: dict[str, list] = {}  # the text found on the last few pages, so a page is read for text once even if it is prepared again


def _find_text(img: Image.Image):
    global _engine  # noqa: PLW0603
    pixels = np.asarray(img.convert("RGB"))
    digest = hashlib.blake2b(pixels.tobytes(), digest_size=16).hexdigest()
    if digest in _seen:
        return _seen[digest]
    with _lock:  # one engine, used by one thread at a time
        if _engine is None:
            from rapidocr import RapidOCR  # noqa: PLC0415 - heavy import, only when needed

            _engine = RapidOCR()
        result = _engine(pixels)
    found = [] if result.txts is None else list(zip(result.boxes, result.txts, result.scores))
    if len(_seen) >= 4:
        _seen.pop(next(iter(_seen)))
    _seen[digest] = found
    return found


MAX_TEXT_LINES = 60
MAX_TEXT_CHARS = 120


def printed_text(img: Image.Image) -> list[str]:
    """The words that prepare() erases, top to bottom: the title, composer, dates, notes in the margin. Kept so the chat can look
    things up in them. Returns [] if the text finder fails."""
    try:
        found = _find_text(img)
    except Exception as exc:  # noqa: BLE001
        log_event("text_finder_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return []
    words = [(float(box.min(axis=0)[1]), float(box.min(axis=0)[0]), text) for box, text, score in found if should_erase(text, float(score))]
    lines: list[str] = []
    for _, _, text in sorted(words):
        text = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", text)).strip()[:MAX_TEXT_CHARS]
        if text and text not in lines:
            lines.append(text)
    return lines[:MAX_TEXT_LINES]


def erase_words(img: Image.Image) -> Image.Image:
    try:
        found = _find_text(img)
    except Exception as exc:  # noqa: BLE001 - never let the text finder stop a reading
        log_event("text_finder_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return img
    log_event("words_erased", erased=[t for _, t, s in found if should_erase(t, float(s))][:80], kept=[[t, round(float(s), 2)] for _, t, s in found if not should_erase(t, float(s))][:120])
    out = np.array(img.convert("RGB"))
    height, width = out.shape[:2]
    for box, text, score in found:
        if not should_erase(text, float(score)):
            continue
        lo, hi = box.min(axis=0), box.max(axis=0)
        pad = max(2, int((hi[1] - lo[1]) * PAD_RATIO))
        x0, y0 = np.maximum(lo.astype(int) - pad, 0)
        x1, y1 = np.minimum(hi.astype(int) + pad + 1, [width, height])
        ring = np.concatenate([out[max(y0 - 3, 0):y0, x0:x1].reshape(-1, 3), out[y1:y1 + 3, x0:x1].reshape(-1, 3)])
        out[y0:y1, x0:x1] = np.median(ring, axis=0) if len(ring) else 255
    return Image.fromarray(out)


def prepare(img: Image.Image) -> Image.Image:
    return erase_words(img)
