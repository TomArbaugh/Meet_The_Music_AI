"""The best of two readings of a page, row by row.

A page is read whole first, then cut into its rows and read again (systems.py). Each way loses different notes: the whole page often misses a small
solo staff, a row can come out short. So the music is put together from both: for every row, and in it for the solo and the piano apart, the
better reading is taken.

Better means, in this order: it did not lose notes the other one has (MOST_NOTES), more of its bars add up (where the number of
bars on the line is known, that settles a difference of one), it has more notes. The first of equals wins. A reading with far fewer notes can still be the better one, when more of its bars add up and fewer
don't: the other one then took in notes of the staff next to it.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from music21 import clef, converter, key, layout, meter, note, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter

from .lines import MOST_NOTES
from .logging_setup import log_event

Bars = list[stream.Measure]


@dataclass
class Row:
    """One reading of one row's solo, piano or single staff: the bars of each of its staves."""
    source: str  # "page" or "row"
    staves: list[Bars]
    bars: int = 0
    good: int = 0  # bars that add up and hold notes, over all staves
    wrong: int = 0  # bars that don't add up
    notes: int = 0


@dataclass
class Best:
    musicxml: str
    bars_per_line: list[int]
    from_rows: int  # how many pieces were taken from the reading by rows
    pieces: int
    taken: list[dict] = field(default_factory=list)
    second: list[list[int]] = field(default_factory=list)  # the pitches of the reading by rows, staff by staff


def _length(m: stream.Measure) -> float:
    return max((float(n.getOffsetInHierarchy(m) + n.duration.quarterLength) for n in m.recurse().notesAndRests), default=0.0)


def _notes(m: stream.Measure) -> int:
    return sum(len(n.pitches) for n in m.recurse().notes if not n.duration.isGrace)


def _home(c: clef.Clef | None) -> str | None:
    return {"G": "treble", "F": "bass", "C": "tenor"}.get(c.sign) if c is not None else None


def measure(source: str, staves: list[Bars], bar_beats: float | None, home: str | None = None) -> Row:
    """Counts what a reading of a row holds. `home`: the page's clef, on a page with one staff to a row, where a bar under another one is suspect."""
    row = Row(source, staves, bars=max(map(len, staves), default=0))
    for bars in staves:
        for m in bars:
            want = bar_beats or (float(t.barDuration.quarterLength) if (t := m.timeSignature or m.getContextByClass(meter.TimeSignature)) is not None else 0)
            notes = _notes(m)
            fits = not want or abs(_length(m) - want) < 0.01
            under = _home(m.getContextByClass(clef.Clef)) if home else None
            fits = fits and (under is None or under == home)
            row.notes += notes
            row.good += bool(fits and notes)
            row.wrong += not fits
    return row


def better(a: Row, b: Row, expected: int | None = None) -> Row:
    """The better of two readings of the same row; `a` when nothing tells them apart."""
    if min(a.notes, b.notes) < MOST_NOTES * max(a.notes, b.notes):
        many, few = (a, b) if a.notes > b.notes else (b, a)
        return few if few.good > many.good and few.wrong < many.wrong else many
    if abs(a.good - b.good) > (1 if expected else 0):
        return a if a.good > b.good else b
    if expected and abs(a.bars - expected) != abs(b.bars - expected):
        return a if abs(a.bars - expected) < abs(b.bars - expected) else b
    if a.good != b.good:
        return a if a.good > b.good else b
    return b if b.notes > a.notes else a


def parts_of(xml: str) -> tuple[stream.Stream, list[stream.Part]]:
    """(the score, its staves). Keep the score: a bar only knows its clef while the score it sits in is in memory."""
    score = converter.parse(xml)
    return score, list(score.parts) if hasattr(score, "parts") and len(score.parts) else [score]


def rows_of(parts: list[stream.Part]) -> list[list[Bars]]:
    """[row][staff] = its bars, from the line breaks the note reader marked (they may stand in any one of the staves)."""
    bars = [list(p.getElementsByClass(stream.Measure)) for p in parts]
    marks = [[i for i, m in enumerate(b) if i and any(x.isNew for x in m.getElementsByClass(layout.SystemLayout))] for b in bars]
    starts = [0, *max(marks, key=len, default=[])]
    return [[b[at:end] for b in bars] for at, end in zip(starts, [*starts[1:], None])]


