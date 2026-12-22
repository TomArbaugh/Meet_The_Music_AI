"""GLM / Converse provider against a fake boto3 client (no AWS calls)."""
import asyncio

import pytest
from botocore.exceptions import ClientError

from meetthemusic.analysis import analyze
from meetthemusic.config import Settings
from meetthemusic.converse import ConverseLLM, map_converse_error
from meetthemusic.errors import AppError, ErrorCode
from tests.helpers import scale_musicxml

S = Settings(llm_provider="converse")
ANALYSIS = analyze(scale_musicxml(), [], [], 0)[0]


class FakeClient:
    def __init__(self, converse=None, streams=None, error=None):
        self._converse, self._streams, self._error, self.calls = converse, list(streams or []), error, []

    def converse(self, **kw):
        self.calls.append(kw)
        if self._error:
            raise self._error
        return self._converse

    def converse_stream(self, **kw):
        self.calls.append(kw)
        return {"stream": iter(self._streams.pop(0))}


def tool_reply(name, data):
    return {"output": {"message": {"content": [{"toolUse": {"toolUseId": "t1", "name": name, "input": data}}]}},
            "stopReason": "tool_use", "usage": {"inputTokens": 10, "outputTokens": 5}}


def run(coro):
    return asyncio.run(coro)


def test_vision_reads_tool_output():
    data = {"is_sheet_music": True, "upside_down": False, "titles": ["Blue Bossa"],
            "chord_symbols": [{"measure": 1, "symbols": ["Cm7"]}], "photo_issues": []}
    fake = FakeClient(converse=tool_reply("record_reading", data))
    r = run(ConverseLLM(S, fake).vision(b"jpeg"))
    assert r.titles == ["Blue Bossa"] and r.chord_symbols[0].symbols == ["Cm7"]
    assert fake.calls[0]["messages"][0]["content"][0]["image"]["format"] == "jpeg"


def test_vision_accepts_json_in_text():
    reply = {"output": {"message": {"content": [{"text": 'Here: {"is_sheet_music": false, "upside_down": false, '
                                                          '"titles": [], "chord_symbols": [], "photo_issues": ["blurry"]}'}]}}}
    r = run(ConverseLLM(S, FakeClient(converse=reply)).vision(b"jpeg"))
    assert r.is_sheet_music is False and r.photo_issues == ["blurry"]


def test_vision_bad_output_is_an_error():
    fake = FakeClient(converse=tool_reply("record_reading", {"titles": "oops"}))
    with pytest.raises(Exception) as exc:
        run(ConverseLLM(S, fake).vision(b"jpeg"))
    assert exc.value.code == ErrorCode.MODEL_UNAVAILABLE


def test_guard_verdict_and_fail_closed():
    fake = FakeClient(converse=tool_reply("record_verdict", {"on_topic": False, "reason": "coding"}))
    assert run(ConverseLLM(S, fake).guard("write python")).on_topic is False
    denied = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "Converse")
    with pytest.raises(AppError):  # a broken checker stops the chat; it never waves a message through
        run(ConverseLLM(S, FakeClient(error=denied)).guard("hi"))


def test_error_mapping():
    def ce(code, msg=""):
        return ClientError({"Error": {"Code": code, "Message": msg}}, "Converse")
    assert map_converse_error(ce("AccessDeniedException")).code == ErrorCode.LLM_AUTH
    assert map_converse_error(ce("ThrottlingException")).code == ErrorCode.MODEL_THROTTLED
    assert map_converse_error(ce("ResourceNotFoundException")).code == ErrorCode.MODEL_UNAVAILABLE


def test_chat_streams_text_and_runs_play_tool():
    round1 = [
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Here's bar 2. "}}},
        {"contentBlockStart": {"contentBlockIndex": 1, "start": {"toolUse": {"toolUseId": "p1", "name": "play_measures"}}}},
        {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"toolUse": {"input": '{"first": 2,'}}}},
        {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"toolUse": {"input": ' "last": 2}'}}}},
        {"messageStop": {"stopReason": "tool_use"}},
        {"metadata": {"usage": {"inputTokens": 100, "outputTokens": 20}}},
    ]
    round2 = [{"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Listen for the leap."}}},
              {"messageStop": {"stopReason": "end_turn"}}]
    fake = FakeClient(streams=[round1, round2])

    async def collect():
        return [e async for e in ConverseLLM(S, fake).chat(ANALYSIS, [], "play bar 2")]
    events = run(collect())
    assert ("play", 2, 2) in events
    assert "".join(e[1] for e in events if e[0] == "text") == "Here's bar 2. Listen for the leap."
    followup = fake.calls[1]["messages"]
    assert followup[-2]["content"][1]["toolUse"]["input"] == {"first": 2, "last": 2}
    assert followup[-1]["content"][0]["toolResult"]["status"] == "success"
