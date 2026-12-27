"""The page line by line: bars that aren't on the page, the better of two readings, chords over the right bar; and the page reading being cut off."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from meetthemusic import lines
from meetthemusic.llm import LLM, VisionReading, answered, complete_lines
from meetthemusic.trace import outline


def page(*rows: list[str], clefs: dict[int, str] | None = None) -> str:
    """One staff in 4/4. Each row is a printed line; each bar is "C4:4", "C4:1 D4:1" or "r:4". `clefs`: {bar: "G" or "F"}, bar 1 opens in F."""
    clefs = {1: "F", **(clefs or {})}
    out, number = [], 0
    for row in rows:
        for i, bar in enumerate(row):
            number += 1
            attributes = "<divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>" if number == 1 else ""
            if number in clefs:
                attributes += f"<clef><sign>{clefs[number]}</sign><line>{4 if clefs[number] == 'F' else 2}</line></clef>"
            notes = ""
            for token in bar.split():
                name, length = token.split(":")
                sound = "<rest/>" if name == "r" else f"<pitch><step>{name[0]}</step><octave>{name[1]}</octave></pitch>"
                notes += f"<note>{sound}<duration>{int(float(length) * 4)}</duration></note>"
            out.append(f'<measure number="{number}">' + ('<print new-system="yes"/>' if i == 0 and number > 1 else "")
                       + (f"<attributes>{attributes}</attributes>" if attributes else "") + notes + "</measure>")
    return ('<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>x</part-name></score-part></part-list><part id="P1">'
            + "".join(out) + "</part></score-partwise>")


FULL = ["C4:4"]


def sizes(xml: str) -> list[int]:
    return [len(line) for line in lines.line_bars(xml)]


@pytest.mark.parametrize("rows, printed, gone", [
    ([FULL * 4, FULL * 4 + ["r:4"], FULL * 4], [4, 4, 4], [9]),  # an empty bar where a line ends
    ([FULL * 4, FULL * 4 + ["C4:1"], FULL * 4], [4, 4, 4], [9]),  # a one-beat bar there
    ([FULL * 4, FULL * 4, FULL * 2, ["r:4"]], [4, 4, 2], [11]),  # the edge of the photo read as a line
    ([FULL * 3, FULL * 3, ["C4:3.5"], FULL * 3, FULL], [3, 3, 3, 1], [7]),  # something between two lines read as a line
    ([FULL * 7, ["r:4"], FULL * 12], [7, 9, 3], [8]),  # an empty line of one bar, even where Claude's counts are no help
    ([FULL * 4, FULL * 5, FULL * 4], [4, 4, 4], []),  # nothing is wrong with any of the five bars, so none is dropped
    ([["C4:1"] + FULL * 4, FULL * 4], [4, 4], []),  # a pickup bar
    ([FULL * 4, FULL * 4 + ["C4:1"]], [4, 4], []),  # the last bar of a page with a pickup is short
    ([FULL * 4, FULL * 4 + ["r:4"]], [4, 7], []),  # Claude's count can't be trusted here
    ([FULL * 4, FULL * 4 + ["r:4"]], [], []),  # Claude gave no count
])
def test_only_bars_that_are_not_on_the_page_are_dropped(rows, printed, gone):
    xml, dropped = lines.drop_extra_bars(page(*rows), printed)
    assert dropped == gone
    assert sum(sizes(xml)) == sum(map(len, rows)) - len(gone)


def test_a_dropped_bar_leaves_its_clef_time_and_line_break_to_the_next():
    xml = lines.drop_bars(page(FULL * 2, ["r:4"] + FULL * 2, clefs={3: "G"}), [0, 2])
    staff = outline(xml)[0]
    assert [b["n"] for b in staff["bars"]] == [1, 2, 3] and sizes(xml) == [1, 2]
    assert staff["times"] == [[1, "4/4"]] and [[n, c] for n, _, c in staff["clefs"]] == [[1, "bass"], [2, "treble"]]
    assert all(b["have"] == 4 for b in staff["bars"])


def test_the_music_can_still_be_read_after_a_bar_was_dropped():
    from meetthemusic.analysis import analyze
    from meetthemusic.systems import count_bars
    xml, dropped = lines.drop_extra_bars(page(FULL * 4, FULL * 4 + ["r:4"], FULL * 4), [4, 4, 4])
    assert dropped == [9] and count_bars(xml) == 12  # music21 reads it, as every later step does
    result, _, _ = analyze(xml, chord_symbols=[(9, ["G7"])], chords_sure=True)
    assert result.measures == 12 and result.last_measure == 12 and result.chords_aligned


def test_bars_are_not_dropped_from_joined_staves():
    one = page(FULL * 4, FULL * 4 + ["r:4"], FULL * 4)
    two = one.replace("</score-partwise>", one[one.index('<part id="P1">'):].replace("P1", "P2"))
    assert lines.drop_extra_bars(two, [4, 4, 4]) == (two, [])


def test_the_lines_left_after_a_drop_can_still_be_matched_to_the_page():
    rows = page(["C4:1"], FULL * 4, FULL * 4 + ["r:4"], ["r:4"])
    assert lines.dropped_lines(rows, [1, 10, 11]) == [0, 3] and lines.dropped_lines(rows, [10]) == []


def test_when_the_page_is_read_again():
    good = lines.fit(page(*[FULL * 4] * 8), "bass")
    assert not lines.needs_second_look(good, [4] * 8, 32)
    assert lines.needs_second_look(good, [3] * 6, 18)  # Claude's count may be the wrong one, but the lines are read too and the best of each is taken
    assert lines.needs_second_look(good, [4] * 7 + [5], 33)  # line for line they agree but for one bar
    assert lines.needs_second_look(good, [4] * 10, 40)  # two lines are missing
    assert "clef" in lines.needs_second_look(lines.fit(page(*[FULL * 4] * 8, clefs={25: "G"}), "bass"), [4] * 8, 32)
    poor = lines.fit(page(*[FULL * 3 + ["C4:3"]] * 8), "bass")
    assert lines.needs_second_look(poor, [3] * 8, 24)


def test_the_reading_with_more_bars_that_add_up_is_kept():
    first = lines.fit(page(*[FULL * 4] * 3), "bass")
    lost = lines.fit(page(FULL * 4, ["C4:3"] * 4, FULL * 4), "bass")
    assert not lines.better(first, lost, 12) and lines.better(lost, first, 12)
    assert not lines.better(first, lost, lost.bars)  # Claude's count does not outvote the bars
    near = lines.fit(page(FULL * 4, FULL * 4, FULL * 3), "bass")
    assert lines.better(first, near, 11) and not lines.better(first, near, 12)  # it settles a near tie
    busy = lines.fit(page(["C4:2 D4:2"] * 4, FULL * 4, FULL * 4), "bass")
    assert lines.better(first, busy, 12) and not lines.better(busy, first, 12)  # then the notes found do


def test_a_reading_that_lost_many_notes_is_never_better():
    # Claude took the clef for treble, which says nothing about the bars of either reading.
    whole = lines.fit(page(*[["C4:2 D4:2"] * 4] * 3), "treble")
    lost = lines.fit(page(*[FULL * 4] * 2), "treble")
    assert whole.good == 12 and lost.good == 8 and not whole.clef_changes
    assert not lines.better(whole, lost, 8) and lines.better(lost, whole, 12)
    messy = lines.fit(page(*[["C4:2 D4:1"] * 4] * 3), "bass")  # more notes, though no bar adds up
    assert not lines.better(messy, lost, 8)


def test_chords_stay_over_their_bar_when_another_line_lost_one():
    chords = [(1, ["C"]), (5, ["F"]), (8, ["G7"]), (9, ["C", "A7"]), (12, ["Dm7"])]
    assert lines.place_chords(chords, [4, 4, 4], [4, 4, 4]) == (chords, True, [])
    placed, sure, unsure = lines.place_chords(chords, [4, 4, 4], [4, 3, 4])
    assert placed == [(1, ["C"]), (5, ["F"]), (7, ["G7"]), (8, ["C", "A7"]), (11, ["Dm7"])]
    assert not sure and unsure == [2]
    placed, sure, unsure = lines.place_chords(chords, [4, 4, 4], [4, 4])  # a line that was not read has nowhere to put its chords
    assert not sure and len(unsure) == 1 and max(n for n, _ in placed) <= 8
    assert lines.place_chords([(1, ["C"]), (9, ["G"])], [4, 5], [9]) == ([(1, ["C"]), (9, ["G"])], True, [])  # no line breaks in the music
    assert lines.place_chords([(1, ["C"]), (9, ["G"])], [4, 5], [8])[1] is False


# ---- the page as Claude gives it ----

READING = {"is_sheet_music": True, "upside_down": False, "titles": [],
           "lines": [{"bars": 4, "chords": [{"bar": 1, "symbols": ["C"]}, {"bar": 9, "symbols": ["F"]}]}, {"bars": 3, "chords": [{"bar": 2, "symbols": ["G7"]}]}]}


def test_bars_and_chords_are_numbered_across_the_page_from_the_lines():
    r = VisionReading.model_validate(READING)
    assert r.measures == 7 and r.bars_per_line == [4, 3]
    assert [(c.measure, c.symbols) for c in r.chord_symbols] == [(1, ["C"]), (4, ["F"]), (6, ["G7"])]  # a bar past the end of its line stays on it
    asked = VisionReading.model_json_schema()["properties"]
    assert "lines" in asked and not {"measures", "chord_symbols", "photo_issues"} & set(asked)


def test_a_reading_cut_off_part_way_gives_its_whole_lines():
    text = json.dumps(READING)
    assert complete_lines(text[:text.index('"G7"')]).bars_per_line == [4]
    assert complete_lines(text[:60]) is None and complete_lines("") is None


class _Stream:
    def __init__(self, message):
        self.message = message

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def get_final_message(self):
        return self.message


def _llm(replies: list[tuple[str, str]]):
    """An LLM whose page readings are these (stop reason, text) replies, and the requests it made."""
    asked = []

    def stream(**kwargs):
        asked.append((kwargs["output_config"]["effort"], kwargs["max_tokens"]))
        stop, text = replies[len(asked) - 1]
        return _Stream(SimpleNamespace(stop_reason=stop, usage=None, content=[SimpleNamespace(type="text", text=text)]))

    llm = LLM.__new__(LLM)
    llm.s = SimpleNamespace(vision_model="m", vision_effort="high", llm_provider="anthropic")
    llm.budget = SimpleNamespace(check=lambda: None, record=lambda usage: None)
    llm.client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    return llm, asked


def test_a_page_reading_that_hits_the_limit_is_asked_for_again_with_less_thinking():
    whole = json.dumps(READING)
    llm, asked = _llm([("end_turn", whole)])
    assert asyncio.run(llm.vision(b"")).measures == 7 and len(asked) == 1
    llm, asked = _llm([("max_tokens", ""), ("end_turn", whole)])
    assert asyncio.run(llm.vision(b"")).measures == 7
    assert [effort for effort, _ in asked] == ["high", "medium"] and asked[1][1] > asked[0][1]
    llm, asked = _llm([("max_tokens", whole[:-20]), ("max_tokens", "")])  # cut off twice: what arrived is kept
    assert asyncio.run(llm.vision(b"")).bars_per_line == [4]
    from meetthemusic.errors import AppError
    llm, _ = _llm([("max_tokens", ""), ("max_tokens", "")])
    with pytest.raises(AppError):
        asyncio.run(llm.vision(b""))


def test_the_quick_upside_down_look_is_given_up_on(monkeypatch):
    from PIL import Image
    from meetthemusic import main

    class Slow:
        async def upside_down(self, jpeg):
            await asyncio.sleep(30)

    monkeypatch.setattr(main, "get_llm", lambda: Slow())
    monkeypatch.setattr(main, "ORIENTATION_WAIT_S", 0.05)
    assert asyncio.run(main._is_upside_down(Image.new("RGB", (40, 40)))) is None


# ---- the chat ----

def test_a_round_that_already_answered_is_not_followed_by_a_second_draft():
    both = ("play_measures", "open_soggy_notes")
    assert answered("x" * 400, True, both)
    assert not answered("Here are bars 1 to 3.", True, both)  # a lead-in
    assert not answered("x" * 400, False, both)  # the tool call was refused, so it has to put that right
    assert not answered("x" * 400, True, ("open_soggy_notes",))  # this text was held back
    assert answered("x" * 400, False, ())  # refused on purpose, because the app makes the offer itself
    assert not answered("Here they are.", False, ())


def test_two_rounds_never_run_together():
    from meetthemusic.llm import between_rounds
    assert between_rounds("Here are bars 1 to 3.") == "\n\n" and between_rounds("") == "" and between_rounds("Done.\n\n") == ""


def test_the_chord_symbol_over_a_bar_is_not_one_of_its_notes():
    from meetthemusic.analysis import analyze
    from .helpers import scale_musicxml
    plain, _, _ = analyze(scale_musicxml())
    chords, _, _ = analyze(scale_musicxml(), chord_symbols=[(1, ["Cmaj7"]), (2, ["Dm7", "G7"])])
    assert chords.measure_text == plain.measure_text and chords.chords_aligned


def test_chords_that_are_not_certain_are_placed_but_not_called_lined_up():
    from meetthemusic.analysis import analyze
    from .helpers import scale_musicxml
    result, xml, _ = analyze(scale_musicxml(), chord_symbols=[(1, ["C"]), (3, ["G7"])], chords_sure=False)
    assert xml.count("<harmony") == 2 and not result.chords_aligned


@pytest.mark.parametrize("message, key, interval", [
    ("play the interval from B to Bb", "Bb", "minor-2"), ("B and B♭", "Bb", "minor-2"), ("play B3 to Bb3", "Bb", "minor-2"),
    ("from C to A", "C", "major-6"), ("from C down to A", "A", "minor-3"), ("E flat to G please", "Eb", "major-3"),
    ("from A to C# together", "A", "major-3"), ("Bb up to B", "Bb", "minor-2"),
])
def test_an_interval_is_worked_out_from_the_notes_named(message, key, interval):
    from meetthemusic.soggynotes import named_interval
    found = named_interval(message)
    assert (found["key"], found["intervals"]) == (key, [interval])


def test_messages_that_name_no_pair_of_notes():
    from meetthemusic.soggynotes import named_interval
    assert all(named_interval(m) is None for m in ("play a major third", "a minor 2nd on B", "Compare the A section to Bach", "Can I hear a fifth and a third?"))
    assert named_interval("from F to B")["pattern"] == ""  # Soggy Notes has no tritone


def test_the_notes_named_win_over_the_classifiers_guess(monkeypatch):
    from meetthemusic import main
    from meetthemusic.llm import TopicVerdict
    from .test_api import FakeLLM, client, signed_analysis, sse_events

    class Guesses(FakeLLM):
        async def guard(self, text, history=None):
            return TopicVerdict(on_topic=True, reason="x", lookup=False, soggy_pattern="interval", soggy_key="B", soggy_intervals=["minor 2"])

    monkeypatch.setattr(main, "get_llm", lambda: Guesses())
    events = sse_events(client.post("/api/chat", json={**signed_analysis(), "message": "Let me hear the interval from B to Bb"}))
    config = next(e["config"] for e in events if e["type"] == "soggy")
    assert config["key"] == "A#" and config["intervals"] == ["minor-2"]


def test_altered_flat_fifth_and_diminished_major_chords():
    from music21 import key
    from meetthemusic.analysis import chord_info

    def notes(symbol):
        info, _ = chord_info(symbol, 1, key.Key("C"))
        return info.pitches

    assert notes("C7alt") == notes("C7(alt)") == ["C", "E", "G#", "Bb", "Db", "D#"]
    assert notes("C(♭5)") == notes("C(b5)") == ["C", "E", "Gb"] and notes("Bb(b5)") == ["Bb", "D", "Fb"]
    assert notes("G°maj7") == notes("Gdim(maj7)") == ["G", "Bb", "Db", "F#"]
    assert notes("Cb7")[0] == "Cb" and notes("G°7") == ["G", "Bb", "Db", "Fb"] and notes("Cmaj7") == ["C", "E", "G", "B"]
    assert chord_info("C7alt", 1, key.Key("F"))[0].roman == "V7alt"


def _keys_after(changes: dict[int, int], printed: int, rows: int = 5) -> list[int]:
    """The key signatures left after the page's own (`printed`) is applied to `rows` lines of two bars; `changes`: {bar: sharps}, as homr read them."""
    from music21 import converter, key
    from meetthemusic.layout import Layout, apply_layout
    xml = page(*[FULL * 2] * rows)
    for bar, sharps in changes.items():
        head = f'<measure number="{bar}">' + ('<print new-system="yes"/>' if bar % 2 and bar > 1 else "")
        assert head in xml
        xml = xml.replace(head, head + f"<attributes><key><fifths>{sharps}</fifths></key></attributes>")
    out, _ = apply_layout('<?xml version="1.0" encoding="utf-8"?>' + xml, Layout(sharps=printed))
    return [k.sharps for k in converter.parse(out).recurse().getElementsByClass(key.KeySignature)]


