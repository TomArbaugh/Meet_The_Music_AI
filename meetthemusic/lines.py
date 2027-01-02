"""The page line by line: which bars the note reader made up, which of two readings is better, and which bar a chord symbol sits over.

Claude counts the bars of every printed line (`VisionReading.lines`). The note reader marks where its lines break. Matching the two line by
line says much more than one total does: it shows which line has a bar too many, and a bar lost on line 2 doesn't move the chords of line 7.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from . import trace


@dataclass
class Bar:
    fits: bool  # as long as the time signature says
    empty: bool  # holds no note
    short: bool  # half full or less
    clef: str | None  # the clef it stands under


def _root(xml: str) -> ET.Element:
    # The documents come from homr and music21 on this server, never from a visitor.
    return ET.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", xml, count=1))  # noqa: S314


def _starts_line(measure: ET.Element) -> bool:
    return any(p.get("new-system") == "yes" for p in measure.findall("print"))


def line_bars(xml: str) -> list[list[Bar]]:
    """The bars of the top staff, line by line, from the line breaks marked in the music."""
    staves = trace.outline(xml)
    if not staves:
        return []
    clefs, now = {}, None
    for number, beat, name in staves[0]["clefs"]:
        if beat <= 1:
            clefs[number] = name
    lines: list[list[Bar]] = []
    for measure, bar in zip(_root(xml).find("part").findall("measure"), staves[0]["bars"]):
        now = clefs.get(bar["n"], now)
        if not lines or _starts_line(measure):
            lines.append([])
        notes = any(trace._sounding(e) for v in bar["voices"] for e in v)
        lines[-1].append(Bar(fits=not bar["want"] or abs(bar["have"] - bar["want"]) < 0.01, empty=not notes,
                             short=bool(bar["want"]) and bar["have"] <= bar["want"] / 2, clef=now))
    return lines


def match_lines(ours: list[int], printed: list[int]) -> list[tuple[int, int]]:
    """Pairs (our line, printed line), in order, so that as few bars as possible are left over. A line may have no partner."""
    n, m = len(ours), len(printed)
    cost = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        for j in range(m + 1):
            if i or j:
                cost[i][j] = min(cost[i - 1][j - 1] + abs(ours[i - 1] - printed[j - 1]) if i and j else float("inf"),
                                 cost[i - 1][j] + ours[i - 1] if i else float("inf"), cost[i][j - 1] + printed[j - 1] if j else float("inf"))
    pairs, i, j = [], n, m
    while i and j:
        if cost[i][j] == cost[i - 1][j - 1] + abs(ours[i - 1] - printed[j - 1]):
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif cost[i][j] == cost[i - 1][j] + ours[i - 1]:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def counts_agree(ours: list[int], printed: list[int]) -> bool:
    """Claude's count can be trusted here: the same number of lines, and no line more than one bar apart."""
    return bool(printed) and len(ours) == len(printed) and all(abs(a - b) <= 1 for a, b in zip(ours, printed))


def extra_bars(lines: list[list[Bar]], printed: list[int]) -> list[int]:
    """Bars (counted from 0) that are not on the page. homr sometimes adds one where a line ends, or reads a title or the edge of the photo as a
    line of its own. Only a bar with something wrong with it is ever taken out, and only where the page has fewer bars than were read."""
    if not printed:
        return []
    starts, at = [], 0
    for line in lines:
        starts.append(at)
        at += len(line)
    partner = dict(match_lines([len(line) for line in lines], printed))
    gone, kept = [], []
    for i, line in enumerate(lines):
        alone = len(line) == 1 and (line[0].empty or not line[0].fits)
        stray = alone and line[0].empty and 0 < i < len(lines) - 1 and 1 not in printed  # an empty line of one bar in the middle of the page
        if len(lines) > 1 and (stray or (alone and i not in partner)):
            gone.append(starts[i])
        else:
            kept.append(i)
    if counts_agree([len(lines[i]) for i in kept], printed):
        for i, want in zip(kept, printed):
            if len(lines[i]) != want + 1:
                continue
            ends = [k for k in (len(lines[i]) - 1, 0) if (i, k) not in ((kept[0], 0), (kept[-1], len(lines[i]) - 1))]  # a pickup, or a last bar cut short, is real
            k = next((k for k in ends if lines[i][k].empty or (lines[i][k].short and not lines[i][k].fits)), None)
            if k is not None:
                gone.append(starts[i] + k)
    return sorted(gone)


