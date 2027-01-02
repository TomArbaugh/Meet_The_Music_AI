"""A change of key or time partway counts if, and only if, a new signature was read there and the notes under it agree."""
import pytest
from music21 import clef, converter, key, layout as m21_layout, meter, note, stream

from meetthemusic import best, changes, confidence, recheck
from meetthemusic.analysis import write_as_is
from meetthemusic.layout import Layout, apply_layout, drop_unproven_changes

SCALE = {0: ["F4", "C4", "G4", "B4"], 2: ["F#4", "C#4", "G4", "B4"], 1: ["F#4", "C4", "G4", "B4"], -2: ["F4", "C4", "B-4", "E-4"]}


def staff(bars, times=(), keys=(), rows=(5,)):
    """bars: (beats, the key its notes are in). times, keys: {bar: signature} as the note reader wrote them, right or wrong; bars count from 1."""
    part = stream.Part()
    for i, (beats, sharps) in enumerate(bars, 1):
        m = stream.Measure(number=i)
        if i == 1:
            m.insert(0, clef.TrebleClef())
        if i in rows:
            m.insert(0, m21_layout.SystemLayout(isNew=True))
        if i in dict(times):
            m.insert(0, meter.TimeSignature(dict(times)[i]))
        if i in dict(keys):
            m.insert(0, key.KeySignature(dict(keys)[i]))
        for k in range(beats):
            m.append(note.Note(SCALE[sharps][k % 4], quarterLength=1))
        part.append(m)
    return part


def xml(*parts):
    return write_as_is(stream.Score(list(parts)))


def signs(music):
    """([(bar, time)], [(bar, sharps)]) of the first staff."""
    _score, parts = best.parts_of(music)
    bars = changes.bars_of(parts[0])
    return ([(i, t.ratioString) for i, m in enumerate(bars, 1) for t in m.getElementsByClass(meter.TimeSignature)],
            [(i, k.sharps) for i, m in enumerate(bars, 1) for k in m.getElementsByClass(key.KeySignature)])


def beats(*counts):
    return [(n, 0) for n in counts]


# --- time


@pytest.mark.parametrize("counts, read, page, want", [
    ((4, 4, 3, 3, 4, 4, 4, 4), {1: "4/4", 3: "3/4", 5: "4/4"}, (4, 4), [(1, "4/4"), (3, "3/4"), (5, "4/4")]),  # in the middle of a line, and back
    ((4, 4, 3, 3, 3, 3, 3), {1: "4/4", 3: "3/4", 5: "4/4"}, (4, 4), [(1, "4/4"), (3, "3/4")]),  # the 4/4 of the next line isn't there: its bars hold three
    ((4, 4, 4, 4, 4, 4), {1: "4/4", 3: "3/4"}, (4, 4), [(1, "4/4")]),  # a sign the notes don't agree with
    ((4, 4, 3, 4, 4, 4, 4), {1: "4/4", 3: "3/4"}, (4, 4), [(1, "4/4")]),  # one short bar under it is no change
    ((4, 4, 3, 3, 4, 4), {1: "4/4"}, (4, 4), [(1, "4/4")]),  # the bars change, but no sign was read
    ((4, 4, 4, 4), {1: "4/4", 3: "2/2"}, (4, 4), [(1, "4/4")]),  # bars of the same length can't tell
    ((3, 3, 4, 4, 4, 4), {1: "3/4", 3: "4/4"}, (4, 4), [(1, "3/4"), (3, "4/4")]),  # the page opens in the rarer one
    ((4, 4, 4, 4), {1: "3/4"}, (4, 4), [(1, "4/4")]),  # the opening one misread
])
def test_a_change_of_time(counts, read, page, want):
    out, _ = apply_layout(xml(staff(beats(*counts), read)), Layout(time=page))
    assert signs(out)[0] == want
    assert signs(drop_unproven_changes(out)[0])[0] == want  # looking again changes nothing