def _pitches(r: Row) -> list[int]:
    return [p.midi for bars in r.staves for m in bars for n in sorted(m.recurse().notes, key=lambda n: float(n.getOffsetInHierarchy(m))) if not n.duration.isGrace for p in sorted(n.pitches)]


def in_common(pairs: list[tuple[Row, Row]]) -> float | None:
    """How far two readings agree, note by note in order. Two readings that made the same page out of different pictures are probably both right."""
    same = all_notes = 0
    for a, b in pairs:
        x, y = _pitches(a), _pitches(b)
        same += 2 * sum(m.size for m in SequenceMatcher(None, x, y, autojunk=False).get_matching_blocks())
        all_notes += len(x) + len(y)
    return round(same / all_notes, 3) if all_notes else None


def pair(solos: list[Row], pianos: list[Row]) -> tuple[Row, Row, bool]:
    """The best solo and the best piano of one row that have the same number of bars: a solo with a bar too many would drift away from the
    piano. The third value is False when no two agree; then the best of each is given."""
    def first(rows: list[Row]) -> list[Row]:
        return rows if len(rows) < 2 or better(rows[0], rows[1]) is rows[0] else rows[::-1]
    solos, pianos = first(solos), first(pianos)
    together = [(s, p) for p in pianos for s in solos if s.bars == p.bars]  # in order of preference
    return (*together[0], True) if together else (solos[0], pianos[0], False)


def _opened(bars: Bars) -> Bars:
    """Copies of a row's bars, the first carrying the clef, key and time in force there: the row before it may come from the other reading."""
    out = [copy.deepcopy(m) for m in bars]
    if out:
        for kind in (clef.Clef, key.KeySignature, meter.TimeSignature):
            if not [x for x in out[0].getElementsByClass(kind) if x.offset == 0] and (now := bars[0].getContextByClass(kind)) is not None:
                out[0].insert(0, copy.deepcopy(now))
    return out


def join(rows: list[list[Row]], bar_beats: float | None = None, write=None) -> str:
    """One score from the chosen pieces: rows[i] holds the pieces of row i from top to bottom. A staff with fewer bars than its row is filled out with empty
    bars, so the next row starts together. A row without a solo has an empty one, which comes out as rests."""
    outs = [stream.Part() for _ in range(max(sum(len(r.staves) for r in row) for row in rows))]
    number = 0
    for row in rows:
        staves = [bars for r in row for bars in r.staves]
        width = max(map(len, staves))
        for k, (out, bars) in enumerate(zip(outs, staves)):
            mine = _opened(bars)
            if not mine:
                mine = [_silent(next((s for r in rows if k < len(all_of := [b for p in r for b in p.staves]) and (s := all_of[k])), None), staves[-1], bar_beats)]
            while len(mine) < width:
                empty = stream.Measure()
                empty.append(note.Rest(quarterLength=bar_beats or 4.0))
                mine.append(empty)
            for i, m in enumerate(mine):
                m.number = number + i + 1
                m.removeByClass(layout.SystemLayout)
                if i == 0 and k == 0:
                    m.insert(0, layout.SystemLayout(isNew=True))
                out.append(m)
        number += width
    if len(outs) == 3:
        outs[0].partName = "Solo"
    score = stream.Score(outs)
    return write(score) if write else GeneralObjectExporter(score).parse().decode("utf-8")


def _silent(later: Bars | None, beside: Bars, bar_beats: float | None) -> stream.Measure:
    """The first bar of a staff that is silent for a row: a rest, under the clef the staff has when it comes in (`later`) and the key and time of the piano."""
    m = stream.Measure()
    for kind, bars in ((clef.Clef, later), (key.KeySignature, beside), (meter.TimeSignature, beside)):
        if bars and (now := next(iter(bars[0].getElementsByClass(kind)), None) or bars[0].getContextByClass(kind)) is not None:
            m.insert(0, copy.deepcopy(now))
    m.append(note.Rest(quarterLength=bar_beats or 4.0))
    return m


def _filled_out(m: stream.Measure) -> bool:
    """Whether hidden rests make up the end of this bar: a bar that was read short is filled with them when the music is written out."""
    seen = [n for n in m.recurse().notesAndRests if not (n.isRest and n.style.hideObjectOnPrint)]
    return max((float(n.getOffsetInHierarchy(m) + n.duration.quarterLength) for n in seen), default=0.0) < _length(m) - 0.01


