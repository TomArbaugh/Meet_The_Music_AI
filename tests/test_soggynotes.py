"""Soggy Notes pop-up: the server turns what was asked into an address, and checks every value."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from meetthemusic import main
from meetthemusic.analysis import analyze
from meetthemusic.signing import sign
from meetthemusic.config import Settings
from meetthemusic.soggynotes import asks_about_modes, asked_together, build_request, key_in_message, bar_modes, describe_bar_modes, mode_names_in, modes_in_bars, modes_named, tonic_modes, tonic_of, home_major_of, summarize_bar_modes, clean_interval, clean_key, clean_mode
from meetthemusic.llm import TopicVerdict

from .helpers import scale_musicxml
from .test_api import FakeLLM, signed_analysis, sse_events

BASE = "https://www.soggynotes.com"


def test_intervals_become_the_trainers_own_ids():
    assert clean_interval("Major 3rd") == "major-3"
    assert clean_interval("perfect-5") == "perfect-5"
    assert clean_interval("minor 7") == "minor-7"
    assert clean_interval("perfect 3") is None  # no such interval
    assert clean_interval("tritone") is None and clean_interval("octave") is None


def test_keys_and_modes():
    assert [clean_key(k) for k in ("c", "F#", "Bb", "e♭", "H", "")] == ["C", "F#", "A#", "D#", None, None]
    assert clean_mode("Dorian") == 2 and clean_mode("5") == 5 and clean_mode("8") is None and clean_mode("blues") is None


def test_interval_request():
    r = build_request("interval", "C", ["major 3", "perfect 5"], [], True, BASE)
    assert r["url"] == "https://www.soggynotes.com/?key=C&pattern=interval&intervals=major-3,perfect-5&playback=all-together"
    assert r["origin"] == BASE and r["config"]["intervals"] == ["major-3", "perfect-5"] and r["config"]["play"] is True


def test_mode_request():
    r = build_request("scale", "d", [], ["Dorian"], False, BASE)
    assert "pattern=arpeggio" in r["url"] and "key=D" in r["url"] and "modes=2" in r["url"] and "playback=sequence" in r["url"]  # modes are always arpeggios
    arp = build_request("arpeggio", "G", [], ["1", "4", "5"], False, BASE)
    assert "modes=1,4,5" in arp["url"]


def test_only_the_modes_the_person_named_are_played():
    assert modes_named("what does D dorian sound like") == [2]
    assert modes_named("play lydian then Mixolydian") == [4, 5]
    assert modes_named("play modes 1, 4 and 5 in G") == [1, 4, 5]
    assert modes_named("how do modes work") == []
    r = build_request("arpeggio", "D", [], ["Ionian", "Dorian", "Phrygian", "Lydian"], False, BASE, "what does D dorian sound like")
    assert r["config"]["modes"] == [2] and "modes=2" in r["url"]
    # nothing named: the model's own list stands
    assert build_request("arpeggio", "D", [], ["Lydian"], False, BASE, "play me one")["config"]["modes"] == [4]


def test_nothing_playable_means_no_pop_up():
    assert build_request("", "C", ["major 3"], [], False, BASE) is None
    assert build_request("interval", "C", ["tritone"], [], False, BASE) is None
    assert build_request("scale", "C", [], ["blues"], False, BASE) is None
    assert build_request("polka", "C", [], [], False, BASE) is None


def test_the_model_cannot_put_anything_else_in_the_address():
    r = build_request("interval", 'C&evil=1"><script>', ["major 3&x=y"], [], False, BASE)
    assert r["url"].startswith(BASE + "/?key=C&pattern=interval") and "evil" not in r["url"] and "script" not in r["url"]
    assert build_request("interval", "C", ["major 3"], [], False, "javascript:alert(1)") is None


def test_chat_offers_soggy_notes_after_the_reply(monkeypatch):
    fake = FakeLLM()
    verdict = TopicVerdict(on_topic=True, reason="t", lookup=False, soggy_pattern="interval", soggy_key="C",
                           soggy_intervals=["major 3", "perfect 5"], soggy_together=True)

    async def guard(text, history=None):
        return verdict

    fake.guard = guard
    monkeypatch.setattr(main, "_llm", fake)
    r = TestClient(main.app).post("/api/chat", json={**signed_analysis(), "message": "play a major third and a fifth"})
    events = sse_events(r)
    ev = _pop_up(events)
    assert ev["origin"] == main.settings.soggy_notes_url.rstrip("/")
    assert "intervals=major-3,perfect-5" in ev["url"]
    assert "Nothing is playing yet" in fake.last_library  # the tutor is told, so it neither claims to play it nor says it can't


def test_no_soggy_event_for_ordinary_questions(monkeypatch):
    monkeypatch.setattr(main, "_llm", FakeLLM(lookup=False))
    r = TestClient(main.app).post("/api/chat", json={**signed_analysis(), "message": "What key is this?"})
    assert all(e["type"] != "soggy" for e in sse_events(r))


# ---- production switch ----

GOOD = dict(_env_file=None, env="production", signing_secret="s" * 40, visitor_max_songs=30, visitor_max_usd=0.5, budget_table="t")


def test_production_defaults_to_bedrock_nova_and_titan(monkeypatch):
    monkeypatch.delenv("MT_EMBEDDINGS")  # conftest turns meaning search off for every other test
    s = Settings(**GOOD)
    assert (s.llm_provider, s.embeddings, s.client_ip_header) == ("converse", "bedrock", "x-viewer-ip")
    assert s.converse_chat_model == "us.amazon.nova-lite-v1:0"


def test_development_stays_permissive():
    s = Settings(_env_file=None, llm_provider="ollama", embeddings="local")
    assert s.env == "development" and s.llm_provider == "ollama" and not s.client_ip_header


@pytest.mark.parametrize("bad", [
    {"signing_secret": "short"},
    {"llm_provider": "ollama"},
    {"llm_provider": "none"},
    {"embeddings": "local"},
    {"guard_enabled": False},
    {"soggy_notes_url": "http://soggynotes.com"},
])
def test_production_refuses_unsafe_settings(bad):
    with pytest.raises(ValidationError):
        Settings(**{**GOOD, **bad})


def test_production_requires_an_explicit_signing_secret():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, env="production")


def test_production_headers_and_docs(monkeypatch):
    monkeypatch.setattr(main, "PRODUCTION", True)
    monkeypatch.setattr(main.settings, "soggy_notes_url", "https://www.soggynotes.com")
    r = TestClient(main.app).get("/api/health")
    csp = r.headers["content-security-policy"]
    assert "frame-src https://www.soggynotes.com" in csp and "frame-ancestors 'none'" in csp
    assert r.headers["strict-transport-security"] and r.headers["x-content-type-options"] == "nosniff"


def test_the_callers_address_comes_from_cloudfronts_header(monkeypatch):
    monkeypatch.setattr(main.settings, "client_ip_header", "cloudfront-viewer-address")

    class Req:
        client = type("C", (), {"host": "10.0.0.1"})()
        headers = {"cloudfront-viewer-address": "203.0.113.9:4711"}

    same = main._client_key(Req())
    Req.headers = {"cloudfront-viewer-address": "203.0.113.9:9999"}  # another port, same person
    assert main._client_key(Req()) == same
    Req.headers = {"cloudfront-viewer-address": "[2001:db8::1]:4711"}
    assert main._client_key(Req()) != same
    Req.headers = {}
    assert main._client_key(Req())  # no header: falls back to the connection's address


def _template():
    import yaml

    class Loader(yaml.SafeLoader):
        pass
    Loader.add_multi_constructor("!", lambda loader, tag, node: {tag: loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode)
                                                                 else loader.construct_sequence(node, deep=True)})
    return yaml.load((Path(__file__).parent.parent / "deploy" / "template.yaml").read_text(), Loader)["Resources"]  # noqa: S506 - our own file, a safe loader


def test_only_cloudfront_can_reach_the_function():
    r = _template()
    assert r["App"]["Properties"]["FunctionUrlConfig"]["AuthType"] == "AWS_IAM"
    allowed = [x["Properties"] for x in r.values() if x["Type"] == "AWS::Lambda::Permission"]
    assert {p["Action"] for p in allowed} == {"lambda:InvokeFunctionUrl", "lambda:InvokeFunction"}
    assert all(p["Principal"] == "cloudfront.amazonaws.com" and "${Cdn}" in p["SourceArn"]["Sub"] for p in allowed)
    config = r["Cdn"]["Properties"]["DistributionConfig"]
    assert config["Origins"][0]["OriginAccessControlId"] and "OriginCustomHeaders" not in config["Origins"][0]["CustomOriginConfig"]


def test_the_visitors_address_is_written_by_cloudfront_on_every_request():
    r = _template()
    config = r["Cdn"]["Properties"]["DistributionConfig"]
    for behavior in (config["DefaultCacheBehavior"], *config["CacheBehaviors"]):
        assert behavior["FunctionAssociations"][0]["EventType"] == "viewer-request"
    assert "request.headers['x-viewer-ip'] = { value: event.viewer.ip }" in r["VisitorAddress"]["Properties"]["FunctionCode"]
    # The visitor's address and the body's fingerprint get through because only Host is held back. CloudFront refuses a policy that names the fingerprint.
    rules = {name: r[name]["Properties"]["OriginRequestPolicyConfig"]["HeadersConfig"] for name in ("OriginRequest", "StaticRequest")}
    assert rules["OriginRequest"] == {"HeaderBehavior": "allExcept", "Headers": ["Host"]}
    assert rules["StaticRequest"] == {"HeaderBehavior": "whitelist", "Headers": [Settings(**GOOD).client_ip_header]}
    assert config["DefaultCacheBehavior"]["OriginRequestPolicyId"] == {"Ref": "OriginRequest"}
    assert all(b["OriginRequestPolicyId"] == {"Ref": "StaticRequest"} for b in config["CacheBehaviors"])


def test_the_browser_sends_the_fingerprint_of_every_body():
    js = (Path(__file__).parent.parent / "web" / "app.js").read_text()
    assert js.count('method: "POST"') == 1 and '"x-amz-content-sha256": await sha256(bytes)' in js


def test_notes_are_separate_unless_the_message_asks_for_together():
    for yes in ("play a third together", "both notes at the same time", "play them simultaneously", "as a chord please"):
        assert asked_together(yes), yes
    for no in ("play a major third", "play a major third and a perfect fifth from C", "what does a minor sixth sound like"):
        assert not asked_together(no), no


BARS = ["m1: D4 q, D4 h, D4 q", "m2: D4 q, F4 q, B-4 q, D5 q", "m3: D5 h, C5 q., B4 8th", "m4: C5 w"]


def test_modes_are_the_degrees_of_the_key_the_bars_rest_on():
    assert modes_in_bars(BARS, [1, 2, 3], "F") == [6]  # all three rest on D, the 6th degree of F: D Aeolian
    assert modes_in_bars(BARS, [1, 2, 3, 4], "F") == [6, 5]  # bar 4 rests on C: C Mixolydian
    assert modes_in_bars(BARS, [1, 2, 3, 4], "C") == [2, 1]  # the same bars in C: D Dorian, then C Ionian
    assert modes_in_bars(BARS, [], "F") == [6, 5]
    assert modes_in_bars(BARS, [9], "F") == []  # a bar that isn't there
    assert modes_in_bars(["m1: F#4 w"], [1], "F") == []  # resting on a note outside the key


def test_mode_names_follow_the_key():
    assert mode_names_in("F", [6, 3]) == ["D Aeolian", "A Phrygian"]
    assert mode_names_in("F", [4]) == ["Bb Lydian"]
    assert mode_names_in("C", [2]) == ["D Dorian"]


def test_a_named_tonic_and_mode_becomes_the_right_key_and_number():
    assert tonic_modes("what does D dorian sound like") == ("C", [2])
    assert tonic_modes("play A Phrygian") == ("F", [3])
    assert tonic_modes("D Aeolian and A Phrygian") == ("F", [6, 3])
    assert tonic_modes("play mode 4") is None
    r = build_request("arpeggio", "D", [], ["Dorian"], False, "https://www.soggynotes.com", "what does D dorian sound like")
    assert "key=C" in r["url"] and "modes=2" in r["url"] and r["label"].startswith("D Dorian")


def test_the_starting_note_comes_from_the_message_or_the_estimated_key():
    assert key_in_message("what modes are in bars 1-3 in F") == "F"
    assert key_in_message("this song is in F") == "F"
    assert key_in_message("modes in bars 1 to 3, key of Bb") == "Bb"
    assert key_in_message("is this in a way modal") is None
    assert tonic_of("C major") == "C" and tonic_of("B- minor") == "Bb" and tonic_of(None) is None


ASKS = "Would you like me to open Soggy Notes so you can hear"


def _pop_up(events):
    """The offer: it comes last, right after the question, and nothing opens before it."""
    assert [e["type"] for e in events][-3:] == ["text", "soggy", "done"] and ASKS in events[-3]["text"]
    assert sum(e["type"] == "soggy" for e in events) == 1
    return events[-2]


def _signed_with_bars():
    result, _, _ = analyze(scale_musicxml())
    result.measure_text = BARS
    return {"analysis": result.model_dump(mode="json"), "signature": sign(result, main.settings.signing_secret)}


def test_modes_asked_about_the_music_come_from_the_bars_and_sound_together(monkeypatch):
    fake = FakeLLM()

    async def guard(text, history=None):
        return TopicVerdict(on_topic=True, reason="t", lookup=False, soggy_pattern="arpeggio", soggy_key="C",
                            soggy_modes=["Dorian"], soggy_from_piece=True)

    fake.guard = guard
    monkeypatch.setattr(main, "_llm", fake)
    r = TestClient(main.app).post("/api/chat", json={**_signed_with_bars(), "message": "what modes are in bars 1-3 in F"})
    ev = _pop_up(sse_events(r))
    assert ev["type"] == "soggy" and "key=F" in ev["url"] and "modes=6" in ev["url"] and "playback=all-together" in ev["url"]


def test_a_missed_classification_is_caught_when_bars_and_modes_are_named(monkeypatch):
    monkeypatch.setattr(main, "_llm", FakeLLM(lookup=False))  # its verdict has no soggy_ fields
    body = _signed_with_bars()
    ev = sse_events(TestClient(main.app).post("/api/chat", json={**body, "message": "what modes are in bars 1-3 in F"}))
    ev = _pop_up(ev)
    assert ev["type"] == "soggy" and "modes=6" in ev["url"]
    plain = sse_events(TestClient(main.app).post("/api/chat", json={**body, "message": "what is the key of bar 3"}))
    assert all(e["type"] != "soggy" for e in plain)


def test_the_chat_is_told_what_each_bar_rests_on():
    pairs = bar_modes(BARS, [1, 2, 3, 4], "F")
    assert pairs == [(1, 6), (2, 6), (3, 6), (4, 5)]
    assert describe_bar_modes(pairs, "F") == "Bars 1-3 rest on D (mode 6 of F major, D Aeolian). Bar 4 rests on C (mode 5 of F major, C Mixolydian)."


def test_mode_questions_about_the_music_are_answered_from_the_notes_not_the_model(monkeypatch):
    fake = FakeLLM(lookup=False)
    monkeypatch.setattr(main, "_llm", fake)
    body = _signed_with_bars()
    events = sse_events(TestClient(main.app).post("/api/chat", json={**body, "message": "what modes are in bars 1-4 in F"}))
    text = "".join(e.get("text", "") for e in events if e["type"] == "text")
    assert "Bars 1-3 rest on D (mode 6 of F major, D Aeolian)" in text and "Bar 4 rests on C" in text
    assert events[-1]["type"] == "done"


def test_a_minor_estimate_is_counted_in_its_relative_major():
    assert home_major_of("D minor")[0] == "F" and home_major_of("C major")[0] == "C" and home_major_of(None) is None
    assert home_major_of("A minor")[0] == "C" and home_major_of("E- major")[0] == "Eb"
    _, basis = home_major_of("D minor")
    text = summarize_bar_modes([(1, 6), (2, 6), (3, 5)], "F", True, False, basis)
    assert "D Aeolian (mode 6 of F major)" in text and "D major" not in text and "same notes as D minor" in text


def test_keys_are_spelled_as_musicians_write_them():
    from meetthemusic.soggynotes import MAJOR_KEYS, degree_name, major_key
    assert [major_key(k) for k in ("D#", "A#", "G#", "Eb", "F#", "Gb", "C#", "Db", "Cb", "E#", "Fb")] == ["Eb", "Bb", "Ab", "Eb", "F#", "Gb", "C#", "Db", "Cb", "F", "E"]
    for k in MAJOR_KEYS:  # one of each letter, and never sharps and flats together
        notes = [degree_name(k, n) for n in range(1, 8)]
        assert sorted(n[0] for n in notes) == list("ABCDEFG") and not ("#" in "".join(notes) and "b" in "".join(notes)), notes
    assert mode_names_in("Eb", [1, 4, 5]) == ["Eb Ionian", "Ab Lydian", "Bb Mixolydian"]
    assert mode_names_in("F#", [7]) == ["E# Locrian"] and mode_names_in("Gb", [4]) == ["Cb Lydian"]
    assert tonic_modes("play Eb Dorian") == ("Db", [2]) and tonic_modes("play F# Lydian") == ("C#", [4])
    assert home_major_of("E- minor")[0] == "Gb" and home_major_of("D# minor")[0] == "F#" and home_major_of("C minor")[0] == "Eb"


def test_the_pop_up_still_gets_sharps_while_the_title_has_flats():
    r = build_request("arpeggio", "Eb", [], ["1", "5"], True, BASE)
    assert "key=D%23" in r["url"] and r["config"]["key"] == "D#"
    assert r["label"] == "Eb Ionian, Bb Mixolydian arpeggios (modes 1, 5 of Eb major)"
    i = build_request("interval", "b♭", ["perfect 5"], [], False, BASE)
    assert i["config"]["key"] == "A#" and i["label"] == "perfect 5 in Bb"
    assert build_request("arpeggio", "C", [], ["Dorian"], False, BASE, "what does Eb Dorian sound like")["label"].startswith("Eb Dorian")


def test_a_flat_key_is_counted_and_named_in_flats():
    pairs = bar_modes(["m1: Eb4 w", "m2: Bb4 w", "m3: D4 w"], [1, 2, 3], "Eb")
    assert pairs == [(1, 1), (2, 5), (3, 7)]
    text = summarize_bar_modes(pairs, "Eb", True, False, home_major_of("Eb major")[1])
    assert "Eb Ionian (mode 1 of Eb major)" in text and "Bb Mixolydian" in text and "#" not in text


def test_a_minor_key_the_person_types_is_counted_in_its_relative_major():
    from meetthemusic.soggynotes import key_named
    for said in ("what modes are in bars 1-3 in D minor", "this song is in Dm", "bars 1 to 3, key of D min", "in d minor", "modes of D minor", "mode 2 of D minor", "what are the D minor modes"):
        assert key_named(said) == ("F", "D"), said
    assert key_named("in E flat minor") == ("Gb", "Eb") and key_named("in F# minor") == ("A", "F#") and key_named("in A minor") == ("C", "A")
    assert key_named("in D") == ("D", None) == key_named("in D major") and key_named("in E flat") == ("Eb", None)
    for no in ("is this in a minor key", "is it in a minor way", "what is Dm7", "why does the D minor chord work"):
        assert key_named(no) is None, no


def test_the_modes_of_a_minor_key_are_its_relative_majors():
    r = build_request("arpeggio", "D", [], [], False, BASE, "play the modes of D minor")
    assert r["config"]["key"] == "F" and r["config"]["modes"] == [1, 2, 3, 4, 5, 6, 7]
    assert "G Dorian" in r["label"] and "Bb Lydian" in r["label"] and "D Aeolian" in r["label"] and r["basis"] == "F major, which has the same notes as D minor"
    assert build_request("arpeggio", "D", [], ["2"], False, BASE, "play mode 2 of D minor")["label"].startswith("G Dorian")
    assert build_request("arpeggio", "D", [], ["Aeolian"], False, BASE, "play a D natural minor scale")["label"].startswith("D Aeolian")
    assert build_request("arpeggio", "D", [], [], False, BASE, "play the modes of D major")["config"]["key"] == "D"
    assert build_request("arpeggio", "D", [], ["Dorian"], False, BASE, "play D Dorian")["config"]["key"] == "C"  # still the one that starts on D
    i = build_request("interval", "D", ["minor 3"], [], False, BASE, "play D minor 3rd")
    assert i["config"]["key"] == "D" and i["label"] == "minor 3 in D"


def test_a_typed_minor_key_in_the_chat(monkeypatch):
    monkeypatch.setattr(main, "_llm", FakeLLM(lookup=False))
    body = _signed_with_bars()
    events = sse_events(TestClient(main.app).post("/api/chat", json={**body, "message": "what modes are in bars 1-4 in D minor"}))
    text = "".join(e.get("text", "") for e in events if e["type"] == "text")
    assert "key=F" in _pop_up(events)["url"] and "Bars 1-3 rest on D (mode 6 of F major, D Aeolian)" in text
    assert "I counted in F major, which has the same notes as D minor." in text


def test_the_page_keeps_chord_numbers_when_it_drops_octaves():
    js = (Path(main.__file__).parent.parent / "web" / "app.js").read_text()
    pattern = re.search(r"const dropOctaves = .*?replace\(/(.+?)/g", js).group(1)
    assert re.sub(pattern, r"\1", "C4, Bb3 and F#5 over Eb7, B7, Ab6, C9, Bb7#5") == "C, Bb and F# over Eb7, B7, Ab6, C9, Bb7#5"


def _asked_to_play(monkeypatch, message, **soggy):
    fake = FakeLLM()

    async def guard(text, history=None):
        return TopicVerdict(on_topic=True, reason="t", lookup=False, soggy_key="D", **soggy)

    fake.guard = guard
    monkeypatch.setattr(main, "_llm", fake)
    events = sse_events(TestClient(main.app).post("/api/chat", json={**_signed_with_bars(), "message": message}))
    return events, getattr(fake, "last_library", "")


def test_modes_sound_together_and_intervals_separately_unless_asked(monkeypatch):
    dorian = dict(soggy_pattern="arpeggio", soggy_modes=["Dorian"])
    third = dict(soggy_pattern="interval", soggy_intervals=["major 3"])
    for message, soggy, playback in (("what does D Dorian sound like", dorian, "all-together"), ("play the modes of D minor", dorian, "all-together"),
                                     ("play D Dorian one note at a time", dorian, "sequence"), ("play a major third from D", third, "sequence"),
                                     ("what modes are in bars 1-3 in F, separately", dorian, "sequence")):
        events, _ = _asked_to_play(monkeypatch, message, **soggy)
        assert _pop_up(events)["config"]["playback"] == playback, message
    assert "one note at a time" in "".join(e.get("text", "") for e in events)


def test_what_is_played_is_explained_from_the_textbook(monkeypatch):
    events, given = _asked_to_play(monkeypatch, "what does D Dorian sound like", soggy_pattern="arpeggio", soggy_modes=["Dorian"])
    assert "<passage" in given and any(e["type"] == "sources" for e in events)


def test_the_chat_is_told_when_the_textbook_has_nothing(monkeypatch):
    fake = FakeLLM(lookup=True, search_query="zyzzyva flugelhorn valves")
    monkeypatch.setattr(main, "_llm", fake)
    TestClient(main.app).post("/api/chat", json={**signed_analysis(), "message": "why?"})
    assert 'for "zyzzyva flugelhorn valves" found nothing' in fake.last_library and "explain no theory" in fake.last_library


def test_the_prompt_never_allows_answers_from_memory():
    from meetthemusic.prompts import CHAT_SYSTEM
    assert "Never add theory, history or facts from your own memory" in CHAT_SYSTEM
    assert "answer from general knowledge" not in CHAT_SYSTEM and "your own knowledge" not in CHAT_SYSTEM


def test_two_notes_or_a_chord_from_the_piece():
    from meetthemusic.soggynotes import part_of_bar
    def ask(**raw):
        args = part_of_bar(raw)[1]
        return args and (args["key"], args["intervals"] or args["modes"])
    assert ask(notes=["B3", "Bb3"]) == ("Bb", ["minor-2"])  # the lower note is the starting note, whichever is named first
    assert ask(notes=["Cb4", "Eb4"]) == ("Cb", ["major-3"]) and ask(notes=["Eb4", "Cb4"]) == ("Cb", ["major-3"])
    assert ask(notes=["Eb4", "Bb4"]) == ("Eb", ["perfect-5"]) and ask(notes=["C4", "E5"]) == ("C", ["major-3"])
    assert ask(chord="B7") == ("E", ["5"]) and ask(chord="Ebmaj7") == ("Eb", ["1"]) and ask(chord="F-7/Bb") == ("Eb", ["2"])
    for raw in ({"notes": ["C4"]}, {"notes": ["H4", "<b>"]},
                {"chord": "Bb7#5"}, {"chord": "Ao7"}, {"chord": 7}, {}, None):
        assert part_of_bar(raw)[1] is None, raw


def test_only_one_thing_plays_per_reply():
    from meetthemusic.llm import ToolTurn
    result, _, _ = analyze(scale_musicxml())
    turn = ToolTurn(result, ("play_measures", "open_soggy_notes"))
    assert turn.run("play_measures", {"first": 1, "last": 2})[2] == ("play", 1, 2)
    assert turn.run("play_measures", {"first": 1, "last": 2})[::2] == (False, None) and turn.run("open_soggy_notes", {"notes": ["C4", "E4"]})[2] is None
    part = ToolTurn(result, ("open_soggy_notes",))
    assert part.run("play_measures", {"first": 1, "last": 1})[2] is None  # less than a bar was asked for
    assert part.run("open_soggy_notes", {"notes": ["C4"]})[2] is None and part.run("open_soggy_notes", {"notes": ["C4", "E4"]})[2][0] == "soggy"
    assert ToolTurn(result, ()).run("play_measures", {"first": 1, "last": 1})[2] is None  # Soggy Notes is already playing


def test_less_than_a_bar_opens_soggy_notes_and_says_so_first(monkeypatch):
    from meetthemusic.soggynotes import WHAT_IT_IS, part_of_bar

    class Part(FakeLLM):
        async def guard(self, text, history=None):
            return TopicVerdict(on_topic=True, reason="t", lookup=False, soggy_pattern="interval", soggy_key="B", soggy_intervals=["minor 2"])

        async def chat(self, analysis, history, message, library="", may_play=()):
            self.may_play = may_play
            yield ("text", "Sure, one moment. ")
            yield ("soggy", part_of_bar({"notes": ["D4", "F4"]})[1])
            yield ("text", "D up to F is a minor third.")

    fake = Part()
    monkeypatch.setattr(main, "_llm", fake)
    events = sse_events(TestClient(main.app).post("/api/chat", json={**_signed_with_bars(), "message": "play the interval in bar 2"}))
    assert fake.may_play == ("open_soggy_notes",)
    pop_ups = [e for e in events if e["type"] == "soggy"]
    assert len(pop_ups) == 1 and pop_ups[0]["config"]["key"] == "D" and pop_ups[0]["config"]["intervals"] == ["minor-3"]  # not the classifier's guess
    assert "".join(e.get("text", "") for e in events) == f"D up to F is a minor third.\n\n{WHAT_IT_IS} {ASKS} it and play around with the key?"


def test_an_interval_asked_for_by_name_opens_with_the_same_words_and_no_bars_play(monkeypatch):
    events, _ = _asked_to_play(monkeypatch, "play a major third from D", soggy_pattern="interval", soggy_intervals=["major 3"])
    text = "".join(e.get("text", "") for e in events)
    assert text.count(ASKS) == 1 and not text.startswith("Soggy") and _pop_up(events)["config"]["key"] == "D"


def test_three_or_more_notes_are_played_against_the_root_and_named():
    from meetthemusic.soggynotes import part_of_bar
    args = part_of_bar({"notes": ["G4", "Bb3", "Eb4", "Bb4"]}, home="Eb")[1]
    assert (args["key"], args["intervals"]) == ("Bb", ["major-6", "perfect-4"])  # the lowest is the root; the others keep their order
    assert "against the root, Bb (the lowest note). The intervals include:" in args["say"]
    assert "- Root to first harmony: Bb to G, major 6th\n- Root to second harmony: Bb to Eb, perfect 4th" in args["say"]
    assert "Bb also comes back in another octave" in args["say"] and "fit best into **Bb Mixolydian**, mode 5 of Eb major" in args["say"]
    assert build_request(args["pattern"], args["key"], args["intervals"], args["modes"], False, BASE)["config"]["intervals"] == ["major-6", "perfect-4"]
    assert "**A Phrygian**" in part_of_bar({"notes": ["A3", "Bb3", "E4"]}, home="F")[1]["say"]
    tritone = part_of_bar({"notes": ["B3", "D4", "F4"]}, home="C")[1]
    assert tritone["intervals"] == ["minor-3"] and "B to F, tritone (Soggy Notes can't play this one)" in tritone["say"] and "B Locrian" in tritone["say"]
    assert "C to E, major 3rd, plus an octave" in part_of_bar({"notes": ["C3", "E4", "G4"]})[1]["say"]
    repeated = part_of_bar({"notes": ["Bb3", "Bb3", "Bb3", "Eb4"]}, home="Eb")[1]
    assert repeated["intervals"] == ["perfect-4"] and "Root to first harmony: Bb to Eb" in repeated["say"] and "**Bb Mixolydian**" in repeated["say"]
    assert "So few notes fit other modes too" in repeated["say"] and "another octave" not in repeated["say"]


def test_a_chord_soggy_notes_does_not_have_is_played_from_its_root():
    from meetthemusic.soggynotes import part_of_bar
    args = part_of_bar({"chord": "Bb7#5"}, {"Bb7#5": ["Bb", "D", "F#", "Ab"]}, "Eb")[1]
    assert args["key"] == "Bb" and args["intervals"] == ["major-3", "minor-6", "minor-7"] and "minor 6th by ear, written as a 5th" in args["say"]
    assert "3 of the 4 notes are in it" in args["say"]


def test_the_same_note_in_two_octaves_offers_the_measure(monkeypatch):
    from meetthemusic.soggynotes import part_of_bar
    words = "Those are the same note an octave apart, I can play the measure they are in so you can hear them."
    assert part_of_bar({"notes": ["C4", "C5"], "measures": [3]})[1] == {"pattern": "", "say": words}
    assert "the measures they are in" in part_of_bar({"notes": ["C4", "C5"], "measures": [3, 4]})[1]["say"]
    assert part_of_bar({"notes": ["C4", "C4"], "measures": [3]})[1]["say"].startswith("Those are the same note, I can play")

    class Octave(FakeLLM):
        async def guard(self, text, history=None):
            return TopicVerdict(on_topic=True, reason="t", lookup=False, part_of_bar=True)

        async def chat(self, analysis, history, message, library="", may_play=()):
            yield ("text", "One moment. ")
            yield ("answer", words)
            yield ("text", "And more.")

    monkeypatch.setattr(main, "_llm", Octave())
    events = sse_events(TestClient(main.app).post("/api/chat", json={**_signed_with_bars(), "message": "play the octave in bar 3"}))
    assert "".join(e.get("text", "") for e in events) == words and all(e["type"] != "soggy" for e in events)


def test_a_chord_named_from_the_piece_is_not_taken_for_a_question_about_modes(monkeypatch):
    from meetthemusic.analysis import ChordInfo
    from meetthemusic.bars import cited_chord
    result, _, _ = analyze(scale_musicxml())
    result.chords = [ChordInfo(measure=2, symbol="Abmaj7", pitches=["Ab", "C", "Eb", "G"]), ChordInfo(measure=2, symbol="Eb")]
    assert cited_chord("play the notes of the Abmaj7.", result) == "Abmaj7" and cited_chord("what is bar 2 in Eb", result) is None

    class Chord(FakeLLM):
        async def guard(self, text, history=None):
            return TopicVerdict(on_topic=True, reason="t", lookup=False, soggy_pattern="arpeggio", soggy_key="Ab", soggy_modes=["Ionian"])

        async def chat(self, analysis, history, message, library="", may_play=()):
            self.may_play = may_play
            yield ("text", "Hi.")

    fake = Chord()
    monkeypatch.setattr(main, "_llm", fake)
    body = {"analysis": result.model_dump(mode="json"), "signature": sign(result, main.settings.signing_secret)}
    events = sse_events(TestClient(main.app).post("/api/chat", json={**body, "message": "let me hear the notes of the Abmaj7 in bar 2 one by one"}))
    pop_ups = [e["config"] for e in events if e["type"] == "soggy"]
    assert [(c["key"], c["modes"], c["playback"]) for c in pop_ups] == [("G#", [1], "sequence")]  # that chord, not a list of modes
    assert fake.may_play == ()  # the app opened it, so nothing else plays


def test_a_tritone_gets_its_own_answer():
    from meetthemusic.soggynotes import part_of_bar
    words = "That is a tritone! I can play that measure again so you can hear it."
    assert part_of_bar({"notes": ["B3", "F4"], "measures": [4]})[1] == {"pattern": "", "say": words}
    assert part_of_bar({"notes": ["B3", "F4", "B3"], "measures": [4]})[1]["say"] == words
    assert "I can play those measures again" in part_of_bar({"notes": ["F4", "B3"], "measures": [4, 5]})[1]["say"]
    assert "measure" not in part_of_bar({"notes": ["C4", "F#4"]})[1]["say"]  # not from the piece: no measure to offer


@pytest.mark.parametrize("message, raw, playback, how", [
    ("play the B7 in bar 24 one note at a time", {"chord": "B7"}, "sequence", "one note at a time"),
    ("let me hear the notes of the B7", {"notes": ["B2", "D#3", "F#3", "A3"]}, "sequence", "one note at a time"),
    ("just the B7 in bar 24", {"chord": "B7"}, "all-together", "with the notes together"),
])
def test_a_seventh_chord_plays_as_its_modes_arpeggio(monkeypatch, message, raw, playback, how):
    from meetthemusic.soggynotes import part_of_bar

    class Chord(FakeLLM):
        async def guard(self, text, history=None):
            return TopicVerdict(on_topic=True, reason="t", lookup=False, part_of_bar=True)

        async def chat(self, analysis, history, text, library="", may_play=()):
            yield ("soggy", part_of_bar(raw, {"B7": ["B", "D#", "F#", "A"]}, "Eb")[1])

    monkeypatch.setattr(main, "_llm", Chord())
    events = sse_events(TestClient(main.app).post("/api/chat", json={**_signed_with_bars(), "message": message}))
    pop_up = next(e for e in events if e["type"] == "soggy")
    assert (pop_up["config"]["key"], pop_up["config"]["modes"], pop_up["config"]["playback"]) == ("E", [5], playback)
    assert "".join(e.get("text", "") for e in events).startswith("B7 is the Mixolydian arpeggio in the key of E.") and f"{ASKS} it {how} and play" in events[-3]["text"]


def test_a_tritone_that_is_not_from_the_piece_offers_no_measure():
    from meetthemusic.llm import ToolTurn
    result, _, _ = analyze(scale_musicxml())
    raw = {"notes": ["C4", "F#4"], "measures": [1]}
    assert "measure" not in ToolTurn(result, ("play_measures", "open_soggy_notes")).run("open_soggy_notes", raw)[2][1]
    assert "that measure again" in ToolTurn(result, ("open_soggy_notes",)).run("open_soggy_notes", raw)[2][1]


def test_a_yes_to_the_measure_offer_plays_the_measure(monkeypatch):
    from meetthemusic.soggynotes import accepts_measure
    offers = ("That is a tritone! I can play that measure again so you can hear it.",
              "Those are the same note an octave apart, I can play the measures they are in so you can hear them.")
    assert all(accepts_measure(yes, o) for o in offers for yes in ("yes", "Yes please", "sure", "ok, play it", "play the measure"))
    assert not accepts_measure("no thanks", offers[0]) and not accepts_measure("yes", "Do you want more detail?")

    class Yes(FakeLLM):
        async def guard(self, text, history=None):
            return TopicVerdict(on_topic=True, reason="t", lookup=False, part_of_bar=True, soggy_pattern="interval", soggy_intervals=["minor 2"])

        async def chat(self, analysis, history, message, library="", may_play=()):
            self.may_play, self.given = may_play, library
            yield ("play", 2, 2)

    fake = Yes()
    monkeypatch.setattr(main, "_llm", fake)
    history = [{"role": "user", "content": "play the tritone in bar 2"}, {"role": "assistant", "content": offers[0]}]
    events = sse_events(TestClient(main.app).post("/api/chat", json={**_signed_with_bars(), "message": "yes", "history": history}))
    assert fake.may_play == ("play_measures",) and [e["type"] for e in events if e["type"] in ("play", "soggy")] == ["play"]
    assert "worked out by the app" in fake.given


def test_every_reply_the_app_writes_is_recognized_as_its_own():
    from meetthemusic.soggynotes import app_wrote, describe_chord, part_of_bar
    assert app_wrote(summarize_bar_modes([(1, 6)], "F", True, True)) and app_wrote(summarize_bar_modes([(1, 6)], "F", False, True))
    assert app_wrote(describe_chord("B7", "E", 5)) and not app_wrote("Bar 4 has an Abmaj7.")
    assert all(app_wrote(part_of_bar({"notes": n})[1]["say"]) for n in (["C4", "C5"], ["C4", "F#4"], ["C4", "E4", "G4"]))


def test_go_on_after_the_mode_list_does_not_repeat_it(monkeypatch):
    fake = FakeLLM()

    async def guard(text, history=None):
        return TopicVerdict(on_topic=True, reason="t", lookup=False, soggy_pattern="arpeggio", soggy_from_piece=True)

    fake.guard = guard
    monkeypatch.setattr(main, "_llm", fake)
    c, body = TestClient(main.app), _signed_with_bars()
    first = "".join(e.get("text", "") for e in sse_events(c.post("/api/chat", json={**body, "message": "is any of that modal"})))
    history = [{"role": "user", "content": "is any of that modal"}, {"role": "assistant", "content": first}]
    events = sse_events(c.post("/api/chat", json={**body, "message": "go on", "history": history}))
    assert "so I went by the note each bar rests on" in first and fake.chat_calls == 1 and all(e["type"] != "soggy" for e in events)
    assert "worked out by the app" in fake.last_library


@pytest.mark.parametrize("message, key, mode", [
    ("play the C-7 one note at a time", "Eb", 6), ("play a G minor 7 chord", "F", 2), ("play Gm7", "F", 2), ("play an a minor 7 chord", "G", 2),
    ("play an F major 7 one note at a time", "F", 1), ("let me hear the notes of the Abmaj7", "Ab", 1), ("hear an A flat major seventh", "Ab", 1),
    ("play a B7", "E", 5), ("play the d7", "G", 5), ("hear a D dominant 7", "G", 5),
    ("play a D-7b5 one note at a time", "Eb", 7), ("play Dm7(b5)", "Eb", 7), ("play D minor 7 flat 5", "Eb", 7), ("play F# half diminished", "G", 7), ("hear the F♯ø7", "G", 7),
    ("play the relative minor one note at a time", "Eb", 6), ("play the relative minor of F", "F", 6), ("play the natural minor", "Eb", 6),
    ("play C natural minor", "Eb", 6), ("play the natural minor of D", "F", 6), ("play d natural minor", "F", 6),
])
def test_every_seventh_chord_and_minor_asked_for_by_name_has_its_mode(message, key, mode):
    from meetthemusic.soggynotes import named_arpeggio
    args = named_arpeggio(message, "Eb", False)
    assert args and (args["key"], args["modes"]) == (key, [str(mode)])


@pytest.mark.parametrize("message", [
    "play a minor 7 from C", "play a major seventh", "A minor seventh from D please", "play the Bb7#5", "play a C7b9", "play C7sus4", "play a C7 flat 9",
    "play the B7 and the Bb7", "play the interval from the root to the third of the C7", "play D Dorian over the D-7", "play bar 7", "play bars 5-7", "play the b7",
])
def test_other_requests_are_not_taken_for_a_seventh_chord(message):
    from meetthemusic.soggynotes import named_arpeggio
    assert named_arpeggio(message, "Eb", True) is None


def test_a_question_about_a_chord_opens_nothing():
    from meetthemusic.soggynotes import named_arpeggio
    for message in ("why is there a B7 in bar 24?", "what is the relative minor of Eb?", "play bars 24-25, I like the B7 there"):
        assert named_arpeggio(message, "Eb", False) is None


@pytest.mark.parametrize("message, guess, label, how", [
    ("play a D-7b5 one note at a time", {}, "D-7b5", "D-7b5 is the Locrian arpeggio in the key of Eb."),
    ("play an F major 7", dict(soggy_pattern="interval", soggy_intervals=["major 3"]), "Fmaj7", "Fmaj7 is the Ionian arpeggio in the key of F."),
    ("play the relative minor of F note by note", dict(soggy_pattern="arpeggio", soggy_modes=["Aeolian"]), "D minor", "D minor, the relative minor of F major, is the Aeolian arpeggio in the key of F."),
])
def test_a_chord_asked_for_by_name_opens_whatever_the_classifier_thought(monkeypatch, message, guess, label, how):
    events, note = _asked_to_play(monkeypatch, message, **guess)
    assert [e["label"] for e in events if e["type"] == "soggy"] == [label]
    assert "".join(e.get("text", "") for e in events).startswith(f"{how}\n\n") and "already told them" in note


CHORDS = [(1, "Ebmaj7", ["Eb", "G", "Bb", "D"]), (1, "C-7", ["C", "Eb", "G", "Bb"]), (2, "F-7", ["F", "Ab", "C", "Eb"]), (2, "Bb7", ["Bb", "D", "F", "Ab"]),
          (4, "B7", ["B", "D#", "F#", "A"]), (5, "F-7/Bb", ["Bb", "F", "Ab", "C", "Eb"]), (6, "Eb7", ["Eb", "G", "Bb", "Db"]), (7, "Eb6", ["Eb", "G", "Bb", "C"])]


def test_modes_come_from_the_root_of_the_chord_on_the_downbeat_when_it_is_in_the_key():
    from meetthemusic.soggynotes import chord_modes, summarize_chord_modes
    found, outside = chord_modes(CHORDS, [], "Eb", 8)
    # Measure 3 has no chord of its own, so Bb7 is still sounding on its downbeat; F-7/Bb goes by its root, F; 8 keeps Eb6.
    assert found == {1: [(1, "Ebmaj7"), (7, "Eb6"), (8, "Eb6")], 2: [(2, "F-7"), (5, "F-7/Bb")], 5: [(3, "Bb7")]}
    assert outside == [(4, "B7"), (6, "Eb7")]  # Eb7 is built on a note of the key, but its Db isn't in it
    text = summarize_chord_modes(found, outside, "Eb", False, "Eb major, the key I estimated")
    assert "**Eb Ionian** (mode 1 of Eb major) at measures 1 and 7-8: Ebmaj7, Eb6" in text and "**F Dorian** (mode 2 of Eb major) at measures 2 and 5" in text
    assert "Not in the key, so I gave no mode: B7 (measure 4), Eb7 (measure 6)." in text and "tell me (\"in F\")" in text
    assert chord_modes(CHORDS, [2, "last"], "Eb", 8) == ({2: [(2, "F-7")], 1: [(8, "Eb6")]}, [])
    assert chord_modes(CHORDS, [4], "Eb", 8) == ({}, [(4, "B7")]) and chord_modes([], [], "Eb", 8) == ({}, []) and chord_modes(CHORDS, [99], "Eb", 8) == ({}, [])


def _signed_with_chords():
    from meetthemusic.analysis import ChordInfo
    result, _, _ = analyze(scale_musicxml())
    result.chords, result.chords_aligned, result.estimated_key = [ChordInfo(measure=m, symbol=c, pitches=p) for m, c, p in CHORDS], True, "Eb major"
    return {"analysis": result.model_dump(mode="json"), "signature": sign(result, main.settings.signing_secret)}


def test_the_chat_names_the_mode_at_each_measure_then_offers_to_play_them(monkeypatch):
    monkeypatch.setattr(main, "_llm", FakeLLM(lookup=False))
    events = sse_events(TestClient(main.app).post("/api/chat", json={**_signed_with_chords(), "message": "what modes are in bars 1-4"}))
    text = "".join(e.get("text", "") for e in events)
    assert text.startswith("Going by the root of the chord on each downbeat") and "**F Dorian** (mode 2 of Eb major) at measure 2: F-7" in text
    assert _pop_up(events)["config"]["modes"] == [1, 2, 5] and f"{ASKS} them with the notes together" in text
    alone = sse_events(TestClient(main.app).post("/api/chat", json={**_signed_with_chords(), "message": "what mode is bar 4"}))
    assert all(e["type"] != "soggy" for e in alone) and "B7 (measure 4)" in "".join(e.get("text", "") for e in alone)  # no mode, so nothing to play


def test_why_a_measure_has_its_mode_is_explained_not_listed_again(monkeypatch):
    fake = FakeLLM(lookup=False)
    monkeypatch.setattr(main, "_llm", fake)
    events = sse_events(TestClient(main.app).post("/api/chat", json={**_signed_with_chords(), "message": "why is it Dorian at measure 2?"}))
    assert all(e["type"] != "soggy" for e in events) and "Going by the root" not in "".join(e.get("text", "") for e in events)
    assert "scale degree of that root" in fake.last_library and "F Dorian" in fake.last_library


def test_soggy_notes_is_described_only_the_first_time():
    from meetthemusic.soggynotes import WHAT_IT_IS, offer
    first = offer([])
    assert first.startswith(WHAT_IT_IS) and "piano keyboard" in first and first.endswith("play around with the key?")
    assert offer(["A reply.", first]).startswith("Would you like") and offer(["Soggy Notes doesn't have that one."]).startswith(WHAT_IT_IS)


def test_the_page_opens_soggy_notes_only_on_a_yes():
    js = (Path(main.__file__).parent.parent / "web" / "app.js").read_text()
    yes = re.compile(re.search(r"const YES = /(.+)/i;", js).group(1), re.I)
    assert all(yes.search(t) for t in ("yes", "Yes please!", "sure", "ok, open it", "go ahead", "Yeah, sounds good", "open Soggy Notes", "play it"))
    assert not any(yes.search(t) for t in ("no", "no thanks", "yes, but why is it Dorian?", "ok what about bar 7", "play bar 5", "please explain modes"))
    assert js.count("openSoggy(") == 3  # its definition, the button and the typed yes: never from the reply itself


def test_answers_about_the_modes_of_the_piece_say_they_are_estimates(monkeypatch):
    from meetthemusic.soggynotes import ESTIMATE
    asked, _ = _asked_to_play(monkeypatch, "what modes are in bars 1-3", soggy_pattern="arpeggio", soggy_from_piece=True)
    text = "".join(e.get("text", "") for e in asked)
    assert text.count(ESTIMATE) == 1 and text.index(ESTIMATE) < text.index("Would you like me to open")
    named, _ = _asked_to_play(monkeypatch, "what does D Dorian sound like", soggy_pattern="arpeggio", soggy_modes=["Dorian"])
    assert ESTIMATE not in "".join(e.get("text", "") for e in named)  # what a mode is, not a guess about the song


def test_asking_about_an_interval_is_enough_to_be_offered_soggy_notes():
    from meetthemusic.prompts import CHAT_SYSTEM, GUARD_SYSTEM
    assert "They don't have to ask to hear it" in GUARD_SYSTEM and "even if they \\" not in CHAT_SYSTEM
    assert "only asked about it, so the app can offer to let them hear it" in CHAT_SYSTEM


def test_www_is_sent_on_to_the_address_without_it():
    r = _template()
    aliases = r["Cdn"]["Properties"]["DistributionConfig"]["Aliases"]["If"][1]
    assert aliases == [{"Ref": "DomainName"}, {"Sub": "www.${DomainName}"}]
    code = r["VisitorAddress"]["Properties"]["FunctionCode"]
    assert code.index("host.indexOf('www.') === 0") < code.index("x-viewer-ip")
    node = shutil.which("node")
    if not node:
        pytest.skip("node isn't installed, so the function can't be run")
    ask = """
    const go = (host, uri, querystring) => handler({viewer: {ip: "203.0.113.9"}, request: {uri, querystring, headers: {host: {value: host}}}});
    console.log(JSON.stringify([go("www.example.com", "/a", {x: {value: "1"}, y: {value: "2", multiValue: [{value: "2"}, {value: "3"}]}, z: {value: ""}}),
                                go("www.example.com", "/", {}), go("example.com", "/", {})]));"""
    query, plain, main_site = json.loads(subprocess.run([node, "-e", code + ask], capture_output=True, text=True, check=True, timeout=20).stdout)
    assert query["statusCode"] == 301 and query["headers"]["location"]["value"] == "https://example.com/a?x=1&y=2&y=3&z"
    assert plain["headers"]["location"]["value"] == "https://example.com/"
    assert "statusCode" not in main_site and main_site["headers"]["x-viewer-ip"]["value"] == "203.0.113.9"


def test_the_back_link_in_the_pop_up_can_leave_the_page_but_only_when_it_is_tapped():
    """Soggy Notes' "Back to TomArbaugh.com" opens over the whole page, which a sandboxed frame may not do unless it is allowed to."""
    html = (Path(main.__file__).parent.parent / "web" / "index.html").read_text()
    allowed = re.search(r'id="soggy-frame"[^>]*sandbox="([^"]*)"', html)[1].split()
    assert "allow-top-navigation-by-user-activation" in allowed and "allow-top-navigation" not in allowed


