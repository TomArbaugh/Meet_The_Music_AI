"""One error type for the whole app; every failure leaves as the same JSON envelope.

    {"error": {"code": "...", "message": "...", "request_id": "...", "details": {...}}}
"""
from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    INVALID_REQUEST = "INVALID_REQUEST"
    INVALID_IMAGE = "INVALID_IMAGE"
    IMAGE_TOO_LARGE = "IMAGE_TOO_LARGE"
    IMAGE_TOO_SMALL = "IMAGE_TOO_SMALL"
    RETAKE_PHOTO = "RETAKE_PHOTO"
    NOT_SHEET_MUSIC = "NOT_SHEET_MUSIC"
    OMR_FAILED = "OMR_FAILED"
    CANNOT_READ = "CANNOT_READ"
    OMR_TIMEOUT = "OMR_TIMEOUT"
    ANALYSIS_FAILED = "ANALYSIS_FAILED"
    INVALID_SIGNATURE = "INVALID_SIGNATURE"
    OFF_TOPIC = "OFF_TOPIC"
    RATE_LIMITED = "RATE_LIMITED"
    FORBIDDEN = "FORBIDDEN"
    BUDGET_REACHED = "BUDGET_REACHED"
    VISITOR_LIMIT = "VISITOR_LIMIT"
    REQUEST_TOO_LARGE = "REQUEST_TOO_LARGE"
    LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"
    LLM_AUTH = "LLM_AUTH"
    MODEL_THROTTLED = "MODEL_THROTTLED"
    MODEL_REFUSAL = "MODEL_REFUSAL"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    FRESH_START = "FRESH_START"
    SLOW_SERVER = "SLOW_SERVER"
    INTERNAL = "INTERNAL"


_STATUS = {
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.INVALID_IMAGE: 400,
    ErrorCode.IMAGE_TOO_LARGE: 413,
    ErrorCode.IMAGE_TOO_SMALL: 400,
    ErrorCode.RETAKE_PHOTO: 422,
    ErrorCode.NOT_SHEET_MUSIC: 422,
    ErrorCode.OMR_FAILED: 422,
    ErrorCode.CANNOT_READ: 422,
    ErrorCode.OMR_TIMEOUT: 504,
    ErrorCode.ANALYSIS_FAILED: 422,
    ErrorCode.INVALID_SIGNATURE: 400,
    ErrorCode.OFF_TOPIC: 422,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.BUDGET_REACHED: 503,
    ErrorCode.VISITOR_LIMIT: 429,
    ErrorCode.REQUEST_TOO_LARGE: 413,
    ErrorCode.FRESH_START: 503,
    ErrorCode.SLOW_SERVER: 503,
    ErrorCode.LLM_NOT_CONFIGURED: 503,
    ErrorCode.LLM_AUTH: 503,
    ErrorCode.MODEL_THROTTLED: 429,
    ErrorCode.MODEL_REFUSAL: 422,
    ErrorCode.MODEL_UNAVAILABLE: 502,
    ErrorCode.INTERNAL: 500,
}


INTERNAL_DETAILS = {"detail", "aws_code", "error_type", "category"}


class AppError(Exception):
    def __init__(self, code: ErrorCode, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.extra: dict[str, Any] = {}  # goes to the browser next to the error, and not to the log

    @property
    def status(self) -> int:
        return _STATUS[self.code]

    def to_dict(self, request_id: str | None, public: bool = False) -> dict[str, Any]:
        """`public`: for people outside this machine. Internal detail (provider error text, AWS codes) is left out;
        it stays in the logs."""
        body: dict[str, Any] = {"code": self.code.value, "message": self.message, "request_id": request_id}
        details = {k: v for k, v in self.details.items() if k not in INTERNAL_DETAILS} if public else self.details
        if details:
            body["details"] = details
        return {"error": body, **self.extra}
