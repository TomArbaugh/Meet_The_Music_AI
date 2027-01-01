"""Which staves are played together: the line at the far left of the music, before the clef, tells."""
import pytest
from PIL import Image, ImageDraw

from meetthemusic import systems

SPACE, LEFT, RIGHT = 14, 150, 1650


def page(rows, gaps_in, gaps_between, left_line=True, shadow=False):
    """(the picture, its staves as the note reader gives them). rows: how many staves each row has. Only the last two staves of a row, the piano, are
    joined at the right. gaps_in and gaps_between: the white space between staves, used in turn."""
    img = Image.new("RGB", (1800, 3000), (215, 210, 200))
    d, staves, y = ImageDraw.Draw(img), [], 200
    inside, between = iter(gaps_in * 20), iter(gaps_between * 20)
    for r, size in enumerate(rows):
        y += next(between) if r else 0
        tops = []
        for i in range(size):
            y += next(inside) if i else 0
            tops.append(y)
            for line in range(5):
                d.line([(LEFT, y + line * SPACE), (RIGHT, y + line * SPACE)], fill=(25, 25, 25), width=2)
            y += 4 * SPACE
            staves.append({"min_x": LEFT, "max_x": RIGHT, "min_y": tops[-1], "max_y": y, "tl": tops[-1], "tr": tops[-1], "bl": y, "br": y, "unit": SPACE})
        if left_line and size > 1:
            d.line([(LEFT, tops[0]), (LEFT, y)], fill=(25, 25, 25), width=3)
            d.line([(RIGHT, tops[-2]), (RIGHT, y)], fill=(25, 25, 25), width=3)
    if shadow:
        d.line([(LEFT - 6, 0), (LEFT - 6, 3000)], fill=(25, 25, 25), width=6)
    return img, staves


def sizes(made):
    rows, by = systems.page_rows(*made)
    return [len(g) for g in rows], by


def test_uneven_gaps_do_not_split_a_row():
    made = page([2, 2, 2], [97, 166, 156], [230, 251])  # the gaps of a real page whose rows were lost
    assert [len(g) for g in systems.system_groups(made[1])] == [2, 1, 1, 1, 1]  # what the gaps alone say
    assert sizes(made) == ([2, 2, 2], "left line")


def test_rows_of_two_and_of_three_staves_on_one_page():
    assert sizes(page([2, 2, 2, 3, 3], [60, 80, 90], [95, 110, 120])) == ([2, 2, 2, 3, 3], "left line")


def test_a_solo_that_is_joined_to_the_piano_only_at_the_left_stays_in_its_row():
    assert sizes(page([3, 3, 3], [120, 70], [125])) == ([3, 3, 3], "left line")


@pytest.mark.parametrize("more", [{"shadow": True}, {"left_line": False}])
def test_without_a_line_to_go_by_the_gaps_decide(more):
    assert sizes(page([2, 2, 2], [60], [200], **more)) == ([2, 2, 2], "gaps")


def test_a_shadow_beside_the_staves_does_not_join_two_rows():
    img, staves = page([2, 2, 2], [60], [200])
    ImageDraw.Draw(img).line([(LEFT - 17, 0), (LEFT - 17, 3000)], fill=(25, 25, 25), width=6)
    assert sizes((img, staves)) == ([2, 2, 2], "left line")


def test_one_row_is_told_from_a_shadow():
    assert sizes(page([3], [120, 70], [0])) == ([3], "left line")


def test_a_missed_solo_staff_does_not_join_two_rows():
    img, staves = page([3, 3], [120, 70], [125])
    assert sizes((img, [s for i, s in enumerate(staves) if i not in (0, 3)])) == ([2, 2], "left line")


def test_a_staff_whose_beginning_was_missed_is_still_joined():
    img, staves = page([2, 2, 2], [97, 166, 156], [230, 251])
    staves[3]["min_x"] = 900
    assert sizes((img, staves)) == ([2, 2, 2], "left line")


def test_a_staff_found_in_two_pieces_is_one():
    _, staves = page([2, 2], [97], [230])
    half = {**staves[1], "max_x": 800}, {**staves[1], "min_x": 820, "min_y": staves[1]["min_y"] - 10}
    whole = systems.whole_staves([staves[0], half[1], half[0], *staves[2:]])
    assert len(whole) == 4 and (whole[1]["min_x"], whole[1]["max_x"]) == (LEFT, RIGHT)
