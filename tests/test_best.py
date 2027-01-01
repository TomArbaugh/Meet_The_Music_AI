"""Cuts that go round the notes, and the better of two readings of every row."""
import contextvars

import numpy as np
import pytest
from music21 import clef, converter, key, layout, meter, note, stream
from music21.musicxml.m21ToXml import GeneralObjectExporter
from PIL import Image, ImageDraw

from meetthemusic import best, cuts, lines, progress


def music(*staves, sharps=0, sign=clef.BassClef):
    """staves: each a list of rows, each row a list of bars, each bar a list of (pitch or None for a rest, length)."""
    parts = []
    for rows in staves:
        part, number = stream.Part(), 0
        for row in rows:
            for i, bar in enumerate(row):
                number += 1
                m = stream.Measure(number=number)
                if i == 0:
                    m.insert(0, layout.SystemLayout(isNew=True))
                if number == 1:
                    for x in (sign(), key.KeySignature(sharps), meter.TimeSignature("4/4")):
                        m.insert(0, x)
                for name, length in bar:
                    m.append(note.Note(name, quarterLength=length) if name else note.Rest(quarterLength=length))
                part.append(m)
        parts.append(part)
    return GeneralObjectExporter(stream.Score(parts)).parse().decode()


FULL, SHORT, REST = [("C3", 1)] * 4, [("C3", 1)] * 3, [(None, 4)]


def names(xml):
    return [[[n.nameWithOctave for n in m.notes] for m in p.getElementsByClass(stream.Measure)] for p in converter.parse(xml).parts]


def test_every_row_comes_from_the_reading_that_did_it_better():
    page = music([[REST, REST], [FULL, FULL]], [[FULL, FULL], [FULL, FULL]], [[FULL, FULL], [FULL, FULL]])
    got = best.best_of_each(page, {"solo": {1: music([[FULL, FULL]]), 2: music([[SHORT, FULL]])}, "piano": {1: music([[FULL, SHORT]], [[FULL, FULL]])}}, 4)
    assert [t["solo"]["taken"] for t in got.taken] == ["row", "page"] and [t["piano"]["taken"] for t in got.taken] == ["page", "page"]
    assert [[len(b) for b in staff] for staff in names(got.musicxml)] == [[4, 4, 4, 4]] * 3 and got.bars_per_line == [2, 2]
    assert [len(v) for v in got.second] == [15, 7, 8]


def test_the_solo_never_drifts_away_from_the_piano():
    page = music([[FULL, FULL]], [[FULL, FULL]], [[FULL, FULL]])
    long = music([[FULL, FULL, FULL]])
    got = best.best_of_each(page, {"solo": {1: long}, "piano": {}}, 4)
    assert got.taken[0]["solo"]["taken"] == "page" and got.taken[0]["same_bars"]  # three good bars, but the piano has two
    two_staves = music([[FULL, FULL], [FULL]], [[FULL, FULL], [FULL]])  # the whole page had no solo staff at all
    got = best.best_of_each(two_staves, {"solo": {1: long, 2: music([[FULL]])}, "piano": {}}, 4)
    assert [len(staff) for staff in names(got.musicxml)] == [4, 4, 4] and not got.taken[0]["same_bars"]  # the short staff is filled out, so row 2 starts together


def test_a_row_neither_reading_has_leaves_the_whole_page_as_it_is():
    assert best.best_of_each(music([[FULL]], [[FULL]]), {"solo": {}, "piano": {1: music([[FULL]], [[FULL]])}}, 4) is None
    assert best.best_of_each(music([[FULL]], [[FULL]]), {"piano": {}}, 4) is None


def test_a_whole_page_that_is_right_is_not_read_again():
    good = music([[FULL, FULL], [FULL]], [[FULL, FULL], [FULL]])
    assert best.nothing_to_gain(good, 4, 3, 2)
    assert not best.nothing_to_gain(good, 4, 4, 2)  # a bar short of what Claude counted
    assert not best.nothing_to_gain(good, 4, None, 2)  # nothing to compare with
    assert not best.nothing_to_gain(good, 4, 3, 3)  # the solo staff is missing
    assert not best.nothing_to_gain(music([[FULL, SHORT], [FULL]], [[FULL, FULL], [FULL]]), 4, 3, 2)  # a bar doesn't add up
    assert not best.nothing_to_gain(music([[REST, REST], [FULL]], [[FULL, FULL], [FULL]]), 4, 3, 2)  # a staff of a row came out empty
    assert best.nothing_to_gain(good, 4, 3, 2, 4) and not best.nothing_to_gain(good, 4, 3, 2, 5)  # a fifth staff on the photo: a solo that comes in on row 2