def test_the_staves_of_a_page_change_time_together():
    solo, piano = staff(beats(4, 4, 3, 3), {1: "4/4"}), staff(beats(4, 4, 3, 3), {1: "4/4", 3: "3/4"})
    assert signs(apply_layout(xml(solo, piano), Layout(time=(4, 4)))[0])[0] == [(1, "4/4"), (3, "3/4")]
    solo, piano = staff(beats(4, 4, 4, 4), {1: "4/4"}), staff(beats(4, 4, 3, 4), {1: "4/4", 3: "3/4"})
    assert signs(apply_layout(xml(solo, piano), Layout(time=(4, 4)))[0])[0] == [(1, "4/4")]


def test_filling_rests_do_not_hide_a_short_bar():
    part = staff(beats(4, 4, 3, 3), {1: "4/4", 3: "3/4"})
    for m in changes.bars_of(part)[2:]:
        rest = note.Rest(quarterLength=1)
        rest.style.hideObjectOnPrint = True
        m.append(rest)
    assert changes.times([part], (4, 4)) == [(0, (4, 4)), (2, (3, 4))]


# --- key


@pytest.mark.parametrize("sounds, read, page, want", [
    ((0, 0, 2, 2, 2, 2), {1: 0, 3: 2}, 0, [(1, 0), (3, 2)]),  # in the middle of a line
    ((2, 2, 0, 0, 2, 2), {1: 2, 3: 0, 5: 2}, 2, [(1, 2), (3, 0), (5, 2)]),  # there and back
    ((0, 0, 0, 0, 0, 0), {1: 0, 3: 2}, 0, [(1, 0)]),  # a sign the notes don't agree with
    ((0, 0, 2, 2, 2, 2), {1: 0}, 0, [(1, 0)]),  # sharps on the notes, but no sign was read
    ((1, 1, 1, 1, 1, 1), {1: 0, 5: 1}, 1, [(1, 1)]),  # the first line misread
    ((0, 0, 0, 2, 2, 2), {1: 0, 3: 2}, 0, [(1, 0)]),  # not in the bar with the sign
])
def test_a_change_of_key(sounds, read, page, want):
    out, _ = apply_layout(xml(staff([(4, k) for k in sounds], {1: "4/4"}, read)), Layout(sharps=page))
    assert signs(out)[1] == want
    assert signs(drop_unproven_changes(out)[0])[1] == want


def test_with_no_notes_to_go_by_the_key_stays():
    part = staff([(1, 0)] * 6, {1: "1/4"}, {1: 0, 3: -1})  # nothing but F
    assert changes.keys(part, 0) == [(0, 0)]


def test_a_page_with_several_staves_loses_only_the_changes_that_are_not_real():
    solo = staff([(4, 1)] * 6, {1: "4/4"}, {1: 1, 3: 0, 5: 1})
    piano = staff([(4, 0)] * 2 + [(4, 2)] * 4, {1: "4/4"}, {1: 0, 3: 2})
    out, said = drop_unproven_changes(xml(solo, piano))
    assert [changes.keys(p, None) for p in best.parts_of(out)[1]] == [[(0, 1)], [(0, 0), (2, 2)]]
    assert signs(out)[1] == [(1, 1)] and said["dropped"] == ["no sharps or flats at bar 3 of staff 1", "1 sharp at bar 5 of staff 1"]


def test_a_solo_keeps_its_own_key_when_its_first_line_was_missed():
    """Dragon 6: the solo is printed in G over a piano in A. The note reader missed it on the first line, which was filled with rests in the piano's key."""
    solo = staff([(4, 1)] * 6, {1: "4/4"}, {1: 3, 5: 1})
    for m in changes.bars_of(solo)[:4]:
        for n in list(m.notes):
            m.replace(n, note.Rest(quarterLength=1))
    sharp = changes.bars_of(solo)[4]
    for n in list(sharp.notes):
        n.pitch = note.Note("C#4").pitch  # more like A than G
    piano = staff([(4, 2)] * 6, {1: "4/4"}, {1: 3})
    music = xml(solo, piano)
    opens = lambda out: [changes.keys(p, None) for p in best.parts_of(out)[1]]  # noqa: E731
    assert opens(drop_unproven_changes(music)[0])[0] == [(0, 3)]  # what went wrong
    asked = []
    out, _ = drop_unproven_changes(music, None, lambda staves, lines: asked.append((staves, lines)) or [1, 3])
    assert opens(out) == [[(0, 1)], [(0, 3)]] and asked == [(2, 2)]
    assert opens(drop_unproven_changes(music, None, lambda staves, lines: [None, None])[0])[0] == [(0, 3)]


