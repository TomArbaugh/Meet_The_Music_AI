"""Ollama (local model) provider against a fake HTTP server (no Ollama needed)."""
import asyncio
import json

import httpx
import pytest

from meetthemusic.analysis import analyze
from meetthemusic.config import Settings
from meetthemusic.errors import AppError, ErrorCode
from meetthemusic.local import OllamaLLM
from tests.helpers import scale_musicxml

S = Settings(llm_provider="ollama", ollama_vision_model="vision-model")
ANALYSIS = analyze(scale_musicxml(), [], [], 0)[0]


def make(handler):
    client = httpx.AsyncClient(base_url="http://ollama.test", transport=httpx.MockTransport(handler))
    return OllamaLLM(S, client)


def ndjson(*chunks):
    return httpx.Response(200, content="\n".join(json.dumps(c) for c in chunks).encode())


def run(coro):
    return asyncio.run(coro)


def test_guard_sends_schema_and_reads_verdict():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"on_topic": false, "reason": "coding"}'}, "eval_count": 5})
    assert run(make(handler).guard("write python")).on_topic is False
    assert seen["stream"] is False and seen["format"]["properties"]["on_topic"]
    assert seen["options"]["num_ctx"] == S.ollama_num_ctx


def test_guard_fails_closed_when_ollama_is_down_or_garbled():
    def down(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(AppError):
        run(make(down).guard("hi"))
    # an answer that isn't a verdict is treated as off topic, not waved through
    assert run(make(lambda r: httpx.Response(200, json={"message": {"content": "not json"}})).guard("hi")).on_topic is False


def test_vision_sends_image_and_parses_reading():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        reading = {"is_sheet_music": True, "upside_down": False, "titles": ["Blue Bossa"],
                   "chord_symbols": [{"measure": 1, "symbols": ["Cm7"]}], "photo_issues": []}
        return httpx.Response(200, json={"message": {"content": json.dumps(reading)}})
    r = run(make(handler).vision(b"jpegbytes"))
    assert r.titles == ["Blue Bossa"] and seen["model"] == "vision-model"
    assert seen["messages"][0]["images"] == ["anBlZ2J5dGVz"]


def test_vision_without_a_model_explains_itself():
    llm = OllamaLLM(Settings(llm_provider="ollama"), httpx.AsyncClient(base_url="http://x"))
    assert llm.supports_vision is False
    with pytest.raises(Exception) as exc:
        run(llm.vision(b"x"))
    assert exc.value.code == ErrorCode.MODEL_UNAVAILABLE


def test_missing_model_and_connection_errors_are_friendly():
    def not_found(request):
        return httpx.Response(404, json={"error": "model not found"})
    with pytest.raises(Exception) as exc:
        run(make(not_found).vision(b"x"))
    assert "ollama pull vision-model" in exc.value.message

    def down(request):
        raise httpx.ConnectError("refused")

    async def drain():
        async for _ in make(down).chat(ANALYSIS, [], "hi"):
            pass
    with pytest.raises(Exception) as exc2:
        run(drain())
    assert "Is it running" in exc2.value.message


def test_chat_streams_text_and_runs_the_play_tool():
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return ndjson(
                {"message": {"role": "assistant", "content": "Listen to bar 2. "}, "done": False},
                {"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "play_measures", "arguments": {"first": 2, "last": 2}}}]}, "done": False},
                {"done": True, "done_reason": "stop", "prompt_eval_count": 50, "eval_count": 9},
            )
        return ndjson({"message": {"content": "Hear the leap?"}, "done": False}, {"done": True, "done_reason": "stop"})

    async def collect():
        noted = ANALYSIS.model_copy(update={"warnings": ["Extra bars left out"]})
        return [e async for e in make(handler).chat(noted, [], "play bar 2")]
    events = run(collect())
    assert "Extra bars" not in json.dumps(calls)  # notes about the reading are not for the chat
    assert ("play", 2, 2) in events
    assert "".join(e[1] for e in events if e[0] == "text") == "Listen to bar 2. Hear the leap?"
    tool_msg = calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "Now playing measure 2" in tool_msg["content"]
    assert calls[0]["tools"][0]["function"]["name"] == "play_measures"
    assert "<analysis>" in calls[0]["messages"][0]["content"]


def test_chat_rejects_out_of_range_play_requests():
    def handler(request):
        if len(json.loads(request.content)["messages"]) <= 2:
            return ndjson({"message": {"tool_calls": [{"function": {"name": "play_measures",
                          "arguments": {"first": 90, "last": 99}}}]}, "done": True, "done_reason": "stop"})
        return ndjson({"message": {"content": "That bar doesn't exist."}, "done": True, "done_reason": "stop"})

    async def collect():
        return [e async for e in make(handler).chat(ANALYSIS, [], "play bar 90")]
    assert not [e for e in run(collect()) if e[0] == "play"]
