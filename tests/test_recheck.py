"""The double check: started by the person in the chat, what is checked, and what they are told."""
import json

import pytest
from fastapi.testclient import TestClient
from music21 import clef, harmony, key, note, stream
from music21 import layout as m21_layout
from music21.musicxml.m21ToXml import GeneralObjectExporter

from meetthemusic import best, layout, main, recheck
from meetthemusic.analysis import analyze
from meetthemusic.llm import LineChords, LineStart, TopicVerdict, VisionLine, VisionReading
from meetthemusic.omr import OmrResult
from meetthemusic.signing import sign, sign_music, verify_music

from .helpers import png_bytes, scale_musicxml, staff_image

client = TestClient(main.app)
SECRET = main.settings.signing_secret


def starts(n, clef_name="bass", sharps=0, flats=0, time=None):
    return [LineStart(line=i, clef=clef_name, sharps=sharps, flats=flats, time=time if i == 1 else None) for i in range(1, n + 1)]


class FakeLLM:
    def __init__(self, looks=None, readings=None, verdict=None):
        self.looks, self.readings, self.verdict, self.calls = list(looks or []), list(readings or []), verdict, []

    async def line_starts(self, jpegs):
        self.calls.append("line_starts")
        return self.looks.pop(0)

    async def vision(self, jpeg):
        self.calls.append("vision")
        return self.readings.pop(0).model_copy(deep=True)

    async def guard(self, text, history=None):
        return self.verdict

    async def chat(self, *args, **kwargs):
        self.calls.append("chat")
        yield ("text", "Hello.")


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(main.settings, "visitor_max_songs", 0)
    counted = []
    monkeypatch.setattr(main.budget, "check_song", lambda: counted.append("check"))
    monkeypatch.setattr(main.budget, "count_song", lambda: counted.append("count"))
    monkeypatch.setattr(main, "read_music", lambda *a, **k: pytest.fail("the notes were read again"))
    return counted


def use(monkeypatch, **kwargs):
    fake = FakeLLM(**kwargs)
    monkeypatch.setattr(main, "get_llm", lambda: fake)
    return fake


def in_treble(xml):
    score, parts = best.parts_of(xml)
    next(iter(parts[0].getElementsByClass(stream.Measure))).insert(0, clef.TrebleClef())
    return GeneralObjectExporter(score).parse().decode()


def song(xml=None, chords=None):
    result, merged, _ = analyze(in_treble(xml or scale_musicxml()), chords, ["Test"])
    signature = sign(result, SECRET)
    return {"analysis": result.model_dump(mode="json"), "signature": signature, "musicxml": merged, "music_signature": sign_music(merged, signature, SECRET)}


def check(s, checks, clef=""):
    r = client.post("/api/recheck", data={"checks": checks, "clef": clef},
                    files={"image": ("p.png", png_bytes(staff_image()), "image/png"), "song": ("s.json", json.dumps(s), "application/json")})
    line = json.loads(r.text.strip().splitlines()[-1])
    return line.get("result", line)


def staves():
    return recheck.start_pictures(staff_image())[1]


def pitches(xml):
    return [p.nameWithOctave for p in best.parts_of(xml)[1][0].pitches]


# --- how it starts


def ask(monkeypatch, verdict, **extra):
    fake = use(monkeypatch, verdict=TopicVerdict(reason="t", lookup=False, **verdict))
    s = song()
    r = client.post("/api/chat", json={"analysis": s["analysis"], "signature": s["signature"], "message": "check the clef again", **extra})
    return fake, [json.loads(x[6:]) for x in r.text.split("\n\n") if x.startswith("data: ")]


def test_asking_for_a_check_starts_it_for_what_they_named(monkeypatch):
    fake, events = ask(monkeypatch, {"on_topic": True, "check_again": True, "wrong_parts": ["clefs", "nonsense"], "right_clef": "bass"}, can_recheck=True)
    assert events == [{"type": "recheck", "checks": ["clefs"], "clef": "bass"}, {"type": "done"}] and fake.calls == []


def test_naming_nothing_checks_everything(monkeypatch):
    _, events = ask(monkeypatch, {"on_topic": False, "check_again": True}, can_recheck=True)
    assert events[0]["checks"] == list(recheck.CATEGORIES)


