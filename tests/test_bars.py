"""Finding the bars a question names, and counting them against the piece."""
import pytest

from meetthemusic.analysis import Analysis, ChordInfo
from meetthemusic.bars import bars_block, cited_bars


@pytest.mark.parametrize("question, bars, rest", [
    ("what chord is in bar 3", [3], "what chord is in"),
    ("bars 5-8 sound off", [5, 6, 7, 8], "sound off"),
    ("bars 8\u20135", [5, 6, 7, 8], ""),
    ("compare measure 2 and 7", [2, 7], "compare"),
    ("mm. 3\u20135?", [3, 4, 5], "?"),
    ("bars 2, 4 & 6", [2, 4, 6], ""),
    ("is the 3rd bar odd", [3], "is the odd"),
    ("the second measure", [2], "the"),
    ("is the last bar a cadence", ["last"], "is the a cadence"),
    ("bar 3 and again bar 3", [3], "and again"),
    ("what is a borrowed chord", [], "what is a borrowed chord"),
    ("I am 4 years into piano", [], "I am 4 years into piano"),
])
def test_cited_bars(question, bars, rest):
    assert cited_bars(question) == (bars, rest)


def test_a_huge_range_is_capped():
    bars, _ = cited_bars("bars 1-500")
    assert len(bars) <= 17 and bars[0] == 1


def piece(first=1, count=4, numbers=None):
    numbers = numbers or list(range(first, first + count))
    return Analysis(
        measures=len(numbers), first_measure=numbers[0], last_measure=numbers[-1],
        measure_text=[f"m{n}: C4 q" for n in numbers],
        chords=[ChordInfo(measure=numbers[1], symbol="G7", roman="V7")],
    )


def test_a_cited_bar_gives_its_notes_and_chords():
    block = bars_block(piece(), [2])
    assert "bar 2: m2: C4 quarter; chords: G7 (V7)" in block and block.startswith("<bars")


def test_no_citation_means_no_block():
    assert bars_block(piece(), []) == ""


def test_a_bar_past_the_end_is_not_invented():
    assert "bar 9: not in this reading. It has 4 bars, numbered 1\u20134." in bars_block(piece(), [9])


def test_the_last_bar_is_the_last_one():
    assert "the last bar: m4:" in bars_block(piece(), ["last"])


def test_bars_are_counted_when_the_numbering_has_gaps():
    odd = piece(numbers=[1, 2, 4, 5])  # no bar numbered 3, so the 3rd bar is numbered 4
    assert "bar 3 (counting from the start, the bar number 3 is numbered 4 in this reading): m4:" in bars_block(odd, [3])


def test_a_pickup_bar_numbered_zero_is_not_bar_one():
    pickup = piece(numbers=[0, 1, 2, 3])
    block = bars_block(pickup, [1])
    assert "bar 1: m1:" in block and "counting" not in block


def test_note_lengths_are_spelled_out_for_the_chat():
    from meetthemusic.bars import _spelled
    assert _spelled("m23: Eb4 q, D4 h., [F4 D3] 8th., rest w") == "m23: Eb4 quarter, D4 dotted half, [F4 D3] dotted 8th, rest whole"
    assert _spelled("m1 left hand: beat 1: G#3 h + B3 q.; beat 3: A3 q (held over)") == "m1 left hand: beat 1: G#3 half + B3 dotted quarter; beat 3: A3 quarter (held over)"
