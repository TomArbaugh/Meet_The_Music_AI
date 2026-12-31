"""Traces for Phoenix, on this computer only (deploy/phoenix/record.sh): each photo, recheck, edit or chat message becomes one trace, with every Claude call inside it.

Off unless MT_PHOENIX_URL is set, which production refuses. Photos are never sent: they are taken out here, before anything leaves the app.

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
from typing import Any, Iterator

from .config import Settings
from .logging_setup import log_event

SEND_S = 2.0
REST_S = 60.0
TRACED = {"/api/analyze": "read photo", "/api/recheck": "check reading again", "/api/edit": "edit song", "/api/chat": "chat"}
_PHOTO = re.compile(r"[A-Za-z0-9+/]{1000,}={0,2}")  # base64: no word, chord or bar is this long

_provider: Any = None
_tracer: Any = None
_rest_until = 0.0


def without_photos(value: Any) -> Any:
    return _PHOTO.sub("[photo]", value) if isinstance(value, str) else value


def start(settings: Settings, exporter: Any = None) -> bool:
    """Turn tracing on, if a Phoenix address is set. A problem here is logged and never stops the app."""
    global _provider, _tracer
    if not settings.phoenix_url or _provider is not None:
        return _provider is not None
    try:
        from openinference.instrumentation import TraceConfig
        from openinference.instrumentation.anthropic import AnthropicInstrumentor
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        class NoPhotos(TraceConfig):
            # hide_input_images covers the picture's own field, but the raw request is recorded too, picture and all.
            def mask(self, key, value, **kwargs):
                return without_photos(super().mask(key, value, **kwargs))

        if exporter is None:
            exporter = OTLPSpanExporter(endpoint=settings.phoenix_url.rstrip("/") + "/v1/traces", timeout=SEND_S)
        provider = TracerProvider(resource=Resource.create({"service.name": "meetthemusic", "openinference.project.name": settings.phoenix_project}))
        provider.add_span_processor(BatchSpanProcessor(exporter))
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
    if _tracer is None:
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
    """One trace per request in TRACED, streamed answers included."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        name = TRACED.get(scope.get("path", "")) if scope["type"] == "http" and scope.get("method") == "POST" else None
        if _tracer is None or name is None:
            return await self.app(scope, receive, send)
        from opentelemetry import context, trace
        from opentelemetry.trace import Status, StatusCode

        span = _tracer.start_span(name, attributes={"openinference.span.kind": "CHAIN"})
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
                await _send_now()
            await send(message)

        try:
            await self.app(scope, receive, traced_send)
        finally:
            if span.is_recording():  # the visitor left before the end; this goes out with the next trace
                span.end()
            context.detach(token)
