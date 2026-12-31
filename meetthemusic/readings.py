"""Vet what the vision model read off the photo before it becomes part of the signed analysis.

Anything printed on a page ends up as "facts" the chat model trusts, so a title or chord symbol is held to a
short, plain shape: titles are trimmed and limited in length and number, chord symbols must look like chord names.
A symbol that doesn't is left out and the person is told, with the forms the app does understand.
A letter by itself (C) is a major chord only on a page that also has fuller chord names (G7, Am); otherwise it is the name of a note.
"""
from __future__ import annotations

import re

from .llm import VisionChords, VisionReading

MAX_TITLES, MAX_TITLE_CHARS = 5, 80
MAX_ISSUES, MAX_ISSUE_CHARS = 5, 120
MAX_SYMBOL_CHARS, MAX_PER_MEASURE, MAX_CHORDS, MAX_MEASURE = 16, 8, 400, 999

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ACC = r"(?:#|b|♯|♭)"
# A root, then only the pieces chord names are made of, then an optional bass note: Am7, AMI7, EbM7, EbMA7, G7/D, D7b5b9, Cmaj7(#11), C6/9.
SAFE_CHORD = re.compile(rf"^[A-G]{_ACC}?(?:(?i:maj|min|ma|mi)|dim|aug|sus|add|alt|no|m|M|o|b|#|♯|♭|\+|-|°|ø|Δ|\(|\)|/|,|\d)*(?:/[A-G]{_ACC}?)?$")

# A letter by itself (E, Bb, F#) names a note as often as a chord: beginners' music prints the name of every note over or under it.
BARE_LETTER = re.compile(rf"^[A-G]{_ACC}?$")

ACCEPTED_FORMS = "Cmaj, Cm, C7, Cmaj7, Cm7, Cdim, Caug, Csus4, C6, C9, Cm7b5, C7#9, Cadd9, C/E (flats written b, sharps #)"


def clean_text(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", _CONTROL.sub(" ", text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def is_chord_name(symbol: str) -> bool:
    return len(symbol) <= MAX_SYMBOL_CHARS and bool(SAFE_CHORD.match(symbol))


def suggest(symbol: str) -> str | None:
    """A rewrite in the accepted style when a plain substitution gets there ("Cmajor7" -> "Cmaj7"), else None."""
    s = re.sub(r"(?i)major", "maj", symbol.replace(" ", ""))
    s = re.sub(r"(?i)minor", "m", s)
    s = re.sub(r"(?i)dominant|dom", "", s)
    return s if s != symbol and is_chord_name(s) else None


def clean_reading(reading: VisionReading) -> tuple[VisionReading, list[str]]:
    """(the reading with only safe text, a note for each thing left out)."""
    titles = [t for t in (clean_text(t, MAX_TITLE_CHARS) for t in reading.titles) if t][:MAX_TITLES]
    issues = [t for t in (clean_text(t, MAX_ISSUE_CHARS) for t in reading.photo_issues) if t][:MAX_ISSUES]

    chords, flagged, total = [], [], 0
    for entry in reading.chord_symbols:
        if not 1 <= entry.measure <= MAX_MEASURE:
            flagged += [s for s in entry.symbols[:MAX_PER_MEASURE]]
            continue
        keep = []
        for raw in entry.symbols[:MAX_PER_MEASURE]:
            symbol = _CONTROL.sub("", raw).strip().strip("()").strip()  # a turnaround is printed in brackets: (G-7 C7)
            if is_chord_name(symbol) and total < MAX_CHORDS:
                keep.append(symbol)
                total += 1
            elif symbol:
                flagged.append(symbol)
        if keep:
            chords.append(VisionChords(measure=entry.measure, symbols=keep))

    notes = []
    names = [s for c in chords for s in c.symbols]
    if names and all(BARE_LETTER.match(s) for s in names):
        chords = []
        notes.append(f"{len(names)} letter(s) with nothing after them were taken as note names, not chords: {', '.join(dict.fromkeys(names))}.")
    if flagged:
        shown = []
        for s in list(dict.fromkeys(flagged))[:6]:
            shown_s = clean_text(s, 24)
            alt = suggest(s)
            shown.append(f"“{shown_s}”" + (f" (try {alt})" if alt else ""))
        more = f" and {len(set(flagged)) - 6} more" if len(set(flagged)) > 6 else ""
        notes.append(f"{len(set(flagged))} printed mark(s) weren't used because they don't look like chord names: {', '.join(shown)}{more}. "
                     f"Chord names this app understands look like {ACCEPTED_FORMS}.")
    return reading.model_copy(update={"titles": titles, "chord_symbols": chords, "photo_issues": issues}), notes
