"""Work out which bars a question is about, and say exactly what is in them.

"What's the chord in bar 3?" names a bar. Rather than let the model guess, the bars are found in
the question, counted against the piece, and handed to the model as a short <bars> block: the
notes and chords of each one, or a plain statement that the bar isn't in this reading.
"""
from __future__ import annotations

import re

from .analysis import Analysis

MAX_BARS = 16  # more than this in one question is a range of the whole piece, not a pointed question

_WORD_ORDINALS = {w: i for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth".split(), start=1)}
_NUMBER = r"\d+"
_SPAN = rf"{_NUMBER}(?:\s*(?:-|–|—|to|through|thru)\s*{_NUMBER})?"
# "bar 3", "bars 5-8", "measure 7", "m. 4", "mm. 3-5", "bars 3 and 5", "bars 2, 4 & 6"
_CITED = re.compile(
    rf"\b(?:bars?|measures?|mm?\.)\s*#?\s*({_SPAN}(?:\s*(?:,|and|&)\s*{_SPAN})*)", re.I)
# "the 3rd bar", "third measure", "last bar", "first bar"
_ORDINAL = re.compile(
    rf"\b(?:(\d+)(?:st|nd|rd|th)|({'|'.join(_WORD_ORDINALS)})|(last|final))\s+(?:bar|measure)\b", re.I)


def cited_bars(text: str) -> tuple[list[int | str], str]:
    """(the bars named in `text` in order, `text` with those phrases taken out).

    A bar is its number, or the string "last" for "the last bar".
    """
    bars: list[int | str] = []

    def take_numbers(match: re.Match) -> str:
        for item in re.split(r"\s*(?:,|and|&)\s*", match.group(1)):
            parts = [int(n) for n in re.findall(r"\d+", item)]
            if len(parts) == 2:
                lo, hi = sorted(parts)
                bars.extend(range(lo, min(hi, lo + MAX_BARS) + 1))
            elif parts:
                bars.append(parts[0])
        return " "

    def take_ordinal(match: re.Match) -> str:
        if match.group(1):
            bars.append(int(match.group(1)))
        elif match.group(2):
            bars.append(_WORD_ORDINALS[match.group(2).lower()])
        else:
            bars.append("last")
        return " "

    rest = _CITED.sub(take_numbers, text)
    rest = _ORDINAL.sub(take_ordinal, rest)
    return list(dict.fromkeys(bars)), re.sub(r"\s+", " ", rest).strip()


def cited_chord(text: str, analysis: Analysis) -> str | None:
    """The first chord symbol of this piece that is written out in the question ("the Abmaj7 in bar 4"). Plain letters don't count."""
    words = re.findall(r"[^\s,;:?!()]+", text.replace("♭", "b").replace("♯", "#"))
    symbols = {c.symbol for c in analysis.chords if len(c.symbol) > 2 or c.symbol[-1:].isdigit()}
    return next((w for w in (word.rstrip(".") for word in words) if w in symbols), None)


def _numbers_in_order(analysis: Analysis) -> dict[int, str]:
    """Measure number -> its note text, in the order the bars appear in the score."""
    found: dict[int, str] = {}
    for line in analysis.measure_text:
        head, _, body = line.partition(": ")
        if head.startswith("m") and head[1:].lstrip("-").isdigit():
            found[int(head[1:])] = body
    return found


_NAMES = {"w": "whole", "h": "half", "q": "quarter"}


def _spelled(text: str) -> str:
    """Note lengths in words: "D4 h." is "D4 dotted half". The dot is easily overlooked by the chat model."""
    return re.sub(r"(?<= )(w|h|q|8th|16th|32nd)(\.*)(?=[,;]| |$)", lambda m: "double-" * (len(m[2]) == 2) + "dotted " * bool(m[2]) + _NAMES.get(m[1], m[1]), text)


def bars_block(analysis: Analysis, cited: list[int | str]) -> str:
    """What is in the cited bars, counted against this piece. Empty when no bar was cited."""
    if not cited:
        return ""
    text_of = _numbers_in_order(analysis)
    order = list(text_of)  # bar positions: counting 1, 2, 3 ... from the first bar
    total = analysis.measures or len(order)
    lines: list[str] = []
    for bar in cited[: MAX_BARS]:
        want = (order[-1] if order else analysis.last_measure) if bar == "last" else bar
        label = "the last bar" if bar == "last" else f"bar {bar}"
        if want in text_of:
            number = want
            how = ""
        elif isinstance(want, int) and 1 <= want <= len(order):
            number = order[want - 1]  # no bar carries that number, so count: it is the want-th bar
            how = f" (counting from the start, the bar number {want} is numbered {number} in this reading)"
        else:
            span = f"{analysis.first_measure}–{analysis.last_measure}" if total else "none"
            lines.append(f"{label}: not in this reading. It has {total} bars, numbered {span}.")
            continue
        chords = [c for c in analysis.chords if c.measure == number]
        chord_text = "; chords: " + ", ".join(c.symbol + (f" ({c.roman})" if c.roman else "") for c in chords) if chords else ""
        lines.append(f"{label}{how}: m{number}: {'top staff: ' if analysis.lower_staves else ''}{_spelled(text_of[number])}{chord_text}")
        lines.extend(f"  {_spelled(line)}" for line in analysis.lower_staves if line.startswith(f"m{number} "))
    return ("<bars note=\"Exactly what this reading has in the bars the user named. Use this, not a guess.\">\n"
            + "\n".join(lines) + "\n</bars>")
