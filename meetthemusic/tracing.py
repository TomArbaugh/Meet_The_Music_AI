"""Traces for Phoenix, in one of two ways.

On this computer (deploy/phoenix/record.sh): each photo, recheck, edit or chat message becomes one trace, with every Claude call inside it.

Off unless MT_PHOENIX_URL is set, which production refuses.

On the live site (MT_PRIVATE_PHOENIX_URL): chats and corrections only, from the first message. Each names its visitor by a key their browser made (COPY), and the
trace waits under that key at the keeper (deploy/phoenix/private/keeper.py) until they ask to see it, or is deleted there. CHAT says which chat it belongs to, so
Phoenix shows the messages together. Photos are never sent: they are taken out here, before anything leaves the app.

So that a trace isn't lost if the app stops right after an answer, TraceRequests holds back
the empty message that closes the answer until the trace is out. A streamed answer is all on the page by then; any other waits for the close.
The wait is at most SEND_S, and if Phoenix can't be reached in that time nobody waits for it again for REST_S.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

import httpx

from .config import Settings
from .logging_setup import log_event

SEND_S = 2.0
REST_S = 60.0
TRACED = {"/api/analyze": "read photo", "/api/recheck": "check reading again", "/api/edit": "edit song", "/api/chat": "chat"}
_PHOTO = re.compile(r"[A-Za-z0-9+/]{1000,}={0,2}")  # base64: no word, chord or bar is this long

_provider: Any = None
_tracer: Any = None
_rest_until = 0.0
COPY, CHAT = "x-phoenix-copy", "x-phoenix-chat"
PRIVATE = {"/api/edit": "edit song", "/api/chat": "chat"}
_private: "VisitorSpans | None" = None
_settings: Settings | None = None


def without_photos(value: Any) -> Any:
    return _PHOTO.sub("[photo]", value) if isinstance(value, str) else value


class VisitorSpans:
    """Keeps the steps of a visitor's message together until it is answered, then sends them to that visitor's copy. Steps of any other trace are dropped."""

    def __init__(self, url: str, key: str, transport: Any = None):
        self.url, self.key, self.transport = url.rstrip("/"), key, transport
        self.waiting: dict[int, list] = {}

    def on_start(self, span: Any, parent_context: Any = None) -> None: ...
    def _on_ending(self, span: Any) -> None: ...
    def shutdown(self) -> None: ...

    def force_flush(self, timeout_millis: int = 0) -> bool:
        return True

    def on_end(self, span: Any) -> None:
        if (steps := self.waiting.get(span.context.trace_id)) is not None:
            steps.append(span)

    async def send(self, trace_id: int, copy: str) -> None:
        from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
        steps = self.waiting.pop(trace_id, None)
        global _rest_until
        if not steps or time.monotonic() < _rest_until:
            return
        try:
            body = await asyncio.to_thread(lambda: encode_spans(steps).SerializeToString())
            async with httpx.AsyncClient(timeout=SEND_S, transport=self.transport) as http:
                sent = await asyncio.wait_for(http.post(f"{self.url}/v1/traces", content=body, headers={"authorization": f"Bearer {self.key}", COPY: copy}), SEND_S)
            if sent.status_code != 200:
                log_event("private_trace_not_sent", logging.WARNING, status=sent.status_code)
        except (httpx.HTTPError, TimeoutError) as exc:
            _rest_until = time.monotonic() + REST_S  # the next visitors don't wait for it
            log_event("private_trace_not_sent", logging.WARNING, error=type(exc).__name__, rest_s=REST_S)


def _header(scope: Any, name: str, shape: str) -> str | None:
    said = next((v.decode("latin-1") for k, v in scope.get("headers", []) if k.lower() == name.encode()), "")
    return said if re.fullmatch(shape, said) else None


def _copy_named(scope: Any) -> str | None:
    """The key this message's trace is kept under for its visitor."""
    if not (_settings and _settings.private_phoenix_url) or scope.get("path") not in PRIVATE:
        return None
    return _header(scope, COPY, r"[A-Za-z0-9_-]{43}")


_untraced: ContextVar[bool] = ContextVar("untraced", default=False)


def start_private(settings: Settings, transport: Any = None) -> None:
    """Get ready to trace visitors' chats. Nothing is loaded until the first message."""
    global _settings
    _settings = settings if settings.private_phoenix_url and not settings.phoenix_url else None
    if _settings and transport is not None:
        _load_private(transport)


def _load_private(transport: Any = None) -> bool:
    global _private
    if _private is None and _settings is not None:
        made = VisitorSpans(_settings.private_phoenix_url, _settings.private_phoenix_key, transport)
        if start(_settings, processor=made):
            _private = made
    return _private is not None


