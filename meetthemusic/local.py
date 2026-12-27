"""A model running on this computer through Ollama, behind the same interface as llm.LLM.

Nothing leaves your machine. Ollama's native chat API gives us everything the app needs:
JSON-schema structured output (`format`), tool calls, images, and streaming.

Vision needs an image-capable model (set MT_OLLAMA_VISION_MODEL); without one the app skips
chord-symbol reading and says so. Chat, the topic check and the play tool work with any
chat model that supports tools.
"""
from __future__ import annotations

import base64
import json
import logging
import time
from typing import Any, AsyncIterator

import httpx
from pydantic import BaseModel, ValidationError

from .analysis import Analysis
from .config import Settings
from .errors import AppError, ErrorCode
from .edits import EditPlan
from .llm import CHAT_TOOLS, MAX_TOOL_ROUNDS, ChatEvent, ChatTurn, ToolTurn, TopicVerdict, VisionReading, answered, between_rounds
from .logging_setup import log_event
from .prompts import CHAT_SYSTEM, GUARD_SYSTEM, VISION_PROMPT, guard_input

NAME = "The local model"


def map_ollama_error(exc: Exception, settings: Settings, model: str = "") -> AppError:
    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, httpx.ConnectError):
        return AppError(ErrorCode.MODEL_UNAVAILABLE,
                        f"Can't reach Ollama at {settings.ollama_url}. Is it running? (`ollama serve`)")
    if isinstance(exc, httpx.TimeoutException):
        return AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} took too long to answer. Try a smaller model or retry.")
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 404:
            return AppError(ErrorCode.MODEL_UNAVAILABLE, f"The model '{model}' isn't installed. Run: ollama pull {model}")
        if code == 400:
            return AppError(ErrorCode.INTERNAL, f"The request to {NAME.lower()} was rejected.", {"status": code})
        return AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} returned an error ({code}). Please retry.")
    return AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} couldn't be reached.", {"error_type": type(exc).__name__})


def _chat_tools() -> list[dict[str, Any]]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}} for t in CHAT_TOOLS]


