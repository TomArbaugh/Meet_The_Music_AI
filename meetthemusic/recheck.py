"""The double check: a person asks in the chat to have the page checked again, and only what they named is checked (everything, if they named nothing).

Three kinds of check, from cheap to slow. Only the ones that are needed are run:
  LOOKS    clefs, key, time signature: Claude looks at the enlarged beginnings of the lines of music (start_pictures). Asked
           three times, and nothing changes unless all three say the same. A clef the person named themselves is taken as said.
  CHORDS   chord symbols: Claude reads the page twice more. A bar's chords change only where both new readings agree.
  REREAD   everything about the notes: the whole photo is read again, and every row is taken from the better of the old and new reading.

What was not asked for stays as it was, except where a changed bar count moves the chords. Nothing here talks to a model; main.py does.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from music21 import clef, converter, harmony, key, meter, note, stream
from PIL import Image, ImageDraw, ImageOps

from . import best, changes, layout
from .analysis import Analysis, normalize_chord_symbol, write_as_is
from .logging_setup import log_event
from .songs import RED, _font, lines_of, staves_on
from .validation import to_jpeg_bytes

# The categories a reading is graded on (grading/grade.py), in the words the person sees.
CATEGORIES = {
    "bars": "Number of bars",
    "notes": "Notes",
    "key": "Key",
    "time": "Time signature",
    "clefs": "Clefs",
    "chords": "Chords",
    "staff": "Notes on the right staff",
    "accidentals": "Sharps and flats",
    "bar_numbers": "Bar numbers",
    "beats": "Beats in each bar",
    "joined": "Joined staves",
    "rests": "Rests",
}
LOOKS = {"clefs", "key", "time"}
REREAD = set(CATEGORIES) - LOOKS - {"chords"}

# Warnings analyze() works out afresh; the others say how the photo was read and stay.
ANALYSIS_WARNINGS = {"Key signature differs between staves", "Key signature changes partway down the page", "Key couldn't be estimated", "Chord symbols not lined up with the bars",
                     "Chat sees only part of this piece", "Several pieces on one page", "Poor reading quality"}

STAFF_PX = 130  # every staff is drawn this tall, whatever its size on the photo
LEFT_OF_STAFF, INTO_STAFF, ABOVE = 2.5, 4.0, 0.9  # what is cut out around the start of a staff, in staff heights. A page that curls into its fold starts left of the staff found
PER_PICTURE = 6
MOST_STARTS = 18
TITLE = 0.6  # a "staff" narrower than this share of the others, above them, is a title
SIGN_WIDTHS = (1250, 1480, 1800)  # a line with a detected change is looked at once in each of these widths, in pixels: Claude can miscount the sharps in a
#                                  picture of one size every time, and count them right in the same picture a little larger or smaller
SIGN_AGREE = 2  # this many of the looks must show the sign
LOOKS_WANTED = 3  # how many times Claude is asked about the beginnings of the lines
STRAY_ROWS = 0.35  # a key signature that holds for less of a staff than this is a row that was misread
SURE = 0.7  # the share of the lines that must show the same clef or key


# --- The picture of the lines' beginnings ---------------------------------------------------------------------------------------------


def start_pictures(page: Image.Image) -> tuple[list[Image.Image], int] | None:
    """(the beginning of every staff, enlarged and numbered from the top, a few to a picture; how many staves were found on the page)."""
    found = staves_on(page)
    if found is None or not found.staves:
        return None
    staves = sorted(found.staves, key=lambda s: s.top + s.bottom)
    height = sorted(s.bottom - s.top for s in staves)[len(staves) // 2] or 1
    scale = STAFF_PX / height
    strips = []
    for number, s in enumerate(staves[:MOST_STARTS], 1):
        box = (max(s.left - LEFT_OF_STAFF * height, 0), max(s.top - ABOVE * height, 0), min(s.left + INTO_STAFF * height, page.width), min(s.bottom + ABOVE * height, page.height))
        strip = ImageOps.autocontrast(page.crop(tuple(round(v) for v in box)).convert("L"), cutoff=1)
        strips.append((number, strip.resize((max(1, round(strip.width * scale)), max(1, round(strip.height * scale))), Image.Resampling.LANCZOS).convert("RGB")))
    return [_sheet(strips[i:i + PER_PICTURE]) for i in range(0, len(strips), PER_PICTURE)], len(staves)


def _sheet(strips: list[tuple[int, Image.Image]]) -> Image.Image:
    room, gap = 70, 24
    wide, tall = max(s.width for _, s in strips) + room + gap, max(s.height for _, s in strips) + gap
    columns = 1 if len(strips) == 1 else 2
    out = Image.new("RGB", (wide * columns, tall * -(-len(strips) // columns)), (255, 255, 255))
    draw = ImageDraw.Draw(out)
    for i, (number, strip) in enumerate(strips):
        x, y = i % columns * wide + room, i // columns * tall
        out.paste(strip, (x, y))
        draw.text((x - 10, y + strip.height / 2), str(number), fill=RED, font=_font(40), anchor="rm")
    return out


# --- What the answers say -------------------------------------------------------------------------------------------------------------


@dataclass
class Printed:
    """What one answer says is printed. `None`: it can't be seen, or the lines disagree."""
    clefs: tuple[str | None, ...] = ()  # the clef each staff opens with, top staff first
    keys: tuple[int | None, ...] = ()
    time: tuple[int, int] | None = None