# ---- several things in a row

@pytest.mark.parametrize("message, titles", [
    ("play C7 and F7", ["C7", "F7"]),
    ("can I hear Abmaj7 then C7?", ["Abmaj7", "C7"]),
    ("play a minor third from D and a perfect fifth from G", ["minor 3 from D", "perfect 5 from G"]),
    ("play D Dorian and then D Aeolian", ["D Dorian", "D Aeolian"]),
    ("play E to G then a B7", ["E to G (minor 3rd)", "B7"]),
    ("play C7", []), ("play C7 in bar 11 and bar 12", []), ("why is there a C7 and an F7?", []), ("play the third of C7 and F7", []),
    ("play D Dorian and E Phrygian", []),  # one key: Soggy Notes plays them in a row by itself
])
def test_several_things_are_named_in_order(message, titles):
    from meetthemusic.soggynotes import several_named
    assert [a["title"] for a in several_named(message, "Eb", False)] == titles


def test_two_chords_make_one_offer_that_plays_them_in_turn(monkeypatch):
    events, note = _asked_to_play(monkeypatch, "play C7 and then F7")
    ev = _pop_up(events)
    assert ev["label"] == "C7, then F7" and [s["label"] for s in ev["steps"]] == ["C7", "F7"]
    assert [(s["config"]["key"], s["config"]["modes"]) for s in ev["steps"]] == [("F", [5]), ("A#", [5])]
    assert ev["config"] == ev["steps"][0]["config"]  # a page from before this change still plays the first
    text = "".join(e.get("text", "") for e in events)
    assert "- C7 is the Mixolydian arpeggio in the key of F.\n- F7 is" in text and "one after the other" in text


def test_one_thing_has_no_steps(monkeypatch):
    events, _ = _asked_to_play(monkeypatch, "play a C7")
    assert "steps" not in _pop_up(events)


def test_the_chat_model_lines_up_several_sounds_but_plays_the_music_once():
    from meetthemusic.llm import ToolTurn
    analysis, _, _ = analyze(scale_musicxml())
    turn = ToolTurn(analysis, ("play_measures", "open_soggy_notes"))
    first, second = turn.run("open_soggy_notes", {"chord": "C7"}), turn.run("open_soggy_notes", {"chord": "F7"})
    assert first[0] and second[0] and [e[2][0] for e in (first, second)] == ["soggy", "soggy"] and "number 2" in second[1]
    assert not turn.run("open_soggy_notes", {"chord": "F7"})[0]  # the same again
    assert not turn.run("play_measures", {"first": 1, "last": 2})[0]
    music = ToolTurn(analysis, ("play_measures", "open_soggy_notes"))
    assert music.run("play_measures", {"first": 1, "last": 2})[0] and not music.run("open_soggy_notes", {"chord": "C7"})[0]