def test_nothing_is_touched_when_there_is_nothing_to_drop():
    music = xml(staff(beats(4, 4, 3, 3), {1: "4/4", 3: "3/4"}, {1: 0}))
    assert drop_unproven_changes(music)[0] is music


# --- the written change: Claude has to read it on the photo too


def sign(staff=1, start=False, key=None, time=None, clef=None):
    from meetthemusic.llm import PrintedSign
    return PrintedSign(staff=staff, at_start=start, clef=clef, sharps=None if key is None else max(key, 0), flats=None if key is None else max(-key, 0), time=time)


def twice(answers):
    """Two of three looks show this, and one shows nothing."""
    return {row: [signs, [], signs] for row, signs in answers.items()}


MIDDLE = xml(staff([(4, 0)] * 2 + [(3, 2)] * 6, {1: "4/4", 3: "3/4"}, {1: 0, 3: 2}))
START = xml(staff([(4, 0)] * 4 + [(3, 2)] * 4, {1: "4/4", 5: "3/4"}, {1: 0, 5: 2}))


@pytest.mark.parametrize("music, bar, answers, time, sharps", [
    (MIDDLE, 3, {0: [sign(start=True, key=0, time="C"), sign(key=2, time="3/4")]}, "3/4", 2),
    (MIDDLE, 3, {0: [sign(key=2), sign(time="3/4")]}, "3/4", 2),
    (MIDDLE, 3, {0: [sign(start=True, key=2, time="3/4")]}, None, None),  # only at the start of the line, which is somewhere else
    (MIDDLE, 3, {0: [sign(key=1, time="6/8")]}, None, None),  # something else is printed
    (MIDDLE, 3, {0: []}, None, None),
    (MIDDLE, 3, {1: [sign(key=2, time="3/4")]}, None, None),  # on another line
    (START, 5, {1: [sign(start=True, key=2, time="3/4")]}, "3/4", 2),
    (START, 5, {1: [sign(start=True, key=2)]}, None, 2),
    (START, 5, {0: [sign(key=2, time="3/4")]}, "3/4", 2),  # the warning at the end of the line before
    (START, 5, {1: [sign(start=True, key=0)]}, None, None),
    (START, 5, {}, None, None),  # Claude couldn't be asked
])
def test_a_change_counts_only_if_claude_reads_it_there_too(music, bar, answers, time, sharps):
    parts = best.parts_of(music)[1]
    times, keys = changes.detected(parts, (4, 4), 0)
    assert times == [(bar - 1, (3, 4))] and keys == [(bar - 1, 0, 2)]
    page = recheck.printed_signs(times, keys, [], changes.line_starts(parts), twice(answers))
    out, _ = apply_layout(music, Layout(sharps=0, time=(4, 4)), page)
    assert signs(out) == ([(1, "4/4")] + [(bar, time)] * bool(time), [(1, 0)] + [(bar, sharps)] * bool(sharps))
    assert signs(drop_unproven_changes(music, page)[0]) == signs(out)


def test_a_printed_change_still_needs_the_notes_after_it():
    music = xml(staff([(4, 0)] * 8, {1: "4/4", 3: "3/4"}, {1: 0, 3: 2}))
    page = recheck.printed_signs([(2, (3, 4))], [(2, 0, 2)], [], [0, 4], twice({0: [sign(key=2, time="3/4")]}))
    assert page.times and page.keys
    assert signs(apply_layout(music, Layout(sharps=0, time=(4, 4)), page)[0]) == ([(1, "4/4")], [(1, 0)])


