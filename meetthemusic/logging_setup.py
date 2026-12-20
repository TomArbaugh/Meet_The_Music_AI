"""Structured JSON logs with a request_id on every line.

Each log line is one JSON object, so CloudWatch Logs Insights can query fields directly.
Use `log_event("stage_name", key=value, ...)` for pipeline events.
"""
from __future__ import annotations

import contextvars
import json
import logging
import sys
import time
from contextlib import contextmanager
from typing import Any, Iterator

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)

logger = logging.getLogger("meetthemusic")

_RESERVED = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Keep third-party noise down; our own logger carries the useful detail.
    for noisy in ("httpx", "httpx2", "anthropic", "uvicorn.access", "music21"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log_event(event: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, event, extra={"event": event, **fields})


@contextmanager
def timed(stage: str, **fields: Any) -> Iterator[dict[str, Any]]:
    """Log a pipeline stage's duration and outcome. Add result fields to the yielded dict."""
    start = time.perf_counter()
    extra: dict[str, Any] = {}
    try:
        yield extra
    except Exception as exc:
        log_event(
            stage,
            logging.WARNING,
            stage=stage,
            outcome="error",
            error_type=type(exc).__name__,
            duration_ms=round((time.perf_counter() - start) * 1000),
            **fields,
            **extra,
        )
        raise
    log_event(
        stage,
        stage=stage,
        outcome="ok",
        duration_ms=round((time.perf_counter() - start) * 1000),
        **fields,
        **extra,
    )