class OllamaLLM:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.client = client or httpx.AsyncClient(
            base_url=settings.ollama_url,
            timeout=httpx.Timeout(settings.llm_timeout_s * 2, connect=5.0),
        )

    @property
    def supports_vision(self) -> bool:
        return bool(self.s.ollama_vision_model)

    def _options(self, max_tokens: int) -> dict[str, Any]:
        return {"num_ctx": self.s.ollama_num_ctx, "num_predict": max_tokens, "temperature": 0.3}

    def _log_usage(self, call: str, model: str, data: dict[str, Any], started: float) -> None:
        log_event("llm_call", call=call, model=model, provider="ollama",
                  stop_reason=data.get("done_reason"),
                  input_tokens=data.get("prompt_eval_count"), output_tokens=data.get("eval_count"),
                  duration_ms=round((time.perf_counter() - started) * 1000))

    async def _structured(self, call: str, model: str, system: str | None, user: dict[str, Any],
                          schema: type[BaseModel], max_tokens: int) -> BaseModel | None:
        messages = ([{"role": "system", "content": system}] if system else []) + [user]
        body = {"model": model, "messages": messages, "stream": False, "format": schema.model_json_schema(),
                "options": {**self._options(max_tokens), "temperature": 0}}
        started = time.perf_counter()
        response = await self.client.post("/api/chat", json=body)
        response.raise_for_status()
        data = response.json()
        self._log_usage(call, model, data, started)
        try:
            return schema.model_validate_json(data.get("message", {}).get("content", ""))
        except ValidationError as exc:
            log_event("llm_output_invalid", logging.WARNING, call=call, errors=exc.error_count())
            return None

    async def vision(self, jpeg: bytes) -> VisionReading:
        model = self.s.ollama_vision_model
        if not model:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "No local model that can see images is set up (MT_OLLAMA_VISION_MODEL).")
        user = {"role": "user", "content": VISION_PROMPT, "images": [base64.b64encode(jpeg).decode("ascii")]}
        try:
            result = await self._structured("vision", model, None, user, VisionReading, 4000)
        except Exception as exc:  # noqa: BLE001
            raise map_ollama_error(exc, self.s, model) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME}'s reading of the photo was incomplete.")
        return result  # type: ignore[return-value]

    async def guard(self, text: str, history: list | None = None) -> TopicVerdict:
        """On-topic check. Fails closed: if the classifier itself errors, the chat stops with that error and nothing reaches the chat model."""
        model = self.s.ollama_guard_model or self.s.ollama_chat_model
        user = {"role": "user", "content": guard_input(text, history)}
        try:
            result = await self._structured("guard", model, GUARD_SYSTEM, user, TopicVerdict, 300)
        except Exception as exc:  # noqa: BLE001
            err = map_ollama_error(exc, self.s, model)
            log_event("guard_unavailable", logging.WARNING, code=err.code.value)
            raise err from exc  # never let a message through unchecked
        if result is None:
            return TopicVerdict(on_topic=False, reason="classifier gave no verdict")
        return result  # type: ignore[return-value]

    async def edits(self, request: str) -> EditPlan:
        """What the person asked to have changed in the reading (edits.py)."""
        model = self.s.ollama_chat_model
        try:
            result = await self._structured("edits", model, EDIT_SYSTEM, {"role": "user", "content": request}, EditPlan, 3000)
        except Exception as exc:  # noqa: BLE001
            raise map_ollama_error(exc, self.s, model) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "The model couldn't work out the change.")
        return result  # type: ignore[return-value]

    async def chat(self, analysis: Analysis, history: list[ChatTurn], message: str, library: str = "",
                   may_play: tuple[str, ...] = ("play_measures", "open_soggy_notes")) -> AsyncIterator[ChatEvent]:
        """Stream a reply with the same tool loop as llm.LLM.chat."""
        model = self.s.ollama_chat_model
        context = json.dumps(analysis.model_dump(mode="json", exclude_none=True), indent=1)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": f"{CHAT_SYSTEM}\n\n<analysis>\n{context}\n</analysis>" + (f"\n\n{library}" if library else "")},
            *({"role": t.role, "content": t.content} for t in history),
            {"role": "user", "content": message},
        ]
        turn = ToolTurn(analysis, may_play)
        for _round in range(MAX_TOOL_ROUNDS):
            body = {"model": model, "messages": messages, "stream": True, "tools": _chat_tools(),
                    "options": self._options(self.s.ollama_max_tokens)}
            started = time.perf_counter()
            text_parts: list[str] = []
            calls: list[dict[str, Any]] = []
            final: dict[str, Any] = {}
            try:
                async with self.client.stream("POST", "/api/chat", json=body) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.strip():
                            continue
                        chunk = json.loads(line)
                        if chunk.get("error"):
                            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} reported an error: {str(chunk['error'])[:200]}")
                        msg = chunk.get("message") or {}
                        if msg.get("content"):
                            text_parts.append(msg["content"])
                            yield ("text", msg["content"])
                        calls.extend(msg.get("tool_calls") or [])
                        if chunk.get("done"):
                            final = chunk
            except json.JSONDecodeError as exc:
                raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME}'s reply came back garbled. Please retry.") from exc
            except Exception as exc:  # noqa: BLE001
                raise map_ollama_error(exc, self.s, model) from exc
            self._log_usage("chat", model, final, started)
            if final.get("done_reason") == "length":
                yield ("cut_off",)
                return
            if not calls:
                return

            messages.append({"role": "assistant", "content": "".join(text_parts), "tool_calls": calls})
            all_ok = True
            for call in calls:
                fn = call.get("function") or {}
                name, args = fn.get("name"), fn.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = None
                ok, text, event = turn.run(name, args)
                all_ok = all_ok and ok
                if event:
                    yield event
                messages.append({"role": "tool", "tool_name": name, "content": text})
            if answered("".join(text_parts), all_ok, may_play):
                return
            if gap := between_rounds("".join(text_parts)):
                yield ("text", gap)
        yield ("text", "\n\n*(Stopped after several playback requests.)*")