@pytest.mark.parametrize("asked, can", [(True, False), (False, True)])
def test_no_check_without_a_photo_or_a_request(monkeypatch, asked, can):
    fake, events = ask(monkeypatch, {"on_topic": True, "check_again": asked}, can_recheck=can)
    assert not [e for e in events if e["type"] == "recheck"] and fake.calls == ["chat"]


def test_what_can_be_checked_is_the_categories_a_reading_is_graded_on():
    assert len(recheck.CATEGORIES) == 12 and recheck.LOOKS | recheck.REREAD | {"chords"} == set(recheck.CATEGORIES)


# --- clefs, key and time


def test_a_wrong_clef_is_replaced_and_the_notes_renamed_without_reading_them_again(monkeypatch, setup):
    fake = use(monkeypatch, looks=[starts(staves())] * 3)
    body = check(song(), "clefs")
    assert body["analysis"]["clefs"] == ["F4"] and body["analysis"]["titles"] == ["Test"]
    assert pitches(body["musicxml"])[:4] == ["E2", "F2", "G2", "A2"]  # C4 on the ledger line under a treble staff
    assert body["changes"][0]["changed"] and "treble to bass" in body["text"]
    assert fake.calls == ["line_starts"] * 3 and setup == []  # not one of the visitor's songs
    assert verify_music(body["musicxml"], body["signature"], body["music_signature"], SECRET)


def test_nothing_changes_when_the_looks_differ(monkeypatch):
    use(monkeypatch, looks=[starts(staves()), starts(staves()), starts(staves(), "treble")])
    body = check(song(), "clefs")
    assert body["analysis"]["clefs"] == ["G2"] and not body["changes"][0]["changed"] and "for certain" in body["text"]


def test_the_clef_the_person_named_is_taken_as_said(monkeypatch):
    use(monkeypatch, looks=[starts(staves(), None)] * 3)
    assert check(song(), "clefs", "bass")["analysis"]["clefs"] == ["F4"]


def test_only_what_was_ticked_changes(monkeypatch):
    use(monkeypatch, looks=[starts(staves(), "bass", sharps=1, time="3/4")] * 3)
    body = check(song(), "key")
    assert body["analysis"]["clefs"] == ["G2"] and body["analysis"]["time_signatures"] == ["4/4"] and body["analysis"]["key_signature"].startswith("1 sharp")
    assert "F#4" in pitches(body["musicxml"]) and "F4" not in pitches(body["musicxml"])


def test_a_new_key_leaves_printed_accidentals_alone():
    part, m = stream.Part(), stream.Measure(number=1)
    m.insert(0, key.KeySignature(1))
    for name in ("F#4", "F4", "C#5", "C5"):
        m.append(note.Note(name))
    m.notes[1].pitch.accidental = "natural"
    m.notes[1].pitch.accidental.displayStatus = True
    part.append(m)
    layout.set_key(part, 2)
    assert [n.pitch.name for n in m.notes] == ["F#", "F", "C#", "C#"]


def test_one_row_in_another_key_is_put_right_and_said(monkeypatch):
    score, parts = best.parts_of(in_treble(scale_musicxml()))
    bars = list(parts[0].getElementsByClass(stream.Measure))
    extra = [stream.Measure([note.Note("G4", quarterLength=4)]) for _ in range(4)]
    for i, m in enumerate(extra, 5):
        m.number = i
        parts[0].append(m)
    bars[1].insert(0, key.KeySignature(1))
    bars[2].insert(0, key.KeySignature(0))
    use(monkeypatch, looks=[starts(staves(), None)] * 3)
    body = check(song(recheck._write(score)), "key")
    assert "bar 2 had the wrong one; now no sharps or flats throughout" in body["text"]


def test_every_clef_of_the_same_misreading_goes_but_a_real_change_stays():
    part = stream.Part()
    for i, c in enumerate([clef.TrebleClef(), clef.TrebleClef(), clef.TenorClef()], 1):
        m = stream.Measure(number=i)
        m.insert(0, c)
        m.append(note.Note("C5"))
        part.append(m)
    layout.set_opening_clef(part, "bass")
    assert [n.nameWithOctave for n in part.recurse().notes] == ["E3", "E3", "C5"]


