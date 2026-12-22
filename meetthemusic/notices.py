"""Warnings shown to the person are only a short type, such as "Poor reading quality". The detail goes to the log."""
from __future__ import annotations

from .logging_setup import log_event


def warn(warnings: list[str], kind: str, detail: str = "") -> None:
    """Add the warning's type to the list (once), and log what it was about."""
    if kind not in warnings:
        warnings.append(kind)
    log_event("warning", kind=kind, detail=detail[:400])