def _most(seen: list) -> object | None:
    """What most of the lines show. A single line that shows something is enough only when no other shows anything else."""
    seen = [s for s in seen if s is not None]
    if not seen:
        return None
    value, count = Counter(seen).most_common(1)[0]
    return value if count >= SURE * len(seen) else None


def printed(lines: list, staves: int, parts: int) -> Printed:
    """`lines`: one answer (llm.LineStart for every numbered staff). `staves`: how many staves were found, `parts`: how many each row has."""
    by_number = {line.line: line for line in lines if 1 <= line.line <= staves}
    if not by_number or parts < 1:
        return Printed()
    parts = parts if staves % parts == 0 else 0  # a staff was missed: which part a line belongs to can't be told
    # The time signature is printed after the first clef, so the first line that shows a clef is the one that counts. The empty staff behind a title can be
    # taken for the first line, and the page number beside it for a time signature ("244" was read as 2/4). With no clef anywhere, no time was seen.
    opening = next((by_number[n] for n in sorted(by_number) if by_number[n].clef), None)
    time = layout.parse_time(opening.time) if opening else None
    if not parts:
        return Printed(time=time)
    rows = [[by_number.get(first + k) for first in range(1, staves + 1, parts)] for k in range(parts)]
    if parts == 1:
        clefs = (_most([line and line.clef for line in rows[0]]),)
    else:  # a part may change clef from row to row, so only its first row says what it opens with
        clefs = tuple(row[0].clef if row[0] else None for row in rows)
    # a line that shows no clef shows no key signature either: its "none" says nothing
    keys = tuple(_most([line.sharps - line.flats if line and line.clef and -7 <= line.sharps - line.flats <= 7 else None for line in row]) for row in rows)
    return Printed(clefs, keys, time)