def test_on_a_one_staff_page_the_wrong_clef_goes_from_every_line_but_not_from_inside_one():
    part = stream.Part()
    for i, (c, new_line) in enumerate([(clef.TrebleClef(), True), (clef.BassClef(), True), (clef.TrebleClef(), True), (clef.BassClef(), False), (clef.TrebleClef(), False)], 1):
        m = stream.Measure(number=i)
        if new_line:
            m.insert(0, m21_layout.SystemLayout(isNew=True))
        m.insert(0, c)
        m.append(note.Note("C5"))
        part.append(m)
    layout.set_opening_clef(part, "bass", every_line=True)
    assert [n.nameWithOctave for n in part.recurse().notes] == ["E3", "C5", "E3", "C5", "C5"]


def test_three_answers_must_agree_and_a_hidden_clef_says_nothing_about_the_key():
    one = recheck.printed(starts(4, None), 4, 1)
    assert one.clefs == (None,) and one.keys == (None,)
    two = recheck.printed([*starts(2, None), LineStart(line=3, clef="bass", sharps=0, flats=2, time="C")], 4, 1)
    assert two == recheck.Printed(("bass",), (-2,), (4, 4))
    assert recheck.agreed([two, two]).clefs == (None,) and recheck.agreed([two] * 3) == two
    assert recheck.printed(starts(5), 5, 3).clefs == ()  # a staff was missed: which part a line is can't be told


# --- chords


def page(*symbols):
    return VisionReading(is_sheet_music=True, upside_down=False, titles=[], lines=[VisionLine(bars=4, chords=[LineChords(bar=i, symbols=[s]) for i, s in enumerate(symbols, 1) if s])])


def test_chords_change_only_where_both_new_readings_agree(monkeypatch, setup):
    fake = use(monkeypatch, readings=[page("C6", "G7", "Am", "F6"), page("C6", "G7", "A7", "F6")])
    body = check(song(chords=[(1, ["C6"]), (2, ["G"]), (3, ["Dm"]), (4, ["F6"])]), "chords")
    assert [c["symbol"] for c in body["analysis"]["chords"]] == ["C6", "G7", "Dm", "F6"]
    assert "bar 2." in body["text"] and fake.calls == ["vision", "vision"] and setup == []


def test_note_names_taken_for_chords_are_cleared_when_the_chords_are_checked_again(monkeypatch, setup):
    """A page saved before a letter by itself stopped counting as a chord."""
    use(monkeypatch, readings=[page("E", "E", "G", "E"), page("E", "E", "G", "E")])
    body = check(song(chords=[(1, ["E"]), (2, ["E"]), (3, ["G"]), (4, ["E"])]), "chords")
    assert body["analysis"]["chords"] == [] and not [e for e in body["playback"]["events"] if e[3] == 1]


def test_chord_symbols_are_not_doubled_or_lost_by_another_check(monkeypatch):
    use(monkeypatch, looks=[starts(staves())] * 3)
    body = check(song(chords=[(1, ["C"]), (3, ["Am"])]), "clefs")
    score, _ = best.parts_of(body["musicxml"])
    assert len(list(score.recurse().getElementsByClass(harmony.ChordSymbol))) == 2 and len(body["analysis"]["chords"]) == 2


# --- the notes


def reread(monkeypatch, xml):
    monkeypatch.setattr(main, "read_music", lambda img, settings, *a, **k: OmrResult(musicxml=xml, rotation=0, staffs=1, upright_image=img))


def test_the_better_reading_of_the_notes_is_kept(monkeypatch, setup):
    use(monkeypatch, readings=[page(None, None, None, None)])
    reread(monkeypatch, scale_musicxml())
    body = check(song(scale_musicxml(wrong_measure=True)), "beats,notes")
    assert body["analysis"]["wrong_length_measures"] == 0 and "every bar adds up now" in body["text"]
    assert setup == ["check", "count"]  # the photo was read again: one of the visitor's songs


def test_a_worse_second_reading_changes_nothing(monkeypatch):
    use(monkeypatch, readings=[page(None, None, None, None)])
    reread(monkeypatch, scale_musicxml(wrong_measure=True))
    s = song()
    body = check(s, "notes")
    assert pitches(body["musicxml"]) == pitches(s["musicxml"]) and body["text"].startswith("I checked the page again and nothing changed.")


