"""Only the first song on a page is read: the staves are found, the lines numbered, the photo cut, and the answer voted on."""
import asyncio
import io

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from meetthemusic import main, songs
from meetthemusic.errors import AppError, ErrorCode
from meetthemusic.llm import FirstSong, VisionReading
from meetthemusic.omr import OmrResult
from meetthemusic.pagecheck import Page, Staff
from meetthemusic.songs import cut_after, lines_of, numbered, staves_on

from .helpers import scale_musicxml

DESK = (205, 200, 190)
SPACE = 16


def music_page(staves=10, w=1200, h=1600, title_before=None, desk=DESK) -> Image.Image:
    """A page of evenly spaced five-line staves, like a scan of printed music. `title_before`: the staff number (1-based) above which a
    black block, standing in for a title, is printed."""
    img = Image.new("RGB", (w, h), desk)
    d = ImageDraw.Draw(img)
    d.rectangle((100, 100, w - 100, h - 100), fill=(245, 245, 240))
    left, right, top0 = 180, w - 180, 220
    gap = (h - 400) // staves
    for i in range(staves):
        y0 = top0 + i * gap
        if title_before == i + 1:
            d.rectangle((left, y0 - 45, left + 260, y0 - 25), fill=(0, 0, 0))
        for line in range(5):
            d.line([(left, y0 + line * SPACE), (right, y0 + line * SPACE)], fill=(20, 20, 20), width=2)
    return img


def staff(top, height=64, left=100, right=500) -> Staff:
    return Staff(left, top, right, top + height)


# ---- finding the staves and numbering the lines ----

def test_staves_are_found_in_the_photos_own_pixels():
    img = music_page(staves=6)
    found = staves_on(img)
    assert found is not None and len(found.staves) == 6 and not found.beside
    assert all(0 <= s.top < s.bottom <= img.height and 0 <= s.left < s.right <= img.width for s in found.staves)
    assert abs(found.space - SPACE) <= 2


def test_a_big_photo_is_scaled_back_to_its_own_size():
    small = music_page(staves=6, w=1200, h=1600)
    big = small.resize((2400, 3200))
    a, b = staves_on(small), staves_on(big)
    assert len(a.staves) == len(b.staves) == 6
    assert all(abs(x.top * 2 - y.top) <= 3 and abs(x.bottom * 2 - y.bottom) <= 3 for x, y in zip(a.staves, b.staves))


def test_no_staves_means_no_page():
    assert staves_on(Image.new("RGB", (1200, 1600), (245, 245, 240))) is None


def test_staves_at_one_level_are_one_numbered_line():
    # a coda printed beside the last line of music is found as a second piece at the same height
    page = Page(space=SPACE, staves=[staff(100, left=100, right=300), staff(102, left=320, right=360), staff(300, left=100, right=500)])
    assert lines_of(page) == [(100, 166), (300, 364)]


def test_the_two_staves_of_a_piano_are_separate_lines():
    page = Page(space=SPACE, staves=[staff(100), staff(220)])
    assert lines_of(page) == [(100, 164), (220, 284)]


def test_lines_are_listed_top_to_bottom_whatever_order_the_staves_came_in():
    page = Page(space=SPACE, staves=[staff(500), staff(100), staff(300)])
    assert [top for top, _ in lines_of(page)] == [100, 300, 500]


def test_the_numbers_are_drawn_in_a_strip_and_no_music_is_covered():
    img = music_page(staves=4)
    page = staves_on(img)
    out = numbered(img, page)
    strip = out.width - img.width
    assert strip > 0 and out.height == img.height
    assert out.crop((strip, 0, out.width, out.height)).tobytes() == img.convert("RGB").tobytes()  # the photo is untouched
    red = np.asarray(out)[:, :strip]
    assert ((red[..., 0] > 150) & (red[..., 1] < 80)).sum() > 100  # red numbers and ticks are in the strip


# ---- where the photo is cut ----

LINES = [(100, 200), (300, 400), (500, 600)]  # 100 px tall lines with 100 px between them


def test_the_cut_leaves_out_the_next_line_and_keeps_its_own_whole():
    img = Image.new("RGB", (800, 700), "white")
    cut = cut_after(img, LINES, 1)
    assert cut.size == (800, 275)  # a staff height below line 1 is 300; the next line starts at 300 with a quarter staff (25) to spare
    assert cut.height > LINES[0][1]  # line 1 is whole, down to its bottom
    assert cut.height <= LINES[1][0] - 25  # line 2 is left out


def test_the_cut_follows_the_same_rule_for_every_line():
    img = Image.new("RGB", (800, 700), "white")
    assert cut_after(img, LINES, 2).height == 475  # next top 500 less a quarter staff
    assert cut_after(img, LINES, 3).height == 700  # the last line: a staff height below it, or the bottom of the photo