def test_the_key_must_be_printed_on_the_same_staff():
    page = recheck.printed_signs([], [(2, 1, 2)], [], [0], twice({0: [sign(staff=1, key=2)]}))
    assert not page.keys and recheck.printed_signs([], [(2, 1, 2)], [], [0], twice({0: [sign(staff=2, key=2)]})).keys


def test_only_real_differences_are_detected():
    part = staff(beats(4, 4, 4, 4, 4, 4), {1: "4/4", 3: "2/2", 5: "4/4"}, {1: 0, 3: 0, 5: 0})
    assert changes.detected([part], (4, 4), 0) == ([], [])


def rows(*staves, count, parts=1, gone=()):
    from meetthemusic.pagecheck import Page, Staff
    found = recheck.rows_on(Page(space=10, staves=[Staff(left, top, right, top + 80) for left, top, right in staves], beside=[]), count, parts, list(gone))
    return found and [[top for top, _bottom in row] for row in found]


def test_the_lines_are_found_on_the_photo():
    three = [(100, 300, 1600), (100, 500, 1600), (100, 700, 1600)]
    assert rows(*three, count=3) == [[300], [500], [700]]
    assert rows((100, 100, 500), *three, count=3) == [[300], [500], [700]]  # a title in a ruled box
    assert rows(*three, (100, 900, 1600), count=3, gone=[3]) == [[300], [500], [700]]  # an empty staff at the bottom
    assert rows(*three, (100, 900, 700), (900, 905, 1600), count=4) == [[300], [500], [700], [900]]  # one line found in two pieces
    assert rows(*three, count=2) is None


def test_a_staff_that_was_missed_does_not_mix_up_the_rows_of_a_piano_page():
    tops = [100, 200, 300, 550, 650, 750, 1000, 1200]  # the last row's middle staff is missing
    assert rows(*[(100, t, 1600) for t in tops], count=3, parts=3) == [[100, 200, 300], [550, 650, 750], [1000, 1200]]
    assert rows(*[(100, t, 1600) for t in tops[:5]], count=3, parts=3) is None


class Claude:
    """`looks`: what each look at a line shows, in the order they are asked (three for the first line, then three for the next)."""

    def __init__(self, *looks, fails=False):
        self.looks, self.fails, self.asked = list(looks), fails, 0

    async def row_signs(self, jpegs, staves):
        from meetthemusic.errors import AppError, ErrorCode
        from meetthemusic.llm import RowSigns
        self.asked += 1
        assert len(jpegs) == 1 and staves == 1
        if self.fails:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "no")
        return [RowSigns(picture=1, signs=self.looks[self.asked - 1])]


def validated(monkeypatch, claude, music, ask=True):
    import asyncio

    from PIL import Image

    from meetthemusic import main
    from meetthemusic.pagecheck import Page, Staff
    monkeypatch.setattr(main, "get_llm", lambda: claude)
    monkeypatch.setattr(main, "staves_on", lambda img: Page(space=10, staves=[Staff(100, t, 1600, t + 80) for t in (300, 600)], beside=[]))
    return asyncio.run(main._changes_printed(music, Layout(sharps=0, time=(4, 4)), Image.new("RGB", (1700, 900), "white"), [], ask))


def test_claude_is_asked_about_the_line_with_the_change_and_only_then(monkeypatch):
    there, miscounted = [sign(key=2, time="3/4")], [sign(key=4, time="3/4")]
    claude = Claude(there, miscounted, there)
    page = validated(monkeypatch, claude, MIDDLE)
    assert claude.asked == 3 and page == changes.Page({(2, (3, 4))}, {(2, 0, 2)}, set())
    assert validated(monkeypatch, Claude(there, miscounted, miscounted), MIDDLE) == changes.Page({(2, (3, 4))}, set(), set())  # one look isn't enough
    start = [sign(start=True, key=2, time="3/4")]
    claude = Claude([], [], [], start, start, start)
    page = validated(monkeypatch, claude, START)
    assert claude.asked == 6 and page == changes.Page({(4, (3, 4))}, {(4, 0, 2)}, set())  # and the end of the line before
    claude = Claude()
    assert validated(monkeypatch, claude, xml(staff(beats(4, 4, 4, 4, 4), {1: "4/4"}, {1: 0}))) == changes.Page() and claude.asked == 0