def drop_bars(xml: str, gone: list[int]) -> str:
    """The music without these bars (counted from 0). What a dropped bar says about the bars after it (clef, key, time, a new line) moves on."""
    root, out = _root(xml), set(gone)
    for part in root.findall("part"):
        carried: list[ET.Element] = []
        number = 0
        for index, measure in enumerate(part.findall("measure")):
            if index in out:
                carried += [el for el in measure if el.tag in ("print", "attributes")]
                part.remove(measure)
                continue
            for el in reversed(carried):
                own = measure.find(el.tag)
                if own is None:
                    measure.insert(0, el)
                    continue
                for key, value in el.attrib.items():
                    own.attrib.setdefault(key, value)
                has = {(c.tag, c.get("number")) for c in own}
                for child in reversed([c for c in el if (c.tag, c.get("number")) not in has]):
                    own.insert(0, child)
            carried = []
            number += 1
            measure.set("number", str(number))
        for measure in part.findall("measure"):  # MusicXML wants <print> first, and the parts of <attributes> in a fixed order
            for i, tag in enumerate(t for t in ("print", "attributes") if measure.find(t) is not None):
                el = measure.find(tag)
                measure.remove(el)
                measure.insert(i, el)
                if tag == "attributes":
                    el[:] = sorted(el, key=lambda c: _ATTRIBUTES.index(c.tag) if c.tag in _ATTRIBUTES else len(_ATTRIBUTES))
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode")  # music21 takes text without this line for a file name


_ATTRIBUTES = ("footnote", "level", "divisions", "key", "time", "staves", "part-symbol", "instruments", "clef", "staff-details", "transpose")


def dropped_lines(xml: str, gone: list[int]) -> list[int]:
    """Which whole lines (counted from 0) went with these bars (counted from 1), so the lines left can still be matched to the page."""
    out, at = [], 0
    for i, line in enumerate(line_bars(xml)):
        if set(range(at + 1, at + len(line) + 1)) <= set(gone):
            out.append(i)
        at += len(line)
    return out


def drop_extra_bars(xml: str, printed: list[int]) -> tuple[str, list[int]]:
    """(the music without the bars that aren't on the page, the bars dropped, counted from 1). For a single staff: on joined staves a bar can
    be empty in one and full in the other."""
    if not printed or len(trace.outline(xml)) != 1:
        return xml, []
    gone = extra_bars(line_bars(xml), printed)
    return (drop_bars(xml, gone), [g + 1 for g in gone]) if gone else (xml, [])


@dataclass
class Fit:
    bars: int
    good: int  # bars that add up, hold notes and stand under the page's clef
    bad: int  # bars that don't add up, or stand under another clef
    lines: list[int]
    notes: int
    clef_changes: bool  # part of it, not all, stands under another clef than the page opens with

    @property
    def share(self) -> float:
        return self.good / self.bars if self.bars else 0.0