def start(settings: Settings, exporter: Any = None, processor: Any = None) -> bool:
    """Turn tracing on, if a Phoenix address is set. A problem here is logged and never stops the app."""
    global _provider, _tracer
    if not (settings.phoenix_url or processor) or _provider is not None:
        return _provider is not None
    try:
        from openinference.instrumentation import TraceConfig
        from openinference.instrumentation.anthropic import AnthropicInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        class NoPhotos(TraceConfig):
            # hide_input_images covers the picture's own field, but the raw request is recorded too, picture and all.
            def mask(self, key, value, **kwargs):
                return without_photos(super().mask(key, value, **kwargs))

        if exporter is None and processor is None:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            exporter = OTLPSpanExporter(endpoint=settings.phoenix_url.rstrip("/") + "/v1/traces", timeout=SEND_S)
        provider = TracerProvider(resource=Resource.create({"service.name": "meetthemusic", "openinference.project.name": settings.phoenix_project}))
        provider.add_span_processor(processor or BatchSpanProcessor(exporter))
        AnthropicInstrumentor().instrument(tracer_provider=provider, config=NoPhotos(hide_input_images=True))
        _provider, _tracer = provider, provider.get_tracer("meetthemusic")
    except Exception as exc:  # noqa: BLE001
        log_event("tracing_failed", logging.WARNING, error=str(exc)[:300])
        return False
    log_event("tracing_started", project=settings.phoenix_project)
    return True


@contextmanager
def step(name: str, kind: str = "CHAIN", **attributes: Any) -> Iterator[None]:
    """A step that isn't a Claude call, shown in the trace with how long it took."""
    if _tracer is None or _untraced.get():
        yield
        return
    with _tracer.start_as_current_span(name, attributes={"openinference.span.kind": kind, **attributes}):
        yield


def note(**attributes: str) -> None:
    """Add to the trace what was asked (`input`) or answered (`output`)."""
    if _tracer is None:
        return
    from opentelemetry import trace
    for name, value in attributes.items():
        trace.get_current_span().set_attribute(f"{name}.value", without_photos(value))


async def _send_now() -> None:
    """Send what is waiting, for at most SEND_S."""
    global _rest_until
    if time.monotonic() < _rest_until:
        return
    try:
        sent = await asyncio.wait_for(asyncio.to_thread(_provider.force_flush, int(SEND_S * 1000)), SEND_S)
    except TimeoutError:
        sent = False
    if not sent:
        _rest_until = time.monotonic() + REST_S
        log_event("traces_not_sent", logging.WARNING, rest_s=REST_S)


class TraceRequests:
    """One trace per request in TRACED, streamed answers included. With private copies, one per chat message that comes with a key."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        name = TRACED.get(scope.get("path", "")) if scope["type"] == "http" and scope.get("method") == "POST" else None
        copy = _copy_named(scope) if name else None
        if copy and not _load_private():
            copy = None
        if _private is not None and not copy:
            return await self._untraced(scope, receive, send)
        if _tracer is None or name is None:
            return await self.app(scope, receive, send)
        from opentelemetry import context, trace
        from opentelemetry.trace import Status, StatusCode

        chat = _header(scope, CHAT, r"[A-Za-z0-9-]{8,64}")
        span = _tracer.start_span(name, context=context.Context() if copy else None, attributes={"openinference.span.kind": "CHAIN", **({"session.id": chat} if chat else {})})
        trace_id = span.get_span_context().trace_id
        if copy:
            _private.waiting[trace_id] = []
        token = context.attach(trace.set_span_in_context(span))

        async def traced_send(message):
            if message["type"] == "http.response.start":
                status = message["status"]
                span.set_attribute("http.response.status_code", status)
                for key, value in message.get("headers", []):
                    if key.lower() == b"x-request-id":
                        span.set_attribute("request_id", value.decode("latin-1"))
                # An answer that says how long it is counts as complete at its last byte, before the trace is out. Without the length it ends at the close.
                message = {**message, "headers": [h for h in message.get("headers", []) if h[0].lower() != b"content-length"]}
                span.set_status(Status(StatusCode.ERROR if status >= 500 else StatusCode.OK))
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                span.end()
                if message.get("body"):  # give the visitor the answer first, and only its closing after the trace
                    await send({**message, "more_body": True})
                    message = {**message, "body": b""}
                await (_private.send(trace_id, copy) if copy else _send_now())
            await send(message)

        try:
            await self.app(scope, receive, traced_send)
        finally:
            if span.is_recording():  # the visitor left before the end; this goes out with the next trace
                span.end()
            if copy:  # empty unless the visitor left before the end
                await _private.send(trace_id, copy)
            context.detach(token)

    async def _untraced(self, scope, receive, send):
        """A message without a key: nothing is recorded, not even in memory."""
        from opentelemetry import context
        from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
        token, mark = context.attach(context.set_value(_SUPPRESS_INSTRUMENTATION_KEY, True)), _untraced.set(True)
        try:
            await self.app(scope, receive, send)
        finally:
            _untraced.reset(mark)
            context.detach(token)
