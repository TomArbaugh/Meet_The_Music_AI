"""Soggy Notes pop-up: the server turns what was asked into an address, and checks every value."""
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

BASE = "https://soggynotes.com"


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
    assert r["url"] == "https://soggynotes.com/?key=C&pattern=interval&intervals=major-3,perfect-5&playback=all-together"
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


def test_chat_sends_an_soggy_event_before_the_reply(monkeypatch):
    fake = FakeLLM()
    verdict = TopicVerdict(on_topic=True, reason="t", lookup=False, soggy_pattern="interval", soggy_key="C",
                           soggy_intervals=["major 3", "perfect 5"], soggy_together=True)

    async def guard(text, history=None):
        return verdict

    fake.guard = guard
    monkeypatch.setattr(main, "_llm", fake)
    r = TestClient(main.app).post("/api/chat", json={**signed_analysis(), "message": "play a major third and a fifth"})
    events = sse_events(r)
    assert events[0]["type"] == "soggy" and events[0]["origin"] == main.settings.soggy_notes_url.rstrip("/")
    assert "intervals=major-3,perfect-5" in events[0]["url"]
    assert "Soggy Notes pop-up" in fake.last_library  # the tutor is told, so it doesn't claim it can't play sound


def test_no_soggy_event_for_ordinary_questions(monkeypatch):
    monkeypatch.setattr(main, "_llm", FakeLLM(lookup=False))
    r = TestClient(main.app).post("/api/chat", json={**signed_analysis(), "message": "What key is this?"})
    assert all(e["type"] != "soggy" for e in sse_events(r))


# ---- production switch ----

GOOD = dict(_env_file=None, env="production", signing_secret="s" * 40, origin_secret="o" * 32, visitor_max_songs=30, visitor_max_usd=0.5, budget_table="t")


def test_production_defaults_to_bedrock_nova_and_titan(monkeypatch):
    monkeypatch.delenv("MT_EMBEDDINGS")  # conftest turns meaning search off for every other test
    s = Settings(**GOOD)
    assert (s.llm_provider, s.embeddings, s.client_ip_header) == ("converse", "bedrock", "cloudfront-viewer-address")
    assert s.converse_chat_model == "us.amazon.nova-lite-v1:0"


def test_development_stays_permissive():
    s = Settings(_env_file=None, llm_provider="ollama", embeddings="local")
    assert s.env == "development" and s.llm_provider == "ollama" and not s.client_ip_header


@pytest.mark.parametrize("bad", [
    {"signing_secret": "short"},
    {"origin_secret": "short"},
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
    monkeypatch.setattr(main.settings, "soggy_notes_url", "https://soggynotes.com")
    r = TestClient(main.app).get("/api/health")
    csp = r.headers["content-security-policy"]
    assert "frame-src https://soggynotes.com" in csp and "frame-ancestors 'none'" in csp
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


def test_production_refuses_requests_that_skip_cloudfront(monkeypatch):
    monkeypatch.setattr(main, "PRODUCTION", True)
    monkeypatch.setattr(main.settings, "origin_secret", "o" * 32)
    c = TestClient(main.app)
    assert c.get("/api/health").status_code == 200  # the platform's own health check has no header
    r = c.get("/", headers={"x-origin-secret": "wrong"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
    assert c.get("/", headers={"x-origin-secret": "o" * 32}).status_code == 200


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
    r = build_request("arpeggio", "D", [], ["Dorian"], False, "https://soggynotes.com", "what does D dorian sound like")
    assert "key=C" in r["url"] and "modes=2" in r["url"] and r["label"].startswith("D Dorian")


def test_the_starting_note_comes_from_the_message_or_the_estimated_key():
    assert key_in_message("what modes are in bars 1-3 in F") == "F"
    assert key_in_message("this song is in F") == "F"
    assert key_in_message("modes in bars 1 to 3, key of Bb") == "A#"
    assert key_in_message("is this in a way modal") is None
    assert tonic_of("C major") == "C" and tonic_of("B- minor") == "A#" and tonic_of(None) is None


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
    ev = sse_events(r)[0]
    assert ev["type"] == "soggy" and "key=F" in ev["url"] and "modes=6" in ev["url"] and "playback=all-together" in ev["url"]


def test_a_missed_classification_is_caught_when_bars_and_modes_are_named(monkeypatch):
    monkeypatch.setattr(main, "_llm", FakeLLM(lookup=False))  # its verdict has no soggy_ fields
    body = _signed_with_bars()
    ev = sse_events(TestClient(main.app).post("/api/chat", json={**body, "message": "what modes are in bars 1-3 in F"}))[0]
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
    assert home_major_of("A minor")[0] == "C" and home_major_of("E- major")[0] == "D#"
    _, basis = home_major_of("D minor")
    text = summarize_bar_modes([(1, 6), (2, 6), (3, 5)], "F", True, False, basis)
    assert "D Aeolian (mode 6 of F major)" in text and "D major" not in text and "same notes as D minor" in text