def test_a_solo_that_comes_in_later_rests_until_then():
    page = music([[FULL, FULL], [FULL]], [[FULL, FULL], [FULL]], sharps=3)  # the whole page had no solo staff
    got = best.best_of_each(page, {"solo": {1: "", 2: music([[FULL]], sharps=3)}, "piano": {1: music([[FULL, FULL]], [[FULL, FULL]], sharps=3)}}, 4, 3)
    assert [[len(b) for b in staff] for staff in names(got.musicxml)] == [[0, 0, 4], [4, 4, 4], [4, 4, 4]] and got.bars_per_line == [2, 1]
    solo = converter.parse(got.musicxml).parts[0]
    first = solo.getElementsByClass(stream.Measure)[0]
    assert first.clef.sign == "F" and first.keySignature.sharps == 3 and first.timeSignature.ratioString == "4/4"
    assert got.pieces == 3 and "solo" not in got.taken[0]


def test_a_reading_of_one_row_never_replaces_the_whole_page():
    page = music(*[[[FULL] * 4, [FULL] * 3, [FULL] * 4]] * 2)
    one_row = {"piano": {1: music([[FULL] * 4], [[FULL] * 4])}}
    assert best.best_of_each(page, one_row, 4, 11) is None and best.best_of_each(page, one_row, 4) is None


def test_rows_replace_a_whole_page_that_was_read_wrong():
    rows = {"piano": {t: music([[FULL] * 2], [[FULL] * 2]) for t in (1, 2, 3)}}
    page = music([[FULL] * 4] * 4)  # every staff taken for a row of its own
    got = best.best_of_each(page, rows, 4, 6)
    assert got is not None and got.bars_per_line == [2, 2, 2] and got.from_rows == 3


def _row(good, wrong, notes, bars=4):
    return best.Row("", [], bars, good, wrong, notes)


def test_what_makes_a_reading_better():
    first, second = _row(4, 0, 16), _row(4, 0, 16)
    assert best.better(first, second) is first
    for worse, good in ((_row(3, 1, 16), _row(4, 0, 15)), (_row(4, 0, 8), _row(4, 0, 16)), (_row(4, 0, 15), _row(4, 0, 16))):
        assert best.better(worse, good) is good and best.better(good, worse) is good
    swallowed, right = _row(3, 3, 41), _row(6, 0, 12)  # the piano's staff took in the solo's notes
    assert best.better(swallowed, right) is right
    assert best.better(_row(5, 0, 17, bars=5), second, expected=4) is second  # a bar too many, though it adds up


def test_a_single_line_page_is_put_together_line_by_line():
    page, rows = music([[FULL, SHORT], [FULL, FULL]], sharps=2), music([[FULL, FULL], [SHORT, FULL]], sharps=2)
    got = best.best_lines(page, rows, [2, 2], 4, "bass")
    assert [t["taken"] for t in got.taken] == ["row", "page"] and [len(b) for b in names(got.musicxml)[0]] == [4, 4, 4, 4]
    second_line = converter.parse(got.musicxml).parts[0].getElementsByClass(stream.Measure)[2]
    assert second_line.getElementsByClass(key.KeySignature)[0].sharps == 2  # it no longer follows the line it was read after
    assert best.best_lines(page, music([[FULL, FULL]]), [2, 2], 4, "bass") is None


def test_the_second_reading_is_only_skipped_when_nothing_could_be_better():
    def look(xml, said):
        return lines.needs_second_look(lines.fit(xml, "bass"), [said], said)
    assert look(music([[FULL, FULL]]), 2) == ""
    assert "add up" in look(music([[FULL, [("C3", 1)] * 5]]), 2) and "counts differ" in look(music([[FULL, FULL]]), 3)


