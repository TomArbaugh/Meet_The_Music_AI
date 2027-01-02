"""Traces for Phoenix (meetthemusic/tracing.py): photos stay out, one trace per request, and a visitor never waits long for Phoenix."""
import asyncio
import base64
import json
import time

import anthropic
import httpx2
import pytest
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from meetthemusic import tracing
from meetthemusic.config import Settings

PHOTO = base64.standard_b64encode(bytes(range(256)) * 40).decode()


@pytest.fixture
def traced():
    """Tracing on, with what is sent kept in memory."""
    started = []

    def on(exporter):
        assert tracing.start(Settings(_env_file=None, phoenix_url="http://phoenix.test"), exporter)
        started.append(exporter)
        return exporter

    yield on
    from openinference.instrumentation.anthropic import AnthropicInstrumentor
    AnthropicInstrumentor().uninstrument()
    tracing._provider.shutdown()
    tracing._provider = tracing._tracer = None
    tracing._rest_until = 0.0


def answer(request):
    return httpx2.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "stop_reason": "end_turn", "stop_sequence": None,
                                     "content": [{"type": "text", "text": "F major"}], "usage": {"input_tokens": 5, "output_tokens": 2}})


async def ask_about_a_photo():
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as http:
        claude = anthropic.AsyncAnthropic(api_key="test", http_client=http)
        await claude.beta.messages.create(model="claude-haiku-5-5", max_tokens=10, messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": PHOTO}}, {"type": "text", "text": "Which key?"}]}])


async def call(app, path="/api/chat", method="POST"):
    sent = []

    async def send(message):
        sent.append((time.monotonic(), message))

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    await tracing.TraceRequests(app)({"type": "http", "method": method, "path": path, "headers": []}, receive, send)
    return sent


async def streamed(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"x-request-id", b"abc12345")]})
    await ask_about_a_photo()
    with tracing.step("note reader", "TOOL"):
        await send({"type": "http.response.body", "body": b"hello", "more_body": True})
    await send({"type": "http.response.body", "body": b"", "more_body": False})


def test_off_by_default():
    assert tracing.start(Settings(_env_file=None)) is False
    assert [m["type"] for _, m in asyncio.run(call(streamed))] == ["http.response.start", "http.response.body", "http.response.body"]


def test_one_trace_holds_the_claude_call_and_is_out_before_the_answer_closes(traced):
    kept, at_close = traced(InMemorySpanExporter()), []

    async def app(scope, receive, send):
        async def watched(message):
            await send(message)
        await streamed(scope, receive, watched)

    async def go():
        async def send(message):
            if message["type"] == "http.response.body" and not message["more_body"]:
                at_close.extend(kept.get_finished_spans())
        await tracing.TraceRequests(app)({"type": "http", "method": "POST", "path": "/api/chat", "headers": []}, None, send)

    asyncio.run(go())
    assert len(at_close) == 3  # everything had been sent when the answer closed
    root = next(s for s in at_close if s.parent is None)
    assert root.name == "chat" and root.attributes["request_id"] == "abc12345"
    assert all(s.context.trace_id == root.context.trace_id for s in at_close)


def test_photos_are_never_sent(traced):
    kept = traced(InMemorySpanExporter())
    asyncio.run(call(streamed))
    everything = json.dumps([[dict(s.attributes), [dict(e.attributes) for e in s.events]] for s in kept.get_finished_spans()], default=str)
    assert PHOTO[:200] not in everything and "Which key?" in everything and "F major" in everything


def test_other_requests_are_not_traced(traced):
    kept = traced(InMemorySpanExporter())
    asyncio.run(call(streamed, method="GET"))
    asyncio.run(call(streamed, path="/api/client-log"))
    assert not [s for s in kept.get_finished_spans() if s.name in tracing.TRACED.values()]


def test_a_phoenix_that_hangs_costs_one_visitor_two_seconds_and_the_next_none(traced, monkeypatch):
    class Hangs(SpanExporter):
        def export(self, spans):
            time.sleep(1.0)
            return SpanExportResult.FAILURE

        def force_flush(self, timeout_millis=0):
            return True

    monkeypatch.setattr(tracing, "SEND_S", 0.3)
    traced(Hangs())

    async def go():
        waits = []
        for _ in range(2):
            sent = await call(streamed)
            waits.append(sent[-1][0] - sent[-2][0])
        return waits

    first, second = asyncio.run(go())
    assert 0.2 < first < 0.8 and second < 0.1