def nothing_to_gain(page_xml: str, bar_beats: float | None, expected: int | None, staves: int, on_page: int = 0) -> bool:
    """Whether the reading of a whole page with `staves` staves to a row is so good that the rows needn't be read: every bar of every staff adds up,
    there are as many as Claude counted, and no staff of a row came out empty (the whole page often misses a small solo staff). `on_page`: how many staves
    are seen on the photo. More than were read means that some are missing, as when a solo comes in halfway down the page."""
    _score, parts = parts_of(page_xml)
    rows = [measure("page", line, bar_beats) for line in rows_of(parts)]
    good = (len(parts) >= max(staves, 2) and bool(expected) and sum(r.bars for r in rows) == expected and not any(r.wrong for r in rows)
            and all(len(bars) == r.bars and any(map(_notes, bars)) and not any(map(_filled_out, bars)) for r in rows for bars in r.staves))
    missing = max(0, on_page - len(parts) * len(rows))
    good = good and not missing
    log_event("whole_page", enough=good, staves=len(parts), staves_missing=missing, bars=[r.bars for r in rows], wrong=sum(r.wrong for r in rows), expected=expected)
    return good


def _rows_with_changes(rows: list[list[Bars]]) -> set[int]:
    """The rows (from 1) in which the clef, key or time of a staff changes. A misread one moves every note after it while the bars still add up,
    so the numbers can't tell that such a row is right."""
    out: set[int] = set()
    now: dict[tuple[int, str], object] = {}
    for tag, row in enumerate(rows, 1):
        for k, bars in enumerate(row):
            for m in bars:
                for x in sorted(m.recurse().getElementsByClass((clef.Clef, key.KeySignature, meter.TimeSignature)), key=lambda x: float(x.getOffsetInHierarchy(m))):
                    kind, says = ("clef", (x.sign, x.line, x.octaveChange)) if isinstance(x, clef.Clef) else ("key", x.sharps) if isinstance(x, key.KeySignature) else ("time", x.ratioString)
                    if now.get((k, kind), says) != says:
                        out.add(tag)
                    now[k, kind] = says
    return out


def good_rows(page_xml: str, bar_beats: float | None, printed: list[int], staves: int, on_page: int = 0) -> tuple[dict[int, int], int]:
    """({row: its bars} for the rows, counted from 1, that needn't be read again, how many rows were read): every bar of every staff adds up, no staff came out
    empty, no clef, key or time changes and there are as many bars as Claude counted on that line. None of them when the rows can't be matched to the lines Claude saw, or a staff is missing."""
    _score, parts = parts_of(page_xml)
    lines = rows_of(parts)
    if len(parts) != max(staves, 2) or len(lines) != len(printed) or on_page > len(parts) * len(lines):
        return {}, len(lines)
    rows, changing = [measure("page", line, bar_beats) for line in lines], _rows_with_changes(lines)
    return {i: r.bars for i, (r, want) in enumerate(zip(rows, printed), 1) if i not in changing and r.bars == want and not r.wrong and all(
        len(bars) == r.bars and any(map(_notes, bars)) and not any(map(_filled_out, bars)) for bars in r.staves)}, len(lines)


def lines_as_xml(page_xml: str, wanted: set[int], bar_beats: float | None) -> dict[int, str]:
    """{line: its music}, for some lines (counted from 1) of a page with one staff to a row. Without those where a short bar was filled out with hidden rests
    or the clef, key or time changes."""
    _score, parts = parts_of(page_xml)
    rows = rows_of(parts[:1])
    wanted = wanted - _rows_with_changes(rows)
    return {i: join([[Row("page", line)]], bar_beats) for i, line in enumerate(rows, 1) if i in wanted and not any(map(_filled_out, line[0]))}


