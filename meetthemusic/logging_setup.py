"""Structured JSON logs with a request_id on every line.

Each log line is one JSON object, so CloudWatch Logs Insights can query fields directly.
Use `log_event("stage_name", key=value, ...)` for pipeline events.
"""
from __future__ import annotations

import contextvars
import json
import logging
import logging.handlers
import sys
import time
from contextlib import contextmanager
from pathlib import Path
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


LOG_FILE = "meetthemusic.jsonl"


def configure_logging(level: str = "INFO", log_dir: str = "") -> None:
    """Logs go to the screen, and with `log_dir` to a file there too (10 MB, five old ones kept), so past runs can be looked up."""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    problem = None
    if log_dir:
        try:
            Path(log_dir).mkdir(parents=True, exist_ok=True)
            handlers.append(logging.handlers.RotatingFileHandler(Path(log_dir) / LOG_FILE, maxBytes=10_000_000, backupCount=5, encoding="utf-8"))
        except OSError as exc:  # a read-only disk must not stop the app
            problem = str(exc)
    for handler in handlers:
        handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = handlers
    root.setLevel(level)
    # Keep third-party noise down; our own logger carries the useful detail.
    for noisy in ("httpx", "httpx2", "anthropic", "uvicorn.access", "music21"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if problem:
        log_event("log_file_off", logging.WARNING, error=problem)


def log_event(event: str, level: int = logging.INFO, **fields: Any) -> None:
    # Python's logging refuses a field with one of its own names ("message", "name"...): it gets a "_" so a log line never stops the app.
    logger.log(level, event, extra={"event": event, **{f"{k}_" if k in _RESERVED else k: v for k, v in fields.items()}})


def why(exc: BaseException) -> dict[str, str]:
    """What went wrong, for the log only: the app's own message, and the error underneath it (a timeout, a dropped connection, a status code)."""
    cause = exc.__cause__ or exc.__context__
    return {"error": str(exc)[:300], **({"cause": f"{type(cause).__name__}: {cause}"[:300]} if cause else {})}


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
            **why(exc),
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
