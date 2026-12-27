"""HMAC signatures for analysis results.

The server is stateless: the browser keeps the analysis and sends it back with each chat
message. The signature proves it is the analysis the server produced, so a tampered copy
can't slip invented "facts" (or prompt-injection text) into the chat model's source of truth.
"""
from __future__ import annotations

import hashlib
import hmac
import json

from .analysis import Analysis


def _canonical(analysis: Analysis) -> bytes:
    data = analysis.model_dump(mode="json")
    if not data["lower_staves"]:
        del data["lower_staves"]  # songs saved before this field existed keep their signature
    if not data["turned_down"]:
        del data["turned_down"]
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def sign(analysis: Analysis, secret: str) -> str:
    return hmac.new(secret.encode(), _canonical(analysis), hashlib.sha256).hexdigest()


def verify(analysis: Analysis, signature: str, secret: str) -> bool:
    return hmac.compare_digest(sign(analysis, secret), signature)


def sign_music(musicxml: str, analysis_signature: str, secret: str) -> str:
    """Proves the music is the server's own, and belongs to that analysis: a double check starts from the copy the browser kept."""
    return hmac.new(secret.encode(), f"music:{analysis_signature}:".encode() + musicxml.encode(), hashlib.sha256).hexdigest()


def verify_music(musicxml: str, analysis_signature: str, signature: str, secret: str) -> bool:
    return hmac.compare_digest(sign_music(musicxml, analysis_signature, secret), signature)