def keep_page(page: list[Row], rows: list[Row], expected: int | None) -> bool:
    """Two readings that don't have the same rows can't be mixed: whether the whole page's is the one to keep. The one nearer to the number of bars Claude
    counted, then the one with more bars that add up, then more notes. When one has more staves than the other, the bars that add up decide, less those there are too many of."""
    def sums(read: list[Row]) -> tuple[int, int, int, int]:
        return max((len(r.staves) for r in read), default=0), sum(r.bars for r in read), sum(r.good for r in read), sum(r.notes for r in read)
    (staves, bars, *page_has), (its_staves, its_bars, *rows_have) = sums(page), sums(rows)
    if expected and staves == its_staves and abs(bars - expected) != abs(its_bars - expected):
        return abs(bars - expected) < abs(its_bars - expected)
    if expected:
        page_has[0] -= staves * max(0, bars - expected)
        rows_have[0] -= its_staves * max(0, its_bars - expected)
    return page_has >= rows_have


def best_of_each(page_xml: str, pieces: dict[str, dict[int, str]], bar_beats: float | None, expected: int | None = None, good: dict[int, int] | None = None) -> Best | None:
    """A page with a piano, and maybe a solo line above it. `pieces`: what the reading by rows gave, {"piano": {row: musicxml}, "solo": {...}}, rows counted
    from 1; a solo that is "" isn't printed on that row. `expected`: the bars Claude counted on the page. None when the rows give nothing better, and the whole page's reading stays as it is.
    `good`: the rows (from 1) the whole page's reading got right; those that weren't read again are taken from it."""
    count = max((t for read in pieces.values() for t in read), default=0)
    if not count:
        return None
    count = max(count, *(good or [0]))
    score, parts = parts_of(page_xml)
    whole = rows_of(parts)
    kept = [score]
    with_solo = "solo" in pieces
    usable = len(whole) == count and len(parts) in (2, 3)
    rows, taken, both = [], [], []
    second: list[list[int]] = [[] for _ in range(3 if with_solo else 2)]
    for tag in range(1, count + 1):
        read: dict[str, list[Row]] = {}
        alone = with_solo and pieces["solo"].get(tag) == ""  # the piano plays this row by itself
        for kind, staves in (("solo", 1), ("piano", 2)) if with_solo and not alone else (("piano", 2),):
            found = []
            if xml := pieces[kind].get(tag):
                mine, its = parts_of(xml)
                kept.append(mine)
                if kind == "solo":
                    its = [max(its, key=lambda p: len(p.recurse().notes))]
                if len(its) == staves:
                    found.append(measure("row", [list(p.getElementsByClass(stream.Measure)) for p in its], bar_beats))
            if usable and (kind == "piano" or len(parts) == 3):
                line = whole[tag - 1]
                found.append(measure("page", line[-2:] if kind == "piano" else line[:1], bar_beats))
            read[kind] = [r for r in found if r.bars]
            for r in read[kind]:
                if r.source == "row":
                    for k, bars in enumerate(r.staves):
                        second[(with_solo and kind == "piano") + k] += _pitches(Row("", [bars]))
            both += [tuple(read[kind])] if len(read[kind]) == 2 else []
        if not all(read.values()):
            log_event("best_of_each", outcome="a row was read neither way", row=tag, missing=[k for k, v in read.items() if not v], page_rows=len(whole), rows=count)
            return None
        agree = True
        if with_solo and not alone:
            *chosen, agree = pair(read["solo"], read["piano"])
        else:
            chosen = [read["piano"][0] if len(read["piano"]) == 1 else better(*read["piano"])]
        rows.append([Row("none printed", [[]]), *chosen] if alone else chosen)
        taken.append({"row": tag, "same_bars": agree, **{kind: {"taken": c.source, **{r.source: [r.bars, r.good, r.wrong, r.notes] for r in read[kind]}} for kind, c in zip(read, chosen)}})
    if len(whole) != count:
        page = [measure("page", line, bar_beats) for line in whole]
        together = [Row("row", [s for r in row for s in r.staves], max(r.bars for r in row), sum(r.good for r in row), sum(r.wrong for r in row), sum(r.notes for r in row)) for row in rows]
        if keep_page(page, together, expected):
            log_event("best_of_each", outcome="the whole page is better", page_rows=len(whole), rows=count, expected=expected,
                      page=[[r.bars, r.good, r.wrong, r.notes] for r in page], row_read=[[r.bars, r.good, r.wrong, r.notes] for r in together])
            return None
    agree = in_common(both)
    log_event("best_of_each", outcome="ok", page_rows=len(whole), rows=count, page_staves=len(parts), agree=agree, taken=taken, columns="bars, good bars, wrong bars, notes")
    chosen = [r for row in rows for r in row if r.bars]
    return Best(join(rows, bar_beats), [max(r.bars for r in row) for row in rows], sum(r.source == "row" for r in chosen), len(chosen), taken, second)