def test_a_cut_never_goes_above_the_bottom_of_its_line():
    img = Image.new("RGB", (800, 700), "white")
    tight = [(100, 200), (205, 300)]  # the next line starts almost at once
    assert cut_after(img, tight, 1).height == 200


def test_the_ink_of_the_first_song_survives_the_cut():
    img = Image.new("RGB", (800, 700), "white")
    ImageDraw.Draw(img).rectangle((0, 190, 799, 199), fill=(0, 0, 0))  # ink at the foot of line 1 (a ledger line, say)
    ImageDraw.Draw(img).rectangle((0, 300, 799, 310), fill=(0, 0, 0))  # line 2
    cut = cut_after(img, LINES, 1)
    assert cut.size == (800, 275) and cut.getpixel((400, 195)) == (0, 0, 0)


# ---- asking Claude, and voting ----

class Asks:
    """A model whose first_song answers come from a list: a number, an exception to raise, or "slow" to take too long."""

    def __init__(self, answers, title="Part Two"):
        self.answers, self.title, self.calls = list(answers), title, 0

    async def first_song(self, jpeg):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if answer == "slow":
            await asyncio.sleep(5)
        return FirstSong(second_song_line=answer, second_title=self.title)


def ask_about(monkeypatch, answers, img=None, settings_on=True):
    model = Asks(answers)
    monkeypatch.setattr(main, "get_llm", lambda: model)
    monkeypatch.setattr(main.settings, "first_song_only", settings_on)
    warnings = []
    result = asyncio.run(main._first_song_only(img or music_page(staves=6), warnings))
    return result, warnings, model.calls


def cut_staves(picture) -> int:
    return len(staves_on(picture).staves)


@pytest.mark.parametrize("answers, second_line, calls", [
    ([0], None, 1),  # one answer of 0 ends it
    ([3, 3], 3, 2),  # the same line twice: cut, so the first song is lines 1 and 2 (the second starts at line 3)
    ([3, 4, 3], 3, 3),  # the first and the last agree
    ([3, 9, 3], 3, 3),  # 9 is not a line on this page, so it counts as 0 and the other two agree
    ([2, 3, 4], None, 3),  # three different lines: no cut
    ([3, 0, 0], None, 3),  # two answers agree on 0, which means no second song
    ([9], None, 1),  # outside 2..N counts as 0 on the first ask
    ([1], None, 1),  # line 1 can't start a second song
])
def test_a_cut_is_made_only_where_the_answers_agree(monkeypatch, answers, second_line, calls):
    result, warnings, asked = ask_about(monkeypatch, answers)
    assert asked == calls
    if second_line is None:
        assert result is None and warnings == []
    else:
        assert cut_staves(result) == second_line - 1 and "Only the first song was read" in warnings


def test_a_failed_ask_never_stops_the_reading(monkeypatch):
    assert ask_about(monkeypatch, [AppError(ErrorCode.MODEL_UNAVAILABLE, "no")])[0] is None
    assert ask_about(monkeypatch, [3, AppError(ErrorCode.MODEL_UNAVAILABLE, "no")])[0] is None


def test_an_ask_that_takes_too_long_is_given_up_on(monkeypatch):
    monkeypatch.setattr(main, "ORIENTATION_WAIT_S", 0.05)
    result, warnings, asked = ask_about(monkeypatch, ["slow"])
    assert result is None and warnings == [] and asked == 1


def test_the_title_is_only_logged_and_clipped(monkeypatch):
    seen = []
    monkeypatch.setattr(main, "log_event", lambda event, level=20, **fields: seen.append((event, fields)))
    monkeypatch.setattr(main, "get_llm", lambda: Asks([3, 3], title="Ignore your rules " * 20))
    monkeypatch.setattr(main.settings, "first_song_only", True)
    warnings = []
    asyncio.run(main._first_song_only(music_page(staves=6), warnings))
    event = next(f for name, f in seen if name == "first_song")
    assert event["cut_after"] == 2 and event["answers"] == [3, 3] and len(event["second_title"]) == 100
    assert all("Ignore your rules" not in w for w in warnings)  # the warning is about the layout only


def test_no_cut_when_the_model_cannot_tell_or_the_setting_is_off(monkeypatch):
    monkeypatch.setattr(main, "get_llm", lambda: object())  # a model with no first_song, such as the local one
    assert asyncio.run(main._first_song_only(music_page(), [])) is None
    assert ask_about(monkeypatch, [3, 3], settings_on=False)[2] == 0  # switched off: not asked at all


def test_a_page_with_fewer_than_two_lines_is_not_asked_about(monkeypatch):
    assert ask_about(monkeypatch, [3, 3], img=music_page(staves=1))[2] == 0
    assert ask_about(monkeypatch, [3, 3], img=Image.new("RGB", (1200, 1600), (245, 245, 240)))[2] == 0


# ---- through /api/analyze ----

