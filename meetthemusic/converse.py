"""Non-Claude models on Amazon Bedrock (default: Z.AI GLM 5.4) through the Converse API.

Same interface as llm.LLM: vision(), guard(), chat(). Structured outputs are done with a
forced tool call whose input schema is the Pydantic model; the input is validated before use.
boto3 is synchronous, so calls run in a worker thread; streaming events cross back through
an asyncio queue.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from typing import Any, AsyncIterator

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from pydantic import BaseModel, ValidationError

from .analysis import Analysis
from .budget import shared_budget
from .config import Settings
from .errors import AppError, ErrorCode
from .logging_setup import log_event
from .edits import EditPlan
from .llm import CHAT_TOOLS, MAX_TOOL_ROUNDS, ChatEvent, ChatTurn, FirstKey, FirstSong, LineStart, LineStarts, RowSigns, RowsSigns, Orientation, ToolTurn, TopicVerdict, VisionReading, answered, between_rounds
from .prompts import CHAT_SYSTEM, EDIT_SYSTEM, GUARD_SYSTEM, FIRST_KEY_PROMPT, FIRST_SONG_PROMPT, LINE_STARTS_PROMPT, ROW_SIGNS_PROMPT, ORIENTATION_PROMPT, VISION_PROMPT, guard_input

NAME = "The AI model"


def map_converse_error(exc: Exception) -> AppError:
    """Turn boto3 exceptions into app errors, most specific first."""
    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, NoCredentialsError):
        return AppError(ErrorCode.LLM_AUTH, "AWS credentials are missing. Run `aws login` on the server.")
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        msg = exc.response.get("Error", {}).get("Message", "")
        if code in ("AccessDeniedException", "UnrecognizedClientException", "ExpiredTokenException"):
            return AppError(ErrorCode.LLM_AUTH, "AWS rejected the credentials or model access. Check `aws login` and Bedrock model access.", {"aws_code": code})
        if code in ("ThrottlingException", "ServiceQuotaExceededException", "TooManyRequestsException"):
            return AppError(ErrorCode.MODEL_THROTTLED, f"{NAME} is busy right now. Please try again in a moment.")
        if code in ("ResourceNotFoundException",) or "model" in msg.lower() and code == "ValidationException":
            return AppError(ErrorCode.MODEL_UNAVAILABLE, "The configured model isn't available to this account or region.", {"aws_code": code, "detail": msg[:300]})
        if code == "ValidationException":
            return AppError(ErrorCode.INTERNAL, f"The request to {NAME.lower()} was rejected.", {"detail": msg[:300]})
        return AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} returned an error ({code}). Please retry.")
    if isinstance(exc, BotoCoreError):
        return AppError(ErrorCode.MODEL_UNAVAILABLE, f"Couldn't reach {NAME.lower()}. Please retry.", {"error_type": type(exc).__name__})
    return AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} couldn't be reached.", {"error_type": type(exc).__name__})


def _schema_tool(name: str, description: str, model: type[BaseModel]) -> dict[str, Any]:
    return {"toolSpec": {"name": name, "description": description, "inputSchema": {"json": model.model_json_schema()}}}


def _chat_tools() -> list[dict[str, Any]]:
    return [{"toolSpec": {"name": t["name"], "description": t["description"], "inputSchema": {"json": t["input_schema"]}}} for t in CHAT_TOOLS]


def _first_json_object(text: str) -> Any:
    """Fallback when a model answers in text instead of calling the tool."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