def rows_on(page, rows: int, parts: int, gone: list[int]) -> list[list[tuple[int, int]]] | None:
    """[row] = (top, bottom) of its staves, for music of `rows` rows of `parts` staves. None when the photo's staves can't be matched to them. A title in a ruled
    box is found as a staff, so a narrow one on top is left out if there is one too many; so are the lines that were read but hold no music (`gone`, from 0).
    In a row of several staves one may have been missed: then the rows are told apart by the space between them."""
    lines = lines_of(page)
    widths = [max(s.right for s in on) - min(s.left for s in on) for top, bottom in lines if (on := [s for s in page.staves if top <= (s.top + s.bottom) / 2 <= bottom])]
    usual = sorted(widths)[len(widths) // 2] if widths else 0
    while len(lines) > rows * parts and widths and widths[0] < TITLE * usual:
        lines, widths = lines[1:], widths[1:]
    if parts == 1:
        if len(lines) == rows + len(gone):
            lines = [x for i, x in enumerate(lines) if i not in gone]
        return [[x] for x in lines] if len(lines) == rows else None
    if len(lines) == rows * parts:
        return [lines[i:i + parts] for i in range(0, len(lines), parts)]
    if not rows <= len(lines) < rows * parts:
        return None
    middles = [(top + bottom) / 2 for top, bottom in lines]
    breaks = sorted(sorted(range(1, len(lines)), key=lambda i: middles[i - 1] - middles[i])[:rows - 1])
    groups = [lines[a:b] for a, b in zip([0, *breaks], [*breaks, len(lines)])]
    return groups if all(parts - 1 <= len(g) <= parts for g in groups) else None


def row_pictures(img: Image.Image, page, rows: list[list[tuple[int, int]]], wanted: list[int], parts: int = 1) -> list[Image.Image]:
    """Each wanted row by itself, over the whole width of the page. A row with a staff that wasn't found reaches to the rows next to it."""
    left, right = min(s.left for s in page.staves), max(s.right for s in page.staves)
    out = []
    for r in wanted:
        heights = sorted(bottom - top for top, bottom in rows[r])
        room = round(ABOVE * heights[len(heights) // 2])
        top, bottom = rows[r][0][0] - room, rows[r][-1][1] + room
        if len(rows[r]) < parts:
            top, bottom = min(top, rows[r - 1][-1][1] if r else 0), max(bottom, rows[r + 1][0][0] if r + 1 < len(rows) else img.height)
        box = (max(left - room, 0), max(top, 0), min(right + room, img.width), min(bottom, img.height))
        out.append(ImageOps.autocontrast(img.crop(box).convert("L"), cutoff=1).convert("RGB"))
    return out


def in_sizes(row: Image.Image) -> list[bytes]:
    """The picture of a row for each of the looks at it."""
    return [to_jpeg_bytes(row.resize((w, round(row.height * w / row.width)), Image.Resampling.LANCZOS), 2 * max(SIGN_WIDTHS), 88) for w in SIGN_WIDTHS]


def printed_signs(times: list, keys: list, clefs: list, starts: list[int], answers: dict[int, list[list]]) -> changes.Page:
    """Which of the detected changes Claude read as printed. `starts`: the first bar of every row; `answers`: {row: [what is printed on it, for every look]}. A
    sign counts when SIGN_AGREE looks at a row show it there. One at the start of a row may also stand after the last bar of the row before, as a warning."""
    def seen(bar: int, there, inside: bool = False) -> bool:
        row = max(i for i, s in enumerate(starts) if s <= bar)
        at_start = bar == starts[row] and not inside
        places = [(row, True), (row - 1, False)] if at_start else [(row, False)]
        return any(sum(any(s.at_start == start and there(s) for s in look) for look in answers.get(r, [])) >= SIGN_AGREE for r, start in places)

    looked = {r for r, looks in answers.items() if len(looks) >= SIGN_AGREE}
    row_of = {bar: max(i for i, s in enumerate(starts) if s <= bar) for bar, *_ in clefs}
    return changes.Page(
        {(bar, t) for bar, t in times if seen(bar, lambda s: layout.parse_time(s.time) == t)},
        {(bar, k, n) for bar, k, n in keys if seen(bar, lambda s: s.staff == k + 1 and s.sharps is not None and s.flats is not None and s.sharps - s.flats == n)},
        {(bar, at, k, c) for bar, at, k, c in clefs if row_of[bar] not in looked or seen(bar, lambda s: s.staff == k + 1 and s.clef == c, at > 0)},
    )


def agreed(answers: list[Printed]) -> Printed:
    """What every answer says, thing by thing. The first reading already weighed two readers, so it takes more than a majority to overrule it."""
    def every(values: list) -> object | None:
        return values[0] if len(values) >= LOOKS_WANTED and len(set(values)) == 1 else None

    width = max((len(a.clefs) for a in answers), default=0)
    return Printed(tuple(every([a.clefs[k] for a in answers if k < len(a.clefs)]) for k in range(width)),
                   tuple(every([a.keys[k] for a in answers if k < len(a.keys)]) for k in range(width)), every([a.time for a in answers]))


# --- Changing the music ---------------------------------------------------------------------------------------------------------------


def _write(score) -> str:
    return write_as_is(score)


def _key_at(m: stream.Measure) -> key.KeySignature | None:
    """The key signature a bar stands under. music21 looks only before the bar when it is asked for the context, not at what the bar itself prints."""
    return m.keySignature or m.getContextByClass(key.KeySignature)


def without_chords(xml: str) -> str:
    """The music without the chord symbols that were merged into it, so they can be put in afresh."""
    score = converter.parse(xml)
    for cs in list(score.recurse().getElementsByClass(harmony.ChordSymbol)):
        cs.activeSite.remove(cs)
    return _write(score)


def header(xml: str) -> Printed:
    """The clef and key each staff of the music opens with, and its first time signature."""
    _score, parts = best.parts_of(xml)
    clefs, keys, time = [], [], None
    for part in parts:
        opening = min(part.recurse().getElementsByClass(clef.Clef), key=lambda c: c.getOffsetInHierarchy(part), default=None)
        clefs.append(layout._clef_name(opening) if opening is not None else None)
        # the key most of the staff stands under: one row that was read without its signature is not the staff's key
        under = [k.sharps for m in part.getElementsByClass(stream.Measure) if (k := _key_at(m)) is not None]
        keys.append(Counter(under).most_common(1)[0][0] if under else None)
        sign = next(iter(part.recurse().getElementsByClass(meter.TimeSignature)), None)
        time = time or (sign and (sign.numerator, sign.denominator))
    return Printed(tuple(clefs), tuple(keys), time)


def set_header(xml: str, want: Printed) -> str:
    """The music with these clefs, keys and time signature. Notes under a clef that was wrong keep their place on the staff, so their names change;
    notes that only carried the old key signature carry the new one."""
    score, parts = best.parts_of(xml)
    for i, part in enumerate(parts):
        if i < len(want.clefs) and want.clefs[i] in layout.CLEFS:
            layout.set_opening_clef(part, want.clefs[i], every_line=len(parts) == 1)
        if i < len(want.keys) and want.keys[i] is not None:
            layout.set_key(part, want.keys[i])
    if want.time:
        layout.set_time(parts, want.time)
    return _write(score)


def even_keys(xml: str) -> list[int | None]:
    """For every staff, the key to set because a row or two of it was read under another one; None where the staff has one key, or really changes key."""
    _score, parts = best.parts_of(xml)
    out = []
    for part in parts:
        under = Counter(k.sharps for m in part.getElementsByClass(stream.Measure) if (k := _key_at(m)) is not None)
        proven = changes.keys(part, None)  # a change that the notes agree with is a real one, however short
        if len(proven) > 1 and {s for _, s in proven} == set(under):
            out.append(None)
            continue
        (most, count), *others = under.most_common() or [(None, 0)]
        out.append(most if others and 1 - count / sum(under.values()) < STRAY_ROWS else None)
    return out


def lined_up(new: str, old: str) -> str:
    """The new reading under the clefs, keys and time signature the old one has, so that rows of the two can stand next to each other. A staff that
    changes key is left alone."""
    want = header(old)
    _score, parts = best.parts_of(old)
    one_key = [len({k.sharps for k in p.recurse().getElementsByClass(key.KeySignature)}) == 1 for p in parts]
    if len(best.parts_of(new)[1]) != len(parts):
        return new
    return set_header(new, Printed(want.clefs, tuple(k if one else None for k, one in zip(want.keys, one_key)), want.time))


def _wins(old: best.Row, new: best.Row) -> bool:
    """The new reading replaces what the person has only when it is clearly better. A few notes more prove nothing: they can be notes that aren't there."""
    return best.better(old, new) is new and (new.good > old.good or new.wrong < old.wrong or old.notes < best.MOST_NOTES * new.notes)


def better_of(old: str, new: str, printed_staves: int | None) -> tuple[str, int, int]:
    """The old and the new reading, row by row: the better one of each, the old one when nothing tells them apart. (the music, rows taken from the new
    reading, rows in all). When their rows or staves can't be matched, the better reading is taken whole."""
    one, a = best.parts_of(old)
    two, b = best.parts_of(new)
    first, second = best.rows_of(a), best.rows_of(b)
    beats = next((float(t.barDuration.quarterLength) for t in a[0].recurse().getElementsByClass(meter.TimeSignature)), None)
    if len(a) != len(b):
        wins = printed_staves == len(b)  # the page says how many staves a row has
        return (new if wins else old), len(second) if wins else 0, len(second)
    if len(first) != len(second):
        def whole(rows: list) -> best.Row:
            return best.measure("", [[m for row in rows for m in row[k]] for k in range(len(a))], beats)
        x, y = whole(first), whole(second)
        wins = _wins(x, y)
        log_event("double_check_compared", rows=[len(first), len(second)], old=[x.bars, x.good, x.wrong, x.notes], new=[y.bars, y.good, y.wrong, y.notes], kept="new" if wins else "old")
        return (new if wins else old), len(second) if wins else 0, len(second)
    groups = [(0, 1), (1, 3)] if len(a) == 3 else [(0, len(a))]  # a solo line and its piano are judged apart
    rows, taken = [], 0
    for x, y in zip(first, second):
        choices = [[(o := best.measure("old", x[i:j], beats)), (n := best.measure("new", y[i:j], beats)), n if _wins(o, n) else o] for i, j in groups]
        chosen = [c[2] for c in choices]
        if len({r.bars for r in chosen}) > 1:  # the solo and the piano would drift apart: the row is kept as it was
            chosen = [c[0] for c in choices]
        rows.append(chosen)
        taken += any(r.source == "new" for r in chosen)
    log_event("double_check_compared", rows=len(rows), taken=[[r.source for r in row] for row in rows])
    return (best.join(rows, beats, write_as_is) if taken else old), taken, len(rows)


def settle_chords(old: dict[int, list[str]], looks: list[dict[int, list[str]]]) -> dict[int, list[str]]:
    """Bar by bar: what both new readings of the page show, and the old chords where they differ."""
    def same(x: list[str], y: list[str]) -> bool:
        return [normalize_chord_symbol(s) for s in x] == [normalize_chord_symbol(s) for s in y]

    if len(looks) < 2:
        return old
    out = {}
    for bar in sorted({*old, *looks[0], *looks[1]}):
        a, b, was = looks[0].get(bar, []), looks[1].get(bar, []), old.get(bar, [])
        now = a if same(a, b) and not same(a, was) else was
        if now:
            out[bar] = now
    return out


# --- What to tell the person ----------------------------------------------------------------------------------------------------------


@dataclass
class Facts:
    """One reading, boiled down to the things that are compared."""
    bars: int
    staves: int
    clefs: list[str]
    keys: list[int]
    time: str
    wrong: int
    rests: int
    numbers: tuple[int, int]
    pitches: list[tuple] = field(default_factory=list)  # for every bar, the notes of each staff
    lines: list[tuple] = field(default_factory=list)  # the same without sharps and flats
    lengths: list[tuple] = field(default_factory=list)
    chords: dict[int, list[str]] = field(default_factory=dict)
    bar_keys: list[tuple] = field(default_factory=list)  # the key signature every bar stands under


def facts(xml: str, analysis: Analysis) -> Facts:
    score, parts = best.parts_of(without_chords(xml))
    pitches, places, lengths, bar_keys = [], [], [], []
    for bars in zip(*[p.getElementsByClass(stream.Measure) for p in parts]):
        notes = [[(p, float(n.duration.quarterLength)) for n in m.recurse().notes for p in n.pitches] for m in bars]
        pitches.append(tuple(tuple(p.nameWithOctave for p, _ in staff) for staff in notes))
        places.append(tuple(tuple(f"{p.step}{p.octave}" for p, _ in staff) for staff in notes))
        bar_keys.append(tuple(k.sharps if (k := _key_at(m)) is not None else 0 for m in bars))
        lengths.append(tuple(tuple(float(n.duration.quarterLength) for n in m.recurse().notesAndRests) for m in bars))
    head = header(xml)
    chords: dict[int, list[str]] = {}
    for c in analysis.chords:
        if c.measure is not None:
            chords.setdefault(c.measure, []).append(c.symbol)
    rests = sum(1 for p in parts for n in p.recurse().getElementsByClass(note.Rest) if not n.style.hideObjectOnPrint)
    del score
    return Facts(analysis.measures, len(parts), [c or "none" for c in head.clefs], [k or 0 for k in head.keys], ", ".join(analysis.time_signatures) or "none",
                 analysis.wrong_length_measures, rests, (analysis.first_measure, analysis.last_measure), pitches, places, lengths, chords, bar_keys)


def _count(n: int, one: str) -> str:
    return f"{n} {one}{'' if n == 1 else 's'}"


def _bars(numbers: list[int]) -> str:
    shown = ", ".join(map(str, numbers[:8]))
    return f"bar{'' if len(numbers) == 1 else 's'} {shown}" + (f" and {len(numbers) - 8} more" if len(numbers) > 8 else "")


def _listed(values: list[str]) -> str:
    return values[0] if len(set(values)) == 1 else ", ".join(values)


def compare(ticked: list[str], old: Facts | None, new: Facts, unsure: set[str]) -> list[dict]:
    """For everything that was checked: whether it changed, and a short sentence about it. `unsure`: what couldn't be made out on the photo. `old` is None for a
    song saved before the double check existed: its page was read afresh, and there is nothing to compare with."""
    if old is None:
        return [{**c, "changed": True, "text": c["text"].replace("still ", "now ", 1) if c["text"].startswith("still ") else "read again"} for c in compare(ticked, new, new, set())]
    level = len(old.pitches) == len(new.pitches) and old.staves == new.staves
    first = new.numbers[0]

    def differs(a: list, b: list) -> list[int]:
        return [first + i for i, (x, y) in enumerate(zip(a, b)) if x != y] if level else []

    notes, rhythm = differs(old.pitches, new.pitches), differs(old.lengths, new.lengths)
    signs = [first + i for i, (a, b, x, y) in enumerate(zip(old.pitches, new.pitches, old.lines, new.lines)) if a != b and x == y] if level else []
    moved = [first + i for i, (x, y) in enumerate(zip(old.lines, new.lines)) if x != y and sorted(n for s in x for n in s) == sorted(n for s in y for n in s)] if level else []
    chords = [b for b in sorted({*old.chords, *new.chords}) if old.chords.get(b) != new.chords.get(b)]

    rekeyed = differs(old.bar_keys, new.bar_keys)

    def keys(f: Facts) -> str:
        return _listed([layout._key_text(k) for k in f.keys])

    now = {
        "bars": (old.bars != new.bars, f"changed from {old.bars} to {new.bars}", f"still {new.bars}"),
        "notes": (bool(notes) or not level, f"changed in {_bars(notes)}" if level else "read again throughout", "no better reading was found"),
        "key": (old.keys != new.keys or bool(rekeyed), f"changed from {keys(old)} to {keys(new)}" if old.keys != new.keys else f"{_bars(rekeyed)} had the wrong one; now {keys(new)} throughout", f"still {keys(new)}"),
        "time": (old.time != new.time, f"changed from {old.time} to {new.time}", f"still {new.time}"),
        "clefs": (old.clefs != new.clefs, f"changed from {_listed(old.clefs)} to {_listed(new.clefs)}, and the notes were renamed to match", f"still {_listed(new.clefs)}"),
        "chords": (bool(chords), f"changed in {_bars(chords)}", "still the same" if new.chords else "none were found"),
        "staff": (bool(moved) or old.staves != new.staves, f"notes moved in {_bars(moved)}" if moved else "read again throughout", "no better reading was found"),
        "accidentals": (bool(signs), f"changed in {_bars(signs)}", "no better reading was found"),
        "bar_numbers": (old.numbers != new.numbers, f"now {new.numbers[0]} to {new.numbers[1]}", f"still {new.numbers[0]} to {new.numbers[1]}"),
        "beats": (bool(rhythm) or old.wrong != new.wrong, f"{_count(new.wrong, 'bar')} still {'does' if new.wrong == 1 else 'do'}n't add up; it was {old.wrong}" if new.wrong else "every bar adds up now" if old.wrong
                  else f"changed in {_bars(rhythm)}", f"{_count(new.wrong, 'bar')} still {'does' if new.wrong == 1 else 'do'}n't add up" if new.wrong else "every bar adds up"),
        "joined": (old.staves != new.staves, f"changed from {old.staves} to {new.staves} staves in each row", f"still {_count(new.staves, 'staff').replace('staffs', 'staves')} in each row"),
        "rests": (old.rests != new.rests, f"changed from {old.rests} to {new.rests}", f"still {new.rests}"),
    }
    out = []
    for name in ticked:
        changed, yes, no = now[name]
        text = yes if changed else f"{no}. I couldn't make it out for certain on the photo" if name in unsure else no
        out.append({"category": name, "label": CATEGORIES[name], "changed": changed, "text": text})
    return out


def in_words(changes: list[dict]) -> str:
    """The reply in the chat."""
    changed = [c for c in changes if c["changed"]]
    lead = ("I checked the page again and updated the reading." if changed else "I checked the page again and nothing changed.")
    return lead + "\n\n" + "\n".join(f"- **{c['label']}:** {c['text']}." for c in changes)
