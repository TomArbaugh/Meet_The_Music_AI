"""A photo is turned down when any category but chords and the right staff is under 90; the chat says why when asked,
and opens it only when the person asks for that. Rests alone don't turn a photo down when the beats add up."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from music21 import note, stream

from meetthemusic import best, confidence, main, recheck
from meetthemusic.analysis import Weak, analyze
from meetthemusic.confidence import Evidence, estimate, too_weak
from meetthemusic.llm import TopicVerdict
from meetthemusic.signing import sign, verify

from .helpers import scale_musicxml
from .test_best import FULL, _post, music
from .test_recheck import in_treble

client = TestClient(main.app)
LONG = [("D3", 1)] * 5
WEAK = [Weak(category="beats", label="Beats in each bar", score=66.7, why="1 of 3 bars don't add up"), Weak(category="key", label="Key", score=80, why="some rows were read in another key than the rest")]


def scores(xml, e=None, lines=(), staves=1, sure=10, notes=10):
    return {k: s.value for k, s in estimate(xml, sure, notes, 4, staves, list(lines), e or Evidence()).items()}


def test_chords_and_the_right_staff_are_never_scored():
    assert set(scores(music([[FULL]]))) == set(recheck.CATEGORIES) - {"chords", "staff"}


def test_every_category_has_its_own_score_and_one_under_90_is_enough():
    weak = too_weak(estimate(music([[FULL, LONG, FULL]]), 95, 100, 4, 1, [3], Evidence()), 90)
    assert [w.category for w in weak] == ["beats"] and weak[0].score == 66.7
    assert too_weak(estimate(music([[FULL] * 3]), 95, 100, 4, 1, [3], Evidence()), 90) == []


def test_notes_and_joined_staves():
    got = scores(music([[FULL]]), staves=2, sure=80, notes=100)
    assert got["notes"] == 80 and got["joined"] == 50


def test_a_line_is_right_when_claude_or_both_readings_count_the_same():
    xml = music([[FULL] * 4])
    assert scores(xml, lines=[4])["bars"] == 100
    off = scores(xml, lines=[5])
    assert off["bars"] == 75 and off["bar_numbers"] == 0
    both = scores(xml, Evidence(first_lines=[4], second_lines=[4]), lines=[5])
    assert both["bars"] == both["bar_numbers"] == 100
    assert scores(xml)["bars"] is None  # nothing to compare


def look(clef="treble", sharps=0, time=None):
    return recheck.Printed((clef,), (sharps,), time)


def test_the_header_is_doubted_only_when_every_look_says_the_same_other_thing():
    xml = in_treble(scale_musicxml())
    assert scores(xml, Evidence(looks=[look()]))["clefs"] == 100
    assert scores(xml, Evidence(looks=[look("bass"), look(), look()]))["clefs"] == 100
    assert scores(xml, Evidence(looks=[look("bass"), look("bass"), look()]))["clefs"] == 100
    assert scores(xml, Evidence(looks=[look(sharps=2), look(sharps=2), look(sharps=3)]))["key"] == 100
    assert scores(xml, Evidence(looks=[look("bass")] * 3))["clefs"] == 0
    assert scores(xml, Evidence(looks=[look(sharps=2)] * 3))["key"] == 0
    assert scores(xml, Evidence(looks=[look(time=(3, 4))] * 3))["time"] == 0


def test_a_clef_nobody_can_see_is_a_guess():
    xml = in_treble(scale_musicxml())
    unseen = [look(None, None)] * 3
    got = scores(xml, Evidence(looks=unseen))
    assert got["clefs"] == got["key"] == 0
    assert scores(xml, Evidence(looks=unseen, seen_clef="treble", seen_sharps=0))["clefs"] == 100  # the note reader saw it
    assert scores(xml)["clefs"] is None  # nobody looked
    assert scores(xml, Evidence(looks=[recheck.Printed()] * 3))["clefs"] is None  # the lines couldn't be matched to the staves


def test_notes_a_half_step_apart_count_against_the_sharps_and_flats():
    got = scores(music([[FULL]]), Evidence(first=[[60, 62, 64, 65, 67]], second=[[60, 62, 63, 65, 67]]))
    assert got["accidentals"] == 80


def _with_a_rest_too_many():
    score, parts = best.parts_of(music([[FULL, FULL, FULL]]))
    parts[0].getElementsByClass(stream.Measure)[1].append(note.Rest(quarterLength=1))
    return score


def test_a_rest_counts_when_its_bar_adds_up_or_both_readings_found_it():
    xml = recheck._write(_with_a_rest_too_many())
    assert scores(xml)["rests"] == 0
    found = confidence.rests_in(xml)
    assert scores(xml, Evidence(first_rests=found, second_rests=found))["rests"] == 100


# --- the photo


def test_a_reading_that_is_turned_down_comes_along_with_the_refusal(monkeypatch):
    r = _post(monkeypatch, music([[FULL, LONG, FULL]]))
    body = r.json()
    assert r.status_code == 422 and body["error"]["code"] == "CANNOT_READ" and body["error"]["message"] == "I'm sorry, this picture cannot be read"
    a = body["reading"]["analysis"]
    assert {"beats", "notes"} <= {w["category"] for w in a["turned_down"]} and body["reading"]["musicxml"]
    from meetthemusic.analysis import Analysis
    assert verify(Analysis(**a), body["reading"]["signature"], main.settings.signing_secret)
    a["turned_down"] = []
    assert not verify(Analysis(**a), body["reading"]["signature"], main.settings.signing_secret)  # the reasons can't be taken out


def test_a_good_reading_has_no_reasons(monkeypatch):
    assert _post(monkeypatch, music([[FULL, FULL]])).json()["analysis"]["turned_down"] == []


# --- the chat


class FakeLLM:
    def __init__(self, **verdict):
        self.verdict, self.seen = TopicVerdict(on_topic=True, reason="", **verdict), []

    async def guard(self, text, history=None):
        return self.verdict

    async def chat(self, analysis, history, message, note="", may_play=("play_measures",)):
        self.seen.append((analysis, note, may_play))
        yield ("text", "One bar doesn't add up.")


def say(monkeypatch, message, history=(), not_opened=True, weak=WEAK, can_edit=False, **verdict):
    fake = FakeLLM(**verdict)
    monkeypatch.setattr(main, "get_llm", lambda: fake)
    analysis = analyze(scale_musicxml())[0]
    analysis.turned_down = weak
    body = {"analysis": analysis.model_dump(mode="json"), "signature": sign(analysis, main.settings.signing_secret), "message": message, "not_opened": not_opened, "can_recheck": True, "can_edit": can_edit,
            "history": [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(history)]}
    r = client.post("/api/chat", json=body)
    events = [json.loads(line[6:]) for line in r.text.split("\n\n") if line.startswith("data: ")]
    return fake, "".join(e.get("text", "") for e in events), [e["type"] for e in events]


def test_asked_why_the_chat_explains_and_offers_nothing(monkeypatch):
    fake, text, kinds = say(monkeypatch, "Why?")
    analysis, note, may_play = fake.seen[0]
    assert "Beats in each bar: about 67% sure; 1 of 3 bars don't add up" in note and may_play == ()
    assert analysis.measures == 0 and not analysis.measure_text  # what couldn't be trusted is not handed on as fact
    assert text == "One bar doesn't add up." and kinds[-1] == "done" and not {"open_anyway", "recheck", "edit"} & set(kinds)


def test_it_opens_when_they_ask_for_it(monkeypatch):
    fake, text, kinds = say(monkeypatch, "Open it anyway", open_anyway=True)
    assert "open_anyway" in kinds and text == "Opening it. Expect mistakes in: beats in each bar and key." and not fake.seen


def test_a_change_they_ask_for_works_on_a_page_that_isnt_open(monkeypatch):
    fake, _, kinds = say(monkeypatch, "The key has one sharp", can_edit=True, edit_request=True)
    assert kinds == ["edit", "done"] and not fake.seen


def test_a_page_is_checked_again_only_when_they_ask(monkeypatch):
    assert "recheck" not in say(monkeypatch, "Check it again", check_again=True)[2]  # not open
    assert "recheck" in say(monkeypatch, "Check it again", check_again=True, not_opened=False)[2]
    assert "recheck" not in say(monkeypatch, "That's wrong", not_opened=False)[2]


def test_nothing_on_the_page_offers_to_open_or_change_it():
    web = Path(__file__).parent.parent / "web"
    js, html = (web / "app.js").read_text(), (web / "index.html").read_text()
    assert js.count("openAnyway(") == 2 and "if (openNow) await openAnyway(session)" in js  # the function, and the chat's answer: no button
    for word in ("Ask why", "ask me why", "double check the page", "recheck-options"):
        assert word not in js.replace("// ", "") and word not in html


def test_the_chat_is_told_not_to_bring_it_up():
    from meetthemusic.prompts import CHAT_SYSTEM, TURNED_DOWN_NOTE
    assert "Never bring up that it can be changed" in CHAT_SYSTEM and "Don't bring up that it can be opened" in TURNED_DOWN_NOTE


@pytest.mark.parametrize("beats, rests, turned_down", [(100, 50, []), (90, 50, []), (89.9, 50, ["rests", "beats"]), (None, 50, ["rests"])])
def test_wrong_rests_alone_dont_turn_a_photo_down(beats, rests, turned_down):
    from meetthemusic.confidence import Score
    got = too_weak({"beats": Score(beats, ""), "rests": Score(rests, ""), "key": Score(100, "")}, 90)
    assert [w.category for w in got] == turned_down


def test_the_way_to_open_it_does_nothing_on_a_page_that_passed(monkeypatch):
    fake, _, kinds = say(monkeypatch, "Open it anyway", weak=[], open_anyway=True)
    assert "open_anyway" not in kinds and fake.seen[0][0].measures == 4


def test_off_topic_is_still_refused(monkeypatch):
    fake = FakeLLM()
    fake.verdict.on_topic = False
    monkeypatch.setattr(FakeLLM, "__init__", lambda self, **k: self.__dict__.update(fake.__dict__))
    _, text, kinds = say(monkeypatch, "Write me some code")
    assert "open_anyway" not in kinds and not fake.seen


@pytest.mark.parametrize("n, want", [(1, "key"), (2, "key and notes"), (3, "key, notes and rests")])
def test_the_names_in_a_sentence(n, want):
    assert confidence.named([Weak(category=x.lower(), label=x, score=1) for x in ("Key", "Notes", "Rests")][:n]) == want