def best_lines(page_xml: str, rows_xml: str, printed: list[int], bar_beats: float | None, home: str | None) -> Best | None:
    """A page with one staff to a row: the better reading of every line. None when the two don't have the same number of lines, so a line of one
    can't be matched to a line of the other. `printed`: the bars Claude counted on each line, `home`: the page's clef."""
    one, a = parts_of(page_xml)
    two, b = parts_of(rows_xml)
    first, second = rows_of(a[:1]), rows_of(b[:1])
    if len(a) != 1 or len(first) != len(second):
        log_event("best_of_each", outcome="the two readings have different lines", page_rows=len(first), rows=len(second), page_staves=len(a))
        return None
    if home and not any(_home(m.getContextByClass(clef.Clef)) == home for line in (*first, *second) for staff in line for m in staff):
        home = None  # nothing stands under it: it is the clef that was misread, not the bars
    counts = printed if len(printed) == len(first) else [None] * len(first)
    rows, taken, both = [], [], []
    for tag, (x, y, want) in enumerate(zip(first, second, counts), 1):
        p, r = measure("page", x, bar_beats, home), measure("row", y, bar_beats, home)
        rows.append([better(p, r, want)])
        both.append((p, r))
        taken.append({"row": tag, "taken": rows[-1][0].source, "page": [p.bars, p.good, p.wrong, p.notes], "row_read": [r.bars, r.good, r.wrong, r.notes], "printed": want})
    agree = in_common(both)
    log_event("best_of_each", outcome="ok", page_rows=len(first), rows=len(second), agree=agree, taken=taken, columns="bars, good bars, wrong bars, notes")
    return Best(join(rows, bar_beats), [r[0].bars for r in rows], sum(r[0].source == "row" for r in rows), len(rows), taken, voices_of(rows_xml))



def voices_of(xml: str) -> list[list[int]]:
    """The pitches of every staff, in order."""
    _score, parts = parts_of(xml)
    return [_pitches(Row("", [list(p.getElementsByClass(stream.Measure))])) for p in parts]


def _found_in(notes: list[int], other: list[int]) -> list[bool]:
    found = [False] * len(notes)
    for m in SequenceMatcher(None, notes, other, autojunk=False).get_matching_blocks():
        found[m.a:m.a + m.size] = [True] * m.size
    return found


def score(xml: str, page_xml: str, second: list[list[int]] | None, bar_beats: float | None, staves: int | None) -> tuple[float, dict]:
    """(how much of the music can be trusted, 0 to 100, and what that comes from). Nobody can grade a new photo, so this is an estimate: the share of the
    notes that sit in a bar that adds up, or that were found by both readings (the whole page's, and `second`, the one by rows). `staves`: how many staves
    each row of the page has; music with more or fewer of them was not read the way it is printed, and counts for as much less."""
    _score, parts = parts_of(xml)
    first = voices_of(page_xml) if second else []
    notes = sure = in_full_bars = twice = 0
    for i, part in enumerate(parts):
        fits: list[bool] = []
        pitches: list[int] = []
        for m in part.getElementsByClass(stream.Measure):
            mine = _pitches(Row("", [[m]]))
            pitches += mine
            fits += [not measure("", [[m]], None).wrong or not measure("", [[m]], bar_beats).wrong] * len(mine)
        up = i - len(parts)  # counted from the lowest staff: the whole page's reading may lack the solo on top
        both = [False] * len(pitches)
        if second and len(first) >= -up and len(second) >= -up:
            both = [a and b for a, b in zip(_found_in(pitches, first[up]), _found_in(pitches, second[up]))]
        notes += len(pitches)
        in_full_bars += sum(fits)
        twice += sum(both)
        sure += sum(f or b for f, b in zip(fits, both))
    share = sure / notes if notes else 0.0
    if staves and len(parts) != staves:
        share *= min(staves, len(parts)) / max(staves, len(parts))
    return round(100 * share, 1), {"notes": notes, "in_full_bars": in_full_bars, "found_twice": twice if second else None, "sure": sure, "staves": len(parts), "staves_printed": staves}
