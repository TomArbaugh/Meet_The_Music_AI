"""The clef and key at the start of every staff (meetthemusic/starts.py): who decides, and that the note reader and the rest of the reading use it."""
import asyncio
import json
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from meetthemusic import main, starts, systems
from meetthemusic.songs import Staff as Box


@pytest.fixture(autouse=True)
def forget():
    starts.remember([], 0)
    yield
    starts.remember([], 0)


def seen(clef=None, sure=0.0, key=None, key_sure=0.9):
    return {"clef": [clef, sure] if clef else None, "key": [key, key_sure] if key is not None else None}


def start(y, *looks, space=10.0):
    return starts.Start([(100.0, y), (1000.0, y)], space, list(looks))


def box(y):
    return Box(100, y - 20, 1000, y + 20)


def answer(line, clef):
    return SimpleNamespace(line=line, clef=clef, sharps=5, flats=0, time="3/4")


def test_homr_decides_when_it_is_sure_and_claude_is_not_heard():
    a = start(200, seen("bass", .85, -3))
    starts.settle([a], [answer(1, "treble")], [box(200)])
    assert (a.clef, a.sharps, a.by) == ("bass", -3, "homr")


def test_the_sharpened_look_counts_when_the_first_is_unsure():
    a = start(200, seen("bass", .84, 1), seen("bass", .9, 2))
    starts.settle([a], [], [])
    assert (a.clef, a.sharps, a.by) == ("bass", 2, "sharpened")


def test_claude_gives_the_clef_but_never_the_key():
    a = start(200, seen("treble", .5, 1, .6), seen("treble", .4, 3, .8))
    starts.settle([a], [answer(1, "bass")], [box(205)])
    assert (a.clef, a.sharps, a.by) == ("bass", 3, "claude")


def test_a_staff_nobody_sees_a_clef_on_stays_unknown():
    a, b = start(200, seen("treble", .5, 0), seen()), start(400, seen("bass", .9, 0))
    starts.settle([a, b], [answer(1, None), answer(2, None)], [box(200), box(400)])
    starts.remember([a, b], 0)
    assert a.clef is None and starts.known() == [b] and starts.first() is b


def test_claudes_answer_goes_to_the_staff_at_that_height():
    a, b = start(200, seen(), seen()), start(400, seen(), seen())
    starts.settle([a, b], [answer(1, "alto")], [box(395)])
    assert (a.clef, b.clef) == (None, "alto")


def test_only_the_page_that_way_up_is_told_to_the_note_reader():
    a = start(200, seen("bass", .9, -1))
    starts.settle([a], [], [])
    starts.remember([a], 180)
    assert starts.for_page(0) == {}
    assert json.loads(starts.for_page(180)["MT_STARTS"])["starts"] == [{"line": [[100.0, 200], [1000.0, 200]], "clef": "bass", "sharps": -1}]


def test_every_piece_cut_from_the_page_is_told_its_own_start():
    a, b = start(200, seen("bass", .9, 1)), start(400, seen("treble", .9, 3))
    starts.settle([a, b], [], [])
    starts.remember([a, b], 0)
    at = lambda y: starts.of_staff({"min_x": 100, "tl": y - 20, "bl": y + 20, "unit": 10})  # noqa: E731
    starts.rows({("line", 1): [at(202)], ("line", 2): [at(300)], ("piano", 1): [at(400), None]})
    told, whole = starts.for_row("line", 1)
    assert whole and json.loads(told["MT_STARTS"]) == {"by": "order", "starts": [{"clef": "bass", "sharps": 1}]}
    assert starts.for_row("line", 2) == ({}, False)
    assert starts.for_row("piano", 1)[1] is False


def test_a_line_with_a_settled_clef_is_not_put_under_the_pages():
    xml = ('<?xml version="1.0"?><score-partwise version="3.1"><part-list><score-part id="P1"><part-name/></score-part></part-list><part id="P1"><measure number="1"><attributes><divisions>1</divisions>'
           "<clef><sign>F</sign><line>4</line></clef></attributes><note><pitch><step>C</step><octave>3</octave></pitch><duration>4</duration></note></measure></part></score-partwise>")
    piece = systems.Piece(tag=1, top=0, musicxml=xml, clef_printed=True, settled=True)
    systems.continue_clefs([piece], "treble")
    assert piece.musicxml == xml


def test_claude_is_not_waited_for_when_homr_is_sure_everywhere():
    async def go(found):
        task = asyncio.ensure_future(asyncio.sleep(60))
        await main._settle_starts(found, task, Image.new("RGB", (50, 50)), 90)
        assert not task.done()
        task.cancel()
        return starts.known(90)

    assert [s.clef for s in asyncio.run(go([start(200, seen("bass", .9, 0))]))] == ["bass"]


def test_a_failure_leaves_the_reading_as_it_was(monkeypatch):
    def broken(*_):
        raise RuntimeError("no")
    monkeypatch.setattr(starts, "look", broken)
    assert asyncio.run(main._homrs_starts(Image.new("RGB", (60, 50)), None, 0)) == []


@pytest.mark.parametrize("height", [1800, 560])
def test_every_staff_is_found_on_a_whole_page_and_on_one_cut_short(height):
    gray = np.full((height, 1400), 255, np.uint8)
    tops = range(150, height - 150, 220)
    for top in tops:
        for i in range(5):
            gray[top + 16 * i:top + 16 * i + 2, 100:1300] = 0
    page = starts._as_a_page(gray)
    found = starts.find(page)
    assert [round(float(np.median(s.line(s.x, 2))) / 10) for s in found] == [round((top + 32) / 10) for top in tops]
    assert len(starts.starts(page, found, None)) == len(tops)


def page_of(*keys, staves=3):
    """A page of that many staves to a line, whose starts have these keys, top to bottom."""
    found = [start(200 + 100 * i, seen("bass", .9, k)) for i, k in enumerate(keys)]
    starts.settle(found, [], [])
    starts.remember(found[::-1], 0)
    return found


def test_each_staff_of_a_line_has_its_own_key():
    page_of(1, 3, 3, 1, 3, 3)
    assert starts.keys_of_parts(3, 2) == [1, 3, 3]
    assert starts.keys_of_parts(3, 3) == starts.keys_of_parts(3, 1) == [None] * 3  # a staff wasn't found: whose is whose isn't known
    starts.remember([], 0)
    assert starts.keys_of_parts(3, 2) == [None] * 3


def test_an_unknown_start_gives_no_key():
    found = [start(200, seen()), start(300, seen("treble", .9, 3))]
    starts.settle(found, [], [])
    starts.remember(found, 0)
    assert starts.keys_of_parts(2, 1) == [None, 3]