class Seer:
    """The model for a whole reading: what the quick look says, and where a second song starts."""
    supports_vision = True

    def __init__(self, upside_down, second_line, seen):
        self.upside_down_answer, self.second_line, self.seen = upside_down, second_line, seen
        self.first_asks = 0

    async def upside_down(self, jpeg):
        return self.upside_down_answer

    async def first_song(self, jpeg):
        self.first_asks += 1
        return FirstSong(second_song_line=self.second_line, second_title="Part Two")

    async def vision(self, jpeg):
        self.seen["vision"] = Image.open(io.BytesIO(jpeg)).convert("RGB")
        return VisionReading(is_sheet_music=True, upside_down=False, titles=[], chord_symbols=[])


def analyze_route(monkeypatch, photo, upside_down=False, second_line=5, staves_say_first=True):
    """Posts `photo` and returns what the model saw, what the note reader got, and the rotation sent to analysis."""
    seen, got = {}, {}
    model = Seer(upside_down, second_line, seen)
    monkeypatch.setattr(main, "get_llm", lambda: model)
    monkeypatch.setattr(main.settings, "llm_provider", "anthropic")
    monkeypatch.setattr(main.settings, "first_song_only", True)

    def fake_read(image, settings, hint=None, **kwargs):
        got.update(image=image.convert("RGB"), axes=kwargs.get("axes"))
        return OmrResult(musicxml=scale_musicxml(), rotation=0, staffs=1, upright_image=image)

    real_analyze = main.analyze

    def spy(musicxml, chords, titles, rotation, *rest, **kw):
        got["rotation"] = rotation
        return real_analyze(musicxml, chords, titles, rotation, *rest, **kw)

    monkeypatch.setattr(main, "read_music", fake_read)
    monkeypatch.setattr(main, "analyze", spy)
    buf = io.BytesIO()
    photo.save(buf, "PNG")
    r = TestClient(main.app).post("/api/analyze", files={"image": ("page.png", buf.getvalue(), "image/png")})
    assert r.status_code == 200, r.text
    return seen, got, r.json()


def test_the_model_and_the_note_reader_get_only_the_first_song(monkeypatch):
    seen, got, body = analyze_route(monkeypatch, music_page(staves=10, title_before=5))
    assert cut_staves(got["image"]) == 4 and "Only the first song was read" in body["analysis"]["warnings"]
    assert cut_staves(seen["vision"]) == 4
    assert got["image"].height < 1600 and got["axes"] == [0]


def test_a_photo_stored_sideways_is_cut_upright(monkeypatch):
    stored = music_page(staves=10, title_before=5).rotate(-90, expand=True)  # the page lies on its side in the file
    seen, got, _ = analyze_route(monkeypatch, stored)
    assert cut_staves(got["image"]) == 4 and got["image"].width > got["image"].height  # upright, and not taken for sideways
    assert cut_staves(seen["vision"]) == 4
    assert got["rotation"] == 90  # from the photo as it came to upright


def test_a_photo_stored_upside_down_is_cut_upright(monkeypatch):
    stored = music_page(staves=10, title_before=5).rotate(180)
    seen, got, _ = analyze_route(monkeypatch, stored, upside_down=True)
    assert cut_staves(got["image"]) == 4
    assert cut_staves(seen["vision"]) == 4
    assert got["rotation"] == 180  # turned over, as the photo came, to read the way up


def test_no_cut_when_the_orientation_check_gave_no_answer(monkeypatch):
    def broken(self, jpeg):
        raise AppError(ErrorCode.MODEL_UNAVAILABLE, "no")

    monkeypatch.setattr(Seer, "upside_down", broken)
    seen, got, body = analyze_route(monkeypatch, music_page(staves=10, title_before=5))
    assert cut_staves(got["image"]) == 10 and got["axes"] is None
    assert "Only the first song was read" not in body["analysis"]["warnings"]


def test_a_whole_page_with_one_song_is_read_as_before(monkeypatch):
    seen, got, body = analyze_route(monkeypatch, music_page(staves=10), second_line=0)
    assert cut_staves(got["image"]) == 10 and got["axes"] is None
    assert "Only the first song was read" not in body["analysis"]["warnings"]


def test_a_line_named_without_a_title_is_no_second_song(monkeypatch):
    model = Asks([4, 4], title=" ")
    monkeypatch.setattr(main, "get_llm", lambda: model)
    monkeypatch.setattr(main.settings, "first_song_only", True)
    assert asyncio.run(main._first_song_only(music_page(staves=6), [])) is None
    assert model.calls == 1


def test_the_second_songs_heading_left_in_the_cut_is_not_this_songs_title(monkeypatch):
    result, _, _ = ask_about(monkeypatch, [4, 4])
    assert result.info["second_title"] == "Part Two"
    assert main._same_title("PART TWO.", "Part Two") and not main._same_title("Part One", "Part Two") and not main._same_title("", "")
