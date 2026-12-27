"""How sure the app is of a reading, category by category, and whether that is enough to show it.

The categories are the ones a reading is graded on (grading/grade.py). A grade needs an answer key, and nobody has one for a new photo, so every score
here is the app's own estimate, from what it can compare:
  bars, bar_numbers  the bars on each line, against Claude's count of that line and against the other reading of the page
  notes              notes that sit in a bar that adds up, or that both readings found (best.score)
  key, clefs, time   what is printed at the beginnings of the lines (recheck.start_pictures), and whether the lines agree with each other
  accidentals        notes the two readings put a half step apart
  beats              bars that add up
  joined             staves in the music, against the staves on the page
  rests              rests in a bar that adds up, or that both readings found after the same note
A category with nothing to compare is None: it is not counted against the photo. Chords and "notes on the right staff" never turn a photo down, so they
aren't estimated. A mistake that both readings make the same way can't be noticed.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from music21 import stream

from . import best, recheck
from .analysis import Weak
from .lines import line_bars

NEVER_COUNTED = ("chords", "staff")
UNSEEN = "it can't be seen on the photo, so the app had to guess"


@dataclass
class Evidence:
    """What was gathered while the photo was read."""
    first_lines: list[int] = field(default_factory=list)  # the bars on each line, in the reading of the whole page
    second_lines: list[int] = field(default_factory=list)  # and in the reading by rows
    first: list[list[int]] = field(default_factory=list)  # the pitches of each staff, in both
    second: list[list[int]] = field(default_factory=list)
    first_rests: Counter = field(default_factory=Counter)  # rests_in() of both; empty when there is no second reading to compare
    second_rests: Counter = field(default_factory=Counter)
    looks: list[recheck.Printed] = field(default_factory=list)  # what is printed at the beginnings of the lines, one for every time Claude was asked
    seen_clef: str | None = None  # the clef and key the note reader saw printed
    seen_sharps: int | None = None


@dataclass
class Score:
    value: float | None = None  # 0 to 100, None when there was nothing to compare
    why: str = ""


def _percent(good: float, of: float) -> float | None:
    return round(max(0.0, 100 * good / of), 1) if of else None


def _counts(ours: list[int], printed: list[int], e: Evidence) -> tuple[Score, Score]:
    """The number of bars, and the bar numbers. A line counts as right when Claude counted as many bars on it, or when both readings did."""
    total = sum(ours)
    if not total or not (printed or (e.first_lines and e.second_lines)):
        return Score(), Score()

    def at(counts: list[int], i: int) -> int | None:
        return counts[i] if i < len(counts) else None

    off, safe, broken = 0, 0, 0
    for i, n in enumerate(ours):
        sure = n == at(printed, i) or n == at(e.first_lines, i) == at(e.second_lines, i)
        if sure:
            safe += 0 if broken else n
        else:
            others = [x for x in (at(printed, i), at(e.second_lines, i), at(e.first_lines, i)) if x is not None and x != n]
            off += min((abs(n - x) for x in others), default=n)
            broken = broken or i + 1
    missing = printed[len(ours):] if len(printed) > len(ours) else []
    off += sum(missing)
    bars = Score(_percent(total - off, total), f"about {off} of {total} bars may be missing or extra" if off else "")
    return bars, Score(_percent(safe, total), f"from line {broken} on the bar numbers may be off" if broken else "")


def _header(ours: tuple, seen: list[tuple], own: object) -> tuple[float | None, bool]:
    """(share of the staves whose clef or key is the printed one, whether any was seen). Small signs are easily miscounted, so it takes every answer
    saying the same other thing to doubt it, as in a double check. `own`: what the note reader saw printed itself."""
    seen = [s for s in seen if s]  # an answer whose lines couldn't be matched to the staves of a row says nothing
    if not seen or not ours:
        return None, True
    right, found = 0, False
    for k, mine in enumerate(ours):
        said = [s[k] for s in seen if k < len(s)]
        found = found or any(x is not None for x in said) or own is not None
        right += not _all_say_otherwise(said, mine)
    return 100 * right / len(ours), found


def _all_say_otherwise(said: list, mine: object) -> bool:
    return len(said) >= recheck.LOOKS_WANTED and len(set(said)) == 1 and said[0] not in (None, mine)


def contradicted(xml: str, look: recheck.Printed) -> bool:
    """Whether one look at the beginnings of the lines says something else than the music, or saw nothing. Then it is worth asking again."""
    mine = recheck.header(xml)
    pairs = [*zip(mine.clefs, look.clefs), *zip(mine.keys, look.keys)]
    return not pairs or any(b is None or a != b for a, b in pairs) or (look.time is not None and mine.time is not None and _beats(look.time) != _beats(mine.time))


def _beats(time: tuple[int, int]) -> float:
    return time[0] * 4 / time[1]


def _half_steps(first: list[list[int]], second: list[list[int]]) -> tuple[int, int]:
    """(notes both readings have, notes they put a half step apart), staff by staff from the lowest up."""
    same = apart = 0
    for a, b in zip(first[::-1], second[::-1]):
        for kind, i, j, x, y in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if kind == "equal":
                same += j - i
            elif kind == "replace" and j - i == y - x:
                apart += sum(abs(p - q) == 1 for p, q in zip(a[i:j], b[x:y]))
    return same, apart


def _silences(part: stream.Stream) -> list[tuple[stream.Measure, tuple]]:
    """(the bar, (the note before it, its length)) for every rest that is on the page."""
    out, before = [], None
    for m in part.getElementsByClass(stream.Measure):
        for n in m.recurse().notesAndRests:
            if not n.isRest:
                before = n.pitches[-1].midi if n.pitches else before
            elif not n.style.hideObjectOnPrint:
                out.append((m, (before, float(n.duration.quarterLength))))
    return out


def rests_in(xml: str) -> Counter:
    _score, parts = best.parts_of(xml)
    return Counter(kind for part in parts for _m, kind in _silences(part))


def estimate(xml: str, sure: int, notes: int, bar_beats: float | None, staves: int | None, printed_lines: list[int], e: Evidence) -> dict[str, Score]:
    """The scores of a reading that is about to be shown, before short bars are filled with rests. `sure` of its `notes` can be trusted (best.score)."""
    out = {name: Score() for name in recheck.CATEGORIES if name not in NEVER_COUNTED}
    _score, parts = best.parts_of(xml)
    out["notes"] = Score(_percent(sure, notes) if notes else 0.0, f"about {notes - sure} of {notes} notes are doubtful" if notes else "no notes were found")
    out["bars"], out["bar_numbers"] = _counts([len(line) for line in line_bars(xml)], printed_lines, e)

    bars = wrong = rests = doubtful = 0
    odd, both = set(), e.first_rests & e.second_rests
    for part in parts:
        for m in part.getElementsByClass(stream.Measure):
            fits = not best.measure("", [[m]], None).wrong or not best.measure("", [[m]], bar_beats).wrong
            bars, wrong = bars + 1, wrong + (not fits)
            if not fits:
                odd.add(id(m))
        for m, kind in _silences(part):
            rests += 1
            if both[kind] > 0:  # each rest that both found vouches for one
                both[kind] -= 1
            elif id(m) in odd:
                doubtful += 1
    out["beats"] = Score(_percent(bars - wrong, bars), f"{wrong} of {bars} bars don't add up")
    out["rests"] = Score(_percent(rests - doubtful, rests), f"{doubtful} of {rests} rests are in bars that don't add up")

    mine = recheck.header(xml)
    clefs, clef_seen = _header(mine.clefs, [p.clefs for p in e.looks], e.seen_clef)
    keys, _ = _header(mine.keys, [p.keys for p in e.looks], e.seen_sharps)
    out["clefs"] = Score(clefs, "the start of the lines shows another clef") if clef_seen else Score(0.0, UNSEEN)
    stray = _stray_keys(parts, recheck.even_keys(xml))
    if not clef_seen:  # the key signature stands right after the clef
        out["key"] = Score(0.0, UNSEEN)
    elif keys is not None and keys < 100:
        out["key"] = Score(round(keys, 1), "the start of the lines shows another key signature")
    else:
        out["key"] = Score(stray, "some rows were read in another key than the rest")
    if mine.time is not None and e.looks:
        doubted = _all_say_otherwise([p.time and _beats(p.time) for p in e.looks], _beats(mine.time))
        out["time"] = Score(0.0, "the page seems to print another time signature") if doubted else Score(100.0)

    if e.first and e.second:
        same, apart = _half_steps(e.first, e.second)
        out["accidentals"] = Score(_percent(same, same + apart), f"{apart} notes came out a half step apart in two readings")
    if staves:
        out["joined"] = Score(_percent(min(staves, len(parts)), max(staves, len(parts))), f"the page has {staves} staves to a row, the reading {len(parts)}")
    return out


def _stray_keys(parts: list, even: list[int | None]) -> float | None:
    """The share of the bars under the key signature of their staff; rows that were read under another one are counted off. A real key change is left alone."""
    bars = right = 0
    for part, want in zip(parts, even):
        for m in part.getElementsByClass(stream.Measure):
            k = recheck._key_at(m)
            bars, right = bars + 1, right + (want is None or k is None or k.sharps == want)
    return _percent(right, bars)


def too_weak(scores: dict[str, Score], least: float) -> list[Weak]:
    """The categories under `least`, worst first. Rests alone don't count when the beats add up: a rest read wrong in a bar that is otherwise whole does little harm."""
    beats = scores["beats"].value if "beats" in scores else None
    if beats is not None and beats >= least:
        scores = {name: s for name, s in scores.items() if name != "rests"}
    low = [Weak(category=name, label=recheck.CATEGORIES[name], score=s.value, why=s.why) for name, s in scores.items() if s.value is not None and s.value < least]
    return sorted(low, key=lambda w: w.score)


def named(weak: list[Weak]) -> str:
    """"key, notes and rests", for a sentence."""
    labels = [w.label.lower() for w in weak]
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1] if labels else ""