def _page_with_two_staves():
    """Two staves; a note far under the upper one on the left, a note far over the lower one on the right, both past the middle of the gap."""
    page = Image.new("RGB", (800, 500), "white")
    draw = ImageDraw.Draw(page)
    for top in (100, 300):
        for i in range(5):
            draw.line((0, top + 12 * i, 799, top + 12 * i), fill="black", width=2)
    draw.ellipse((200, 240, 216, 252), fill="black")
    draw.line((216, 148, 216, 246), fill="black", width=2)
    draw.ellipse((600, 190, 616, 202), fill="black")
    draw.line((600, 196, 600, 300), fill="black", width=2)
    return page


def test_a_cut_goes_under_the_lowest_and_over_the_highest_note():
    page = _page_with_two_staves()
    ink = cuts.Ink(page, 12)
    path = cuts.path_between(ink, (148, 148), (300, 300))
    assert path[208] > 252 and path[608] < 190 and cuts.crossed(ink, path) == 0
    assert all(148 < y < 300 for y in path)


def test_the_strip_holds_whole_notes_and_nothing_of_the_neighbour():
    page = _page_with_two_staves()
    path = cuts.path_between(cuts.Ink(page, 12), (148, 148), (300, 300))
    picture, top = cuts.strip(page, np.zeros(800, int) + 60, path, (148, 148))
    dark = np.asarray(picture.convert("L")) < 128
    assert top == 60 and dark[240 - top:252 - top, 200:216].sum() > 100  # the low note is there
    assert not dark[185 - top:, 590:620].any()  # the lower staff's high note is painted over


def test_a_solo_staff_the_note_reader_missed_is_found_by_its_lines():
    ink = cuts.Ink(_page_with_two_staves(), 12)
    top, bottom = cuts.staff_between(ink, (40, 40), (290, 290))
    assert top == pytest.approx((100, 100), abs=4) and bottom == pytest.approx((148, 148), abs=4)
    assert cuts.staff_between(ink, (160, 160), (290, 290)) is None


def test_the_note_reader_leaves_time_to_finish():
    def photo():
        now = progress.begin(180)
        before = progress.time_left()
        progress.keep_back(12)
        now.started -= 170
        return before > 179, progress.time_left() < 0

    assert contextvars.copy_context().run(photo) == (True, True)
    assert progress.time_left() == float("inf")


def test_the_score_is_the_share_of_notes_that_can_be_trusted():
    long = [("D3", 1)] * 5
    xml = music([[FULL, long, FULL]])
    share = best.score(xml, xml, None, 4, 1)[0]
    assert share == pytest.approx(100 * 8 / 13, abs=0.1)  # the notes of the bar that doesn't add up aren't sure
    assert best.score(xml, xml, best.voices_of(xml), 4, 1)[0] == 100  # unless a second reading found the same ones
    assert best.score(xml, xml, [[72] * 13], 4, 1)[0] == share
    good = music([[FULL]])
    assert best.score(good, good, None, 4, 1)[0] == 100 and best.score(good, good, None, 4, 2)[0] == 50  # a staff is missing
    assert best.score(music([[REST]]), good, None, 4, 1)[0] == 0


def _post(monkeypatch, first, **settings):
    import io
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from meetthemusic import main
    page = Image.new("RGB", (1000, 1000), "white")
    monkeypatch.setattr(main.settings, "llm_provider", "none")
    for name, value in settings.items():
        monkeypatch.setattr(main.settings, name, value)
    monkeypatch.setattr(main, "read_music", lambda image, s, hint=None, **kw: SimpleNamespace(musicxml=first, rotation=0, staffs=1, attempts=[], upright_image=page))
    data = io.BytesIO()
    page.save(data, "JPEG")
    return TestClient(main.app).post("/api/analyze", files={"image": ("page.jpg", data.getvalue(), "image/jpeg")})


def test_a_reading_under_90_is_turned_down_with_an_apology(monkeypatch):
    bad = music([[FULL, [("D3", 1)] * 5, FULL]])
    r = _post(monkeypatch, bad)
    assert r.status_code == 422 and r.json()["error"]["message"] == "I'm sorry, this picture cannot be read"
    assert _post(monkeypatch, bad, min_score=50).status_code == 200
    assert _post(monkeypatch, music([[FULL, FULL]])).status_code == 200