class ConverseLLM:
    def __init__(self, settings: Settings, client: Any = None):
        self.s = settings
        self.budget = shared_budget(settings)
        # Credentials: the standard AWS chain (`aws login`, env vars, ~/.aws profile, or the Lambda role).
        self.client = client or boto3.client(
            "bedrock-runtime",
            region_name=settings.aws_region,
            config=Config(read_timeout=settings.llm_timeout_s, connect_timeout=10,
                          retries={"max_attempts": 3, "mode": "adaptive"}),
        )

    def _log_usage(self, call: str, model: str, response: dict[str, Any], started: float) -> None:
        usage = response.get("usage") or {}
        self.budget.record_counts(int(usage.get("inputTokens") or 0), int(usage.get("outputTokens") or 0),
                                  int(usage.get("cacheReadInputTokens") or 0), int(usage.get("cacheWriteInputTokens") or 0))
        log_event(
            "llm_call",
            call=call,
            model=model,
            stop_reason=response.get("stopReason"),
            input_tokens=usage.get("inputTokens"),
            output_tokens=usage.get("outputTokens"),
            cache_read_tokens=usage.get("cacheReadInputTokens"),
            provider_request_id=(response.get("ResponseMetadata") or {}).get("RequestId"),
            duration_ms=round((time.perf_counter() - started) * 1000),
        )

    async def _structured(self, call: str, model: str, system: str | None, content: list[dict[str, Any]],
                          schema: type[BaseModel], tool_name: str, max_tokens: int) -> BaseModel | None:
        """One forced tool call; returns the validated model, or None if the output was unusable."""
        kwargs: dict[str, Any] = {
            "modelId": model,
            "messages": [{"role": "user", "content": content}],
            "inferenceConfig": {"maxTokens": max_tokens},
            "toolConfig": {"tools": [_schema_tool(tool_name, f"Record the {tool_name.replace('_', ' ')}.", schema)],
                           "toolChoice": {"tool": {"name": tool_name}}},
        }
        if system:
            kwargs["system"] = [{"text": system}]
        started = time.perf_counter()
        try:
            response = await asyncio.to_thread(self.client.converse, **kwargs)
        except ClientError as exc:
            # Some models reject a forced tool choice; retry letting the model choose.
            if "toolChoice" in str(exc) or "tool_choice" in str(exc):
                kwargs["toolConfig"]["toolChoice"] = {"any": {}}
                response = await asyncio.to_thread(self.client.converse, **kwargs)
            else:
                raise
        self._log_usage(call, model, response, started)
        raw: Any = None
        for block in response.get("output", {}).get("message", {}).get("content", []):
            if "toolUse" in block and block["toolUse"].get("name") == tool_name:
                raw = block["toolUse"].get("input")
                break
            if "text" in block and raw is None:
                raw = _first_json_object(block["text"])
        if raw is None:
            return None
        try:
            return schema.model_validate(raw)
        except ValidationError as exc:
            log_event("llm_output_invalid", logging.WARNING, call=call, errors=exc.error_count())
            return None

    async def upside_down(self, jpeg: bytes) -> bool:
        """A quick look at a small copy of the page, before the full reading: is it upside down?"""
        self.budget.check()
        content = [{"image": {"format": "jpeg", "source": {"bytes": jpeg}}}, {"text": ORIENTATION_PROMPT}]
        try:
            result = await self._structured("orientation", self.s.converse_vision_model, None, content, Orientation, "record_orientation", 1000)
        except Exception as exc:  # noqa: BLE001
            raise map_converse_error(exc) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} couldn't tell which way up the photo is.")
        return result.upside_down  # type: ignore[attr-defined]

    async def first_key(self, jpeg: bytes) -> int:
        """Only the key signature at the start of the page (sharps, flats as negative)."""
        self.budget.check()
        content = [{"image": {"format": "jpeg", "source": {"bytes": jpeg}}}, {"text": FIRST_KEY_PROMPT}]
        try:
            result = await self._structured("first_key", self.s.converse_vision_model, None, content, FirstKey, "record_key", 1000)
        except Exception as exc:  # noqa: BLE001
            raise map_converse_error(exc) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} couldn't tell which key signature is printed.")
        return result.sharps - result.flats  # type: ignore[attr-defined]

    async def first_song(self, jpeg: bytes) -> FirstSong:
        """The numbered picture of the page: on which line a second song starts, if any."""
        self.budget.check()
        content = [{"image": {"format": "jpeg", "source": {"bytes": jpeg}}}, {"text": FIRST_SONG_PROMPT}]
        try:
            result = await self._structured("first_song", self.s.converse_vision_model, None, content, FirstSong, "record_song", 1000)
        except Exception as exc:  # noqa: BLE001
            raise map_converse_error(exc) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} couldn't tell whether the page holds more than one song.")
        return result  # type: ignore[return-value]

    async def line_starts(self, jpegs: list[bytes]) -> list[LineStart]:
        """The clef, key and time signature printed at the start of every line (a double check)."""
        self.budget.check()
        content = [*({"image": {"format": "jpeg", "source": {"bytes": j}}} for j in jpegs), {"text": LINE_STARTS_PROMPT}]
        try:
            result = await self._structured("line_starts", self.s.converse_vision_model, None, content, LineStarts, "record_lines", 4000)
        except Exception as exc:  # noqa: BLE001
            raise map_converse_error(exc) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} couldn't read the beginnings of the lines.")
        return result.lines  # type: ignore[attr-defined]

    async def row_signs(self, jpegs: list[bytes], staves: int) -> list[RowSigns]:
        """The key and time signatures printed on these lines of music, one picture each."""
        self.budget.check()
        text = ROW_SIGNS_PROMPT % {"staves": "one staff" if staves == 1 else f"{staves} staves"}
        try:
            result = await self._structured("row_signs", self.s.converse_vision_model, None,
                                            [*({"image": {"format": "jpeg", "source": {"bytes": j}}} for j in jpegs), {"text": text}], RowsSigns, "record_signs", 4000)
        except Exception as exc:  # noqa: BLE001
            raise map_converse_error(exc) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} couldn't read the signs on the lines.")
        return result.rows  # type: ignore[attr-defined]

    async def vision(self, jpeg: bytes) -> VisionReading:
        self.budget.check()
        model = self.s.converse_vision_model
        content = [{"image": {"format": "jpeg", "source": {"bytes": jpeg}}}, {"text": VISION_PROMPT}]
        try:
            result = await self._structured("vision", model, None, content, VisionReading, "record_reading", 8000)
        except Exception as exc:  # noqa: BLE001
            raise map_converse_error(exc) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME}'s reading of the photo was incomplete.")
        return result  # type: ignore[return-value]

    async def guard(self, text: str, history: list | None = None) -> TopicVerdict:
        """On-topic check. Fails closed: if the classifier itself errors, the chat stops with that error and nothing reaches the chat model."""
        self.budget.check()
        model = self.s.converse_guard_model
        try:
            result = await self._structured("guard", model, GUARD_SYSTEM, [{"text": guard_input(text, history)}],
                                            TopicVerdict, "record_verdict", 1024)
        except Exception as exc:  # noqa: BLE001
            err = map_converse_error(exc)
            log_event("guard_unavailable", logging.WARNING, code=err.code.value)
            raise err from exc  # never let a message through unchecked
        if result is None:
            # The classifier failing to judge is treated like a decline: off topic.
            return TopicVerdict(on_topic=False, reason="classifier gave no verdict")
        return result  # type: ignore[return-value]

    async def edits(self, request: str) -> EditPlan:
        """What the person asked to have changed in the reading (edits.py)."""
        self.budget.check()
        try:
            result = await self._structured("edits", self.s.converse_chat_model, EDIT_SYSTEM, [{"text": request}], EditPlan, "record_edits", 4000)
        except Exception as exc:  # noqa: BLE001
            raise map_converse_error(exc) from exc
        if result is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, f"{NAME} couldn't work out the change.")
        return result  # type: ignore[return-value]

    def _stream_worker(self, kwargs: dict[str, Any], loop: asyncio.AbstractEventLoop,
                       queue: asyncio.Queue, cancelled: threading.Event) -> None:
        def put(item: Any) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, item)
        try:
            response = self.client.converse_stream(**kwargs)
            for event in response["stream"]:
                if cancelled.is_set():
                    break
                put(("event", event))
            put(("end", None))
        except Exception as exc:  # noqa: BLE001
            put(("error", exc))

    async def chat(self, analysis: Analysis, history: list[ChatTurn], message: str, library: str = "",
                   may_play: tuple[str, ...] = ("play_measures", "open_soggy_notes")) -> AsyncIterator[ChatEvent]:
        """Stream a reply with the same tool loop as llm.LLM.chat."""
        self.budget.check()
        model = self.s.converse_chat_model
        context = json.dumps(analysis.model_dump(mode="json", exclude_none=True), indent=1)
        messages: list[dict[str, Any]] = [{"role": t.role, "content": [{"text": t.content}]} for t in history]
        messages.append({"role": "user", "content": [{"text": message}]})
        system = [{"text": CHAT_SYSTEM}, {"text": f"<analysis>\n{context}\n</analysis>"}]
        if library:
            system.append({"text": library})
        loop = asyncio.get_running_loop()

        turn = ToolTurn(analysis, may_play)
        for _round in range(MAX_TOOL_ROUNDS):
            kwargs = {"modelId": model, "system": system, "messages": messages,
                      "inferenceConfig": {"maxTokens": self.s.converse_max_tokens},
                      "toolConfig": {"tools": _chat_tools()}}
            queue: asyncio.Queue = asyncio.Queue()
            cancelled = threading.Event()
            started = time.perf_counter()
            worker = threading.Thread(target=self._stream_worker, args=(kwargs, loop, queue, cancelled), daemon=True)
            worker.start()

            text_parts: list[str] = []
            tools: dict[int, dict[str, Any]] = {}  # content block index -> {id, name, json}
            stop_reason = None
            usage: dict[str, Any] = {}
            try:
                while True:
                    kind, item = await queue.get()
                    if kind == "error":
                        raise map_converse_error(item) from item
                    if kind == "end":
                        break
                    if "contentBlockStart" in item:
                        start = item["contentBlockStart"]
                        tool = start.get("start", {}).get("toolUse")
                        if tool:
                            tools[start["contentBlockIndex"]] = {"id": tool["toolUseId"], "name": tool["name"], "json": ""}
                    elif "contentBlockDelta" in item:
                        delta = item["contentBlockDelta"]
                        d = delta.get("delta", {})
                        if "text" in d:
                            text_parts.append(d["text"])
                            yield ("text", d["text"])
                        elif "toolUse" in d:
                            tools.setdefault(delta["contentBlockIndex"], {"id": "", "name": "", "json": ""})
                            tools[delta["contentBlockIndex"]]["json"] += d["toolUse"].get("input", "")
                    elif "messageStop" in item:
                        stop_reason = item["messageStop"].get("stopReason")
                    elif "metadata" in item:
                        usage = item["metadata"].get("usage", {})
            finally:
                cancelled.set()  # stops the worker if the browser disconnected mid-stream

            self._log_usage("chat", model, {"stopReason": stop_reason, "usage": usage}, started)
            if stop_reason == "max_tokens":
                yield ("cut_off",)
                return
            if stop_reason == "content_filtered" or stop_reason == "guardrail_intervened":
                raise AppError(ErrorCode.MODEL_REFUSAL, f"{NAME} declined this request.")
            if stop_reason != "tool_use" or not tools:
                return

            assistant_content: list[dict[str, Any]] = []
            if text_parts:
                assistant_content.append({"text": "".join(text_parts)})
            results: list[dict[str, Any]] = []
            for _idx, tool in sorted(tools.items()):
                try:
                    tool_input = json.loads(tool["json"] or "{}")
                except json.JSONDecodeError:
                    tool_input = None
                assistant_content.append({"toolUse": {"toolUseId": tool["id"], "name": tool["name"],
                                                      "input": tool_input if isinstance(tool_input, dict) else {}}})
                ok, text, event = turn.run(tool["name"], tool_input)
                if event:
                    yield event
                results.append({"toolResult": {"toolUseId": tool["id"], "content": [{"text": text}],
                                               "status": "success" if ok else "error"}})
            if answered("".join(text_parts), all(r["toolResult"]["status"] == "success" for r in results), may_play):
                return
            if gap := between_rounds("".join(text_parts)):
                yield ("text", gap)
            messages.append({"role": "assistant", "content": assistant_content})
            messages.append({"role": "user", "content": results})
        yield ("text", "\n\n*(Stopped after several playback requests.)*")