def test_a_single_piece_answer_reaches_the_visitor_before_the_trace_is_sent(traced):
    traced(InMemorySpanExporter())

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"9")]})
        await send({"type": "http.response.body", "body": b"all of it"})

    sent = [m for _, m in asyncio.run(call(app))]
    assert sent[0]["headers"] == []  # with a length, the answer would count as complete before the trace is out
    assert [(m["body"], m.get("more_body", False)) for m in sent[1:]] == [(b"all of it", True), (b"", False)]


def test_production_never_sends_chats_to_phoenix_but_can_link_to_the_demo():
    good = dict(_env_file=None, env="production", signing_secret="s" * 40, visitor_max_songs=30, visitor_max_usd=0.5, budget_table="t")
    Settings(**good, observability_url="https://p.example")
    with pytest.raises(ValueError, match="MT_PHOENIX_URL"):
        Settings(**good, phoenix_url="https://p.example")
    with pytest.raises(ValueError, match="MT_OBSERVABILITY_URL"):
        Settings(**good, observability_url="http://p.example")


# ---- private copies: a visitor's chats go to their own Phoenix, and nobody else's are recorded

KEY_A, KEY_B = "a" * 43, "b" * 43


@pytest.fixture
def private():
    import httpx
    arrived = []

    def keeper(request):
        arrived.append((request.headers["x-phoenix-copy"], request.headers["authorization"], request.content))
        return httpx.Response(200)

    tracing.start_private(Settings(_env_file=None, private_phoenix_url="https://copies.test", private_phoenix_key="k" * 40), httpx.MockTransport(keeper))
    yield arrived
    from openinference.instrumentation.anthropic import AnthropicInstrumentor
    AnthropicInstrumentor().uninstrument()
    tracing._provider = tracing._tracer = tracing._private = tracing._settings = None
    tracing._rest_until = 0.0


async def call_with(key, path="/api/chat", app=streamed, chat=""):
    sent = []

    async def send(message):
        sent.append(message)
    await tracing.TraceRequests(app)({"type": "http", "method": "POST", "path": path, "headers": ([(b"x-phoenix-copy", key.encode())] if key else []) + ([(b"x-phoenix-chat", chat.encode())] if chat else [])}, None, send)
    return sent


def test_each_visitors_chat_goes_to_their_own_copy_only(private):
    async def both():
        await asyncio.gather(call_with(KEY_A), call_with(KEY_B))
    asyncio.run(both())
    assert sorted(k for k, _, _ in private) == [KEY_A, KEY_B] and all(a == "Bearer " + "k" * 40 for _, a, _ in private)
    for _, _, body in private:
        assert b"Which key?" in body and b"note reader" in body and PHOTO[:200].encode() not in body
    assert not tracing._private.waiting


def test_a_message_without_a_key_is_not_recorded(private):
    for key, path in (("", "/api/chat"), ("not a key", "/api/chat"), (KEY_A, "/api/analyze"), (KEY_A, "/api/recheck")):
        asyncio.run(call_with(key, path))
    assert private == [] and not tracing._private.waiting


def test_a_visitor_who_leaves_early_leaves_nothing_behind(private):
    async def leaves(scope, receive, send):
        await ask_about_a_photo()
        raise RuntimeError("gone")
    with pytest.raises(RuntimeError):
        asyncio.run(call_with(KEY_A, app=leaves))
    assert len(private) == 1 and not tracing._private.waiting


def test_production_needs_a_key_for_private_copies():
    good = dict(_env_file=None, env="production", signing_secret="s" * 40, visitor_max_songs=30, visitor_max_usd=0.5, budget_table="t", private_phoenix_url="https://p.example:8443")
    Settings(**good, private_phoenix_key="k" * 40)
    with pytest.raises(ValueError, match="MT_PRIVATE_PHOENIX_URL"):
        Settings(**good)


def test_a_chats_messages_are_kept_together(private):
    chat = "0b6c3f0e-1111-4222-8333-944444444444"
    asyncio.run(call_with(KEY_A, chat=chat))
    asyncio.run(call_with(KEY_A, chat="no good/../"))
    assert b"session.id" in private[0][2] and chat.encode() in private[0][2]
    assert b"session.id" not in private[1][2]


def test_a_keeper_that_does_not_answer_is_left_alone_for_a_while(private):
    import httpx
    asked = []

    def dead(request):
        asked.append(1)
        raise httpx.ConnectError("no")
    asyncio.run(call_with(KEY_A))
    tracing._private.transport = httpx.MockTransport(dead)
    for _ in range(3):
        assert asyncio.run(call_with(KEY_B))[-1]["more_body"] is False
    assert len(asked) == 1 and not tracing._private.waiting