def fit(xml: str, clef: str | None = None) -> Fit:
    """How well a reading holds together, whatever Claude counted. `clef`: the clef the page opens with, if it is known."""
    lines = line_bars(xml)
    bars = [b for line in lines for b in line]
    home = clef or (bars[0].clef if bars else None)
    other = [home is not None and b.clef is not None and not b.clef.startswith(home) for b in bars]
    if all(other):  # nothing in the reading stands under the page's clef: that says who misread the clef, not which bars are wrong
        other = [False] * len(bars)
    bad = [not b.fits or o for b, o in zip(bars, other)]
    staves = trace.outline(xml)
    return Fit(bars=len(bars), good=sum(not x and not b.empty for x, b in zip(bad, bars)), bad=sum(bad), lines=[len(line) for line in lines],
               notes=trace.summary(staves[0])["notes"] if staves else 0, clef_changes=any(other))


def needs_second_look(first: Fit, printed: list[int], expected: int) -> str:
    """Why the page should be cut into its lines and read again, or "" when there is nothing the second reading could do better: every bar adds up
    and there are as many as Claude counted."""
    if first.clef_changes:
        return "part of the page came out under another clef"
    if first.bad:
        return f"{first.bad} bars don't add up"
    if first.bars != expected:
        return "the bar counts differ by a bar on some lines" if counts_agree(first.lines, printed) else "the bar counts differ"
    return ""


def good_lines(xml: str, clef: str | None, printed: list[int]) -> set[int]:
    """The lines (counted from 1) that needn't be read again: every bar adds up and stands under the page's clef, and there are as many as Claude counted.
    None when the lines can't be matched to the ones Claude counted."""
    lines = line_bars(xml)
    if len(lines) != len(printed):
        return set()
    bars = [b for line in lines for b in line]
    home = clef or (bars[0].clef if bars else None)
    under_it = any(home is None or b.clef is None or b.clef.startswith(home) for b in bars)  # if not one is, the clef was misread, not the bars
    return {i for i, (line, want) in enumerate(zip(lines, printed), 1) if len(line) == want
            and all(b.fits and not b.empty and (not under_it or home is None or b.clef is None or b.clef.startswith(home)) for b in line)}


MOST_NOTES = 0.85


def better(first: Fit, second: Fit, expected: int) -> bool:
    """Whether the second reading is the better one: more bars that add up. Claude's count only settles a near tie, then the notes found do.
    A reading that lost many of the notes is never better, however well its bars add up."""
    if second.notes < MOST_NOTES * first.notes:
        return False
    gain = second.good - first.good  # bad bars aren't subtracted: a reading that left bars out would look better than one that tried them
    if abs(gain) > 1:
        return gain > 0
    closer = abs(first.bars - expected) - abs(second.bars - expected)
    if closer:
        return closer > 0
    return second.notes > first.notes if gain == 0 else gain > 0


def place_chords(chords: list[tuple[int, list[str]]], printed: list[int], ours: list[int]) -> tuple[list[tuple[int, list[str]]], bool, list[int]]:
    """Chords numbered by the printed bars, moved to the bars that were read: (chords, whether all are sure, the printed lines that aren't).
    A line with as many bars as were printed is certain. On any other line they are spread over the bars it has, which is close but not sure."""
    if not printed or len(ours) < 2 <= len(printed):  # no lines to go by: the numbers are used as they are
        last = max((n for n, _ in chords), default=0)
        return chords, last <= sum(ours) and sum(printed or ours) == sum(ours), []
    partner = {j: i for i, j in match_lines(ours, printed)}
    placed: dict[int, list[str]] = {}
    unsure: list[int] = []
    for number, symbols in chords:
        j, bar = 0, number
        while j < len(printed) - 1 and bar > printed[j]:
            bar -= printed[j]
            j += 1
        have, i = 0, partner.get(j)
        if i is not None:
            have = ours[i]
        if not have or have != printed[j]:
            unsure.append(j + 1)
        if not have:
            continue  # the whole line was not read
        inside = min(bar, have) if have == printed[j] else 1 + round((bar - 1) * (have - 1) / max(printed[j] - 1, 1))
        placed.setdefault(sum(ours[:i]) + min(max(inside, 1), have), []).extend(symbols)
    return sorted(placed.items()), not unsure, sorted(set(unsure))
