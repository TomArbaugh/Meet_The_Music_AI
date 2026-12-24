"""The logs that a wrong reading is debugged with: see LOGGING.md."""
import io
import json
import logging
import os
import re
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from meetthemusic import logging_setup, main, trace
from meetthemusic.errors import AppError, ErrorCode

from .helpers import scale_musicxml

CHECKS = ["c01_measures", "c02_notes", "c03_key", "c04_time", "c05_clefs", "c06_chords", "c07_staves", "c08_signs", "c09_bar_numbers", "c10_beats",
          "c11_staves_joined", "c12_rests"]


@pytest.fixture
def lines():
    """Every log line written during the test, as the JSON that would be on screen or in the file."""
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(logging_setup.JsonFormatter())
    logger = logging.getLogger("meetthemusic")
    before = logger.level
    logger.addHandler(handler)
    logger.setLevel("INFO")
    yield lambda event=None: [r for r in map(json.loads, out.getvalue().splitlines()) if event in (None, r["event"])]
    logger.removeHandler(handler)
    logger.setLevel(before)


@pytest.fixture
def no_trace():
    yield
    trace._trace.set(None)


def test_a_field_with_one_of_pythons_own_names_does_not_stop_the_app(lines):
    logging_setup.log_event("odd", message="hello", name="x", fine=1)
    assert (lines("odd")[0]["message_"], lines("odd")[0]["name_"], lines("odd")[0]["fine"]) == ("hello", "x", 1)


def test_a_bar_is_written_with_its_rests_and_a_bar_that_is_too_long_is_named():
    staff = trace.outline(scale_musicxml(wrong_measure=True))[0]
    assert trace.bar_text(staff["bars"][0]) == "C4:1 D4:1 E4:1 F4:1"
    counted = trace.summary(staff)
    assert (counted["bars"], counted["notes"], counted["wrong_bars"]) == (4, 17, [[2, 5.0, 4.0]])
    assert counted["times"] == [[1, "4/4"]] and counted["keys"] == [[1, 0]]


def test_each_step_says_which_bars_it_changed(lines, no_trace, tmp_path):
    trace.begin(str(tmp_path / "logs"))
    trace.stage("first-reading", scale_musicxml(wrong_measure=True))
    trace.stage("nothing", scale_musicxml(wrong_measure=True))
    trace.stage("fixed", scale_musicxml().replace("<step>D</step>", "<step>E</step>", 1))
    first, nothing, fixed = lines("reading_stage")
    assert first["bars"][0][0] == "C4:1 D4:1 E4:1 F4:1" and nothing["changed_bars"] == 0
    assert fixed["changed_bars"] == 2 and fixed["changes"][0] == {"staff": 1, "bar": 1, "was": "C4:1 D4:1 E4:1 F4:1", "now": "C4:1 E4:1 E4:1 F4:1"}
    kept = sorted(p.name for p in next((tmp_path / "readings").iterdir()).iterdir())
    assert kept == ["001-first-reading.musicxml", "002-nothing.musicxml", "003-fixed.musicxml"]


def test_only_the_newest_readings_are_kept(no_trace, tmp_path, monkeypatch):
    monkeypatch.setattr(trace, "KEEP_READINGS", 3)
    for n in range(5):
        (tmp_path / "readings" / f"2020010{n}-000000-old").mkdir(parents=True)
    trace.begin(str(tmp_path / "logs"))
    left = sorted(p.name for p in (tmp_path / "readings").iterdir())
    assert len(left) == 3 and left[:2] == ["20200103-000000-old", "20200104-000000-old"]


def test_without_a_log_folder_no_files_are_written(lines, no_trace):
    trace.begin("")
    assert trace.save("x.txt", "text") is None and lines("reading_started")[0]["files"] is None


def test_music_that_cannot_be_read_is_logged_and_does_not_stop_the_reading(lines, no_trace):
    trace.begin("")
    trace.stage("broken", "not music")
    assert lines("trace_failed")[0]["step"] == "broken"


def test_a_reading_ends_with_one_line_for_all_twelve_checks(lines, no_trace):
    trace.begin("")
    analysis, _, playback = main.analyze(scale_musicxml())
    trace.report(scale_musicxml(), analysis, playback)
    row = lines("reading_report")[0]
    assert [k for k in row if re.match(r"c\d\d_", k)] == CHECKS
    assert row["c01_measures"]["app"] == 4 and row["c10_beats"]["wrong_bars"] == [[]] and row["bars"][0][3] == "D4:1 G4:1 B4:1 C5:1"


def test_a_failed_call_says_why_in_the_log_but_not_to_the_visitor(lines):
    with pytest.raises(AppError):
        with logging_setup.timed("vision"):
            try:
                raise TimeoutError("no answer after 120 s")
            except TimeoutError as exc:
                raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Couldn't reach Claude.") from exc
    row = lines("vision")[0]
    assert row["error"] == "Couldn't reach Claude." and row["cause"] == "TimeoutError: no answer after 120 s"
    assert "cause" not in json.dumps(AppError(ErrorCode.MODEL_UNAVAILABLE, "Couldn't reach Claude.").to_dict("r", True))


def test_what_the_page_did_reaches_the_log_and_bad_lines_are_refused(lines):
    c = TestClient(main.app)
    ok = {"page": "abcd1234", "events": [{"event": "play", "at_ms": 5, "fields": {"first": 1, "last": 4}}]}
    assert c.get("/api/health").json()["client_log"] is True and c.post("/api/client-log", json=ok).json() == {"ok": True}
    row = lines("browser")[0]
    assert (row["action"], row["page"], row["detail"]) == ("play", "abcd1234", {"first": 1, "last": 4})
    assert c.post("/api/client-log", json={"page": "abcd1234", "events": [{"event": "Not Allowed!", "at_ms": 1}]}).status_code == 400
    assert c.post("/api/client-log", json={"page": "abcd1234", "events": [{"event": "x_y", "at_ms": 1, "fields": {"deep": {"a": 1}}}]}).status_code == 400


def test_the_pages_log_does_not_use_up_a_visitors_messages(monkeypatch):
    monkeypatch.setattr(main.settings, "rate_limit_per_minute", 2)
    c = TestClient(main.app)
    for _ in range(5):
        assert c.post("/api/client-log", json={"page": "abcd1234", "events": []}).status_code == 200
    assert c.post("/api/chat", json={}).status_code == 400  # refused for its content, not for being one too many


def test_production_keeps_no_files_and_takes_no_lines_from_the_page():
    code = ("from meetthemusic import main\n"
            "from meetthemusic.config import Settings\n"
            "paths={getattr(r,'path','') for r in main.app.routes}\n"
            "print('RESULT', main.CLIENT_LOG, '/api/client-log' in paths, repr(main.settings.log_dir))")
    env = {k: v for k, v in os.environ.items() if not k.startswith("MT_")} | {
        "MT_ENV": "production", "MT_LLM_PROVIDER": "converse", "MT_EMBEDDINGS": "off", "MT_ORIGIN_SECRET": "x" * 40, "MT_SIGNING_SECRET": "y" * 40,
        "MT_BUDGET_TABLE": "t", "MT_VISITOR_MAX_SONGS": "5", "MT_VISITOR_MAX_USD": "0.1", "MT_SOGGY_NOTES_URL": "https://soggynotes.com", "AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x"}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert "RESULT False False ''" in r.stdout, r.stdout[-800:] + r.stderr[-800:]