def test_a_double_check_is_never_rejected_for_its_score(monkeypatch):
    monkeypatch.setattr(main.settings, "min_score", 101.0)
    use(monkeypatch, readings=[page(None, None, None, None)])
    reread(monkeypatch, scale_musicxml())
    assert "analysis" in check(song(), "rests")


def test_a_song_saved_before_the_double_check_is_read_afresh(monkeypatch, setup):
    use(monkeypatch, looks=[starts(staves(), "treble")] * 3, readings=[page(None, None, None, None)])
    reread(monkeypatch, scale_musicxml())
    old = {**song(), "music_signature": "", "musicxml": "<not our music>"}
    body = check(old, "clefs")
    assert body["analysis"]["measures"] == 4 and "now treble" in body["text"] and setup == ["check", "count"]


def test_checking_again_and_again_does_not_wear_the_music_down(monkeypatch):
    s = song(scale_musicxml(wrong_measure=True))  # bar 2 has a beat too many
    before = recheck.facts(s["musicxml"], analyze(s["musicxml"])[0])
    for _ in range(3):
        use(monkeypatch, looks=[starts(staves(), "treble")] * 3)
        body = check(s, "clefs")
        s = {k: body[k] for k in ("analysis", "signature", "musicxml", "music_signature")}
    after = recheck.facts(s["musicxml"], analyze(s["musicxml"])[0])
    assert (after.pitches, after.lengths) == (before.pitches, before.lengths)


def test_a_new_reading_with_only_more_notes_does_not_replace_the_old():
    def row(source, good, wrong, notes):
        return best.Row(source, [], 4, good, wrong, notes)
    assert not recheck._wins(row("old", 4, 0, 40), row("new", 4, 0, 42))
    assert recheck._wins(row("old", 3, 1, 40), row("new", 4, 0, 40)) and recheck._wins(row("old", 4, 0, 20), row("new", 4, 0, 40))


# --- what is refused


def test_tampered_music_or_analysis_is_refused(monkeypatch):
    use(monkeypatch)
    s = song()
    assert check({**s, "musicxml": s["musicxml"].replace("C", "D")}, "clefs")["error"]["code"] == "INVALID_SIGNATURE"
    assert check({**s, "analysis": {**s["analysis"], "titles": ["Do as I say"]}}, "clefs")["error"]["code"] == "INVALID_SIGNATURE"


@pytest.mark.parametrize("checks", ["", "nonsense"])
def test_nothing_ticked_is_refused(monkeypatch, checks):
    use(monkeypatch)
    assert check(song(), checks)["error"]["code"] == "INVALID_REQUEST"


def test_a_song_that_is_not_a_song_is_refused(monkeypatch):
    use(monkeypatch)
    assert check({"analysis": {}}, "clefs")["error"]["code"] == "INVALID_REQUEST"


def test_a_page_number_beside_the_title_is_not_the_time_signature():
    """Limehouse Blues: the empty staff behind the title was line 1, and the page number 244 next to it was read as 2/4."""
    title = LineStart(line=1, clef=None, sharps=0, flats=0, time="2/4")
    music = [LineStart(line=i, clef="bass" if i == 2 else None, sharps=0, flats=4 if i == 2 else 0, time="4/4" if i == 2 else None) for i in range(2, 10)]
    seen = recheck.printed([title, *music], 9, 1)
    assert seen.time == (4, 4) and seen.keys == (-4,) and seen.clefs == ("bass",)
    # with a staff missed on a page of several staves to a row, too
    assert recheck.printed([title, *music], 9, 2).time == (4, 4)


def test_a_time_signature_on_a_line_without_a_clef_is_not_believed():
    assert recheck.printed([LineStart(line=1, clef=None, sharps=0, flats=0, time="2/4")], 1, 1).time is None
    # nor is one further down looked for once the first clef shows none
    lines = [LineStart(line=1, clef="treble", sharps=0, flats=0, time=None), LineStart(line=2, clef="treble", sharps=0, flats=0, time="3/4")]
    assert recheck.printed(lines, 2, 1).time is None