def test_a_second_song_on_the_page_keeps_its_own_key():
    assert _keys_after({1: 1, 5: 0}, printed=1) == [1, 0]
    assert _keys_after({1: 0, 7: -4}, printed=-4) == [0, -4]  # Claude can name the second one's
    assert _keys_after({1: 0, 5: 1, 7: 0, 9: -4}, printed=-5, rows=8) == [0, -4]  # one line misread, and Claude off by a flat


def test_a_misread_key_still_gives_way_to_the_page():
    assert _keys_after({1: 0, 3: 1}, printed=1) == [1]  # one line only
    assert _keys_after({1: 1, 9: 0}, printed=1) == [1]  # the last line only
    assert _keys_after({1: 1, 6: 0}, printed=1) == [1]  # not at the start of a line
    assert _keys_after({1: 2, 5: 0}, printed=1) == [1]  # neither is what the page shows
    assert _keys_after({1: 1, 3: 0, 5: 1}, printed=1) == [1]  # there and back


def test_the_headline_key_is_that_of_the_piece_claude_read():
    from meetthemusic.analysis import analyze
    xml = '<?xml version="1.0" encoding="utf-8"?>' + page(*[FULL * 2] * 8)
    for bar, sharps in ((1, 0), (9, -4)):
        head = f'<measure number="{bar}">' + ('<print new-system="yes"/>' if bar > 1 else "")
        xml = xml.replace(head, head + f"<attributes><key><fifths>{sharps}</fifths></key></attributes>")
    said = {sharps: analyze(xml, page_sharps=sharps)[0].key_signature for sharps in (0, -4, -5, None)}
    assert said[-4].startswith("4 flats") and said[-5].startswith("4 flats") and said[0] == said[None] and said[0].startswith("no sharps")


def test_the_time_signature_is_the_same_every_time_it_is_worked_out(monkeypatch):
    """The bars used to lose their score to Python's memory clean-up part-way through, and 3/4 was put on a page in 4/4 and 3/4."""
    import gc
    from meetthemusic import layout

    class CleansUp(dict):
        def items(self):  # looked at half-way through the function
            gc.collect()
            return super().items()

    monkeypatch.setattr(layout, "_USUAL_TIME", CleansUp(layout._USUAL_TIME))
    xml = page(*([FULL * 2] * 4 + [["C4:3"] * 2] * 5)).replace('<measure number="9">', '<measure number="9"><attributes><time><beats>3</beats><beat-type>4</beat-type></time></attributes>', 1)
    assert layout.fitting_time('<?xml version="1.0" encoding="utf-8"?>' + xml, None) is None