def test_without_claude_nothing_changes(monkeypatch):
    for claude, ask in ((Claude(fails=True), True), (object(), True), (Claude(), False)):
        page = validated(monkeypatch, claude, MIDDLE, ask)
        assert not page.times and not page.keys


# --- clefs: the printed sign alone decides


def with_clefs(*at):
    """Four bars of C D E F, bass at the start, with these clefs: (bar, place in the bar, clef). The pitches are the ones the note reader wrote."""
    from music21 import clef, meter, note, stream
    kinds = {"treble": clef.TrebleClef, "bass": clef.BassClef}
    part = stream.Part()
    for b in range(4):
        m = stream.Measure(number=b + 1)
        if b == 0:
            m.insert(0, clef.BassClef())
            m.insert(0, meter.TimeSignature("4/4"))
        for beat, name in enumerate(("C3", "D3", "E3", "F3")):
            m.insert(beat, note.Note(name))
        for bar, place, kind in at:
            if bar == b:
                m.insert(place, kinds[kind]())
        part.append(m)
    return xml(part)


def names(music):
    part = best.parts_of(music)[1][0]
    return [" ".join(p.nameWithOctave for n in m.recurse().notes for p in n.pitches) for m in changes.bars_of(part)], [(i, at, changes.clef_name(c)) for i, at, c in changes.clefs_of(part)]


def test_a_clef_that_is_not_printed_goes_and_its_notes_keep_their_place_on_the_staff():
    from meetthemusic.layout import drop_unprinted_clefs
    music = with_clefs((1, 2.0, "treble"), (3, 0.0, "bass"))
    found = changes.detected_clefs(best.parts_of(music)[1], "bass")
    assert found == [(1, 2.0, 0, "treble"), (3, 0.0, 0, "bass")]
    page = recheck.printed_signs([], [], found, [0], twice({0: [sign(start=True, clef="bass")]}))
    out, dropped = drop_unprinted_clefs(music, page)
    # treble to bass: the same place on the staff is 12 steps lower
    assert names(out) == (["C3 D3 E3 F3", "C3 D3 G1 A1", "E1 F1 G1 A1", "C3 D3 E3 F3"], [(0, 0.0, "bass"), (3, 0.0, "bass")])
    assert dropped == ["treble clef at bar 2 of staff 1"]


def test_printed_clefs_stay_and_so_do_all_when_claude_could_not_look():
    from meetthemusic.layout import drop_unprinted_clefs
    music = with_clefs((1, 2.0, "treble"), (3, 0.0, "bass"))
    found = changes.detected_clefs(best.parts_of(music)[1], "bass")
    both = recheck.printed_signs([], [], found, [0], twice({0: [sign(clef="treble"), sign(clef="bass")]}))
    for page in (both, recheck.printed_signs([], [], found, [0], {}), recheck.printed_signs([], [], found, [0], {0: [[]]}), changes.Page()):
        assert drop_unprinted_clefs(music, page) == (music, [])


# --- the scores and the double check


def test_a_real_change_does_not_count_against_the_photo():
    music = xml(staff([(4, 0)] * 6 + [(3, 2)] * 2, {1: "4/4", 7: "3/4"}, {1: 0, 7: 2}))
    out, _ = apply_layout(music, Layout(sharps=0, time=(4, 4)))
    got = confidence.estimate(out, 1, 1, 4.0, 1, [4, 4], confidence.Evidence())
    assert got["key"].value == got["beats"].value == 100


def test_the_double_check_leaves_a_real_change_alone():
    music = xml(staff([(4, 0)] * 2 + [(3, 2)] * 4, {1: "4/4", 3: "3/4"}, {1: 0, 3: 2}))
    out = recheck.set_header(music, recheck.Printed((None,), (2,), (4, 4)))
    assert signs(out) == ([(1, "4/4"), (3, "3/4")], [(1, 0), (3, 2)])
    names = [n.name for n in converter.parse(out).recurse().notes]
    assert names == [n.name for n in converter.parse(music).recurse().notes]
