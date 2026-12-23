import json

import pytest

from meetthemusic.reply_limit import GO_ON, NO_ROOM, ReplyLimiter, without_notes


def run(text, reply=10, sentence=50, cut_off=False, size=3):
    """The reply as shown, fed a few characters at a time like a stream. Limits are in tokens (4 characters)."""
    limiter = ReplyLimiter(reply, sentence)
    out = "".join(limiter.feed(text[i:i + size]) for i in range(0, len(text), size))
    return out + limiter.finish(cut_off)


def test_a_reply_under_the_limit_is_untouched():
    for text in ("Short and sweet.", "No full stop", "One.\n\n* **Two**: x\n* Three", "Is it modal? Mostly no.\n"):
        assert run(text) == text


def test_past_the_limit_the_sentence_is_finished_and_no_other_started():
    text = "This first sentence is already longer than forty characters. A second. A third."
    assert run(text) == "This first sentence is already longer than forty characters." + GO_ON
    assert run(text[:60]) == text[:60]  # nothing was left out, so nothing is said about it


def test_a_model_cut_off_part_way_leaves_out_the_unfinished_sentence():
    assert run("Mostly no. The clearest example here is Db in bars 4 and", reply=999, cut_off=True) == "Mostly no." + GO_ON
    assert run("Mostly no. It is Db.", reply=999, cut_off=True) == "Mostly no. It is Db." + GO_ON


@pytest.mark.parametrize("text", ["", "The clearest"])
def test_a_reply_with_no_whole_sentence_says_so(text):
    assert run(text, cut_off=True) == NO_ROOM


def test_a_run_on_sentence_is_broken_at_its_limit():
    limiter = ReplyLimiter(25, 25)
    first = limiter.feed("and then another chord, " * 30)
    assert len(first) <= 200 and first.endswith("chord, ") and limiter.full


def test_abbreviations_list_numbers_and_introductions_are_not_places_to_stop():
    long = "Forty characters and then a few more here"
    assert run(f"{long}, e.g. Db in m. 4 of Op. 9. Next one.") == f"{long}, e.g. Db in m. 4 of Op. 9." + GO_ON
    assert run(f"{long}:\n1. Ebmaj7 is home.\n2. Db is borrowed.") == f"{long}:\n1. Ebmaj7 is home.\n" + GO_ON
    assert run(f"{long}, in the key of C. Next one.") == f"{long}, in the key of C." + GO_ON


def test_the_apps_own_notes_are_kept_out_of_the_history():
    old = "\n\n*(Cut off here to keep replies short. Ask me to go on if you want the rest.)*"
    assert without_notes("Not really." + old) == "Not really." == without_notes("Not really." + GO_ON)
    assert without_notes(old) == "…"
    assert without_notes("Bar 4 (Db, bVII7) is borrowed.") == "Bar 4 (Db, bVII7) is borrowed."


def test_the_models_own_cap_leaves_room_for_thinking():
    from meetthemusic.config import Settings
    s = Settings(_env_file=None)
    assert (s.max_reply_tokens, s.max_sentence_tokens) == (2000, 1000)
    assert s.chat_max_tokens >= 2 * (s.max_reply_tokens + s.max_sentence_tokens)
    assert (s.max_reply_tokens + s.max_sentence_tokens) * 4 + 200 < s.max_history_chars  # a full reply can be sent back as history
