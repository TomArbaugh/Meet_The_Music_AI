"""Claude access through the Anthropic API or Amazon Bedrock, behind one small interface.

- vision():  chord symbols, titles and orientation from the photo (structured output)
- guard():   cheap on-topic check with a small model (structured output)
- chat():    streaming tutor reply grounded in the music21 analysis

Refusal fallbacks: on the Anthropic API the server-side `fallbacks` parameter re-runs a
declined request on a fallback model; on Bedrock (no server-side fallbacks) the SDK's
client-side middleware does the same for `client.beta.messages` calls.
"""
from __future__ import annotations

import base64
import json
import logging
import time
from typing import Any, AsyncIterator, Literal, Union

import anthropic
from pydantic import BaseModel, Field

from .analysis import Analysis
from .budget import shared_budget
from .config import Settings
from .errors import AppError, ErrorCode
from .logging_setup import log_event
from .prompts import CORRECT_PROMPT, CHAT_SYSTEM, GUARD_SYSTEM, PLAY_TOOL, VISION_PROMPT, guard_input

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOOL_ROUNDS = 4
# ("text", str) or ("play", first_measure, last_measure)
ChatEvent = Union[tuple[str, str], tuple[str, int, int]]
# Models that accept the server-side `fallbacks` parameter.
_SERVER_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}


class VisionChords(BaseModel):
    measure: int
    symbols: list[str]


class BarItems(BaseModel):
    bar: str  # "7", or "2.7" for bar 7 of staff 2
    items: list[str]  # "Bb3:2", "F#3:0.5~", "r:1": a note or rest and its length in quarter notes


class AccidentalCheck(BaseModel):
    """The bars whose accidentals are wrong, written out in full. Empty when every bar is right. Nothing else."""
    bars: list[BarItems]


class VisionReading(BaseModel):
    is_sheet_music: bool
    upside_down: bool
    hard_style: bool = False  # a style the note reader struggles with (hand-drawn, hand-lettered, ornate)
    # The page's layout as printed at the start of the first staff. These are set from the photo, not from the note reader.
    clef: Literal["treble", "bass", "alto", "tenor"] | None = None
    key_sharps: int | None = None  # sharps as a positive number, flats as a negative one, 0 for none
    time_signature: str | None = None  # "4/4", "3/4", "2/2"; "C" for common time, "cut" for cut time
    staves_per_system: int | None = None  # 1 for a single melody line, 2 for a piano grand staff
    solo_line: bool = False  # each system has a single-instrument staff above a piano grand staff (a solo part with piano)
    measures: int | None = None  # how many bars (measures) the page has in all, counted between the bar lines
    titles: list[str]
    chord_symbols: list[VisionChords]
    photo_issues: list[str] = []  # not asked for: the model writes no comments of its own


class TopicVerdict(BaseModel):
    on_topic: bool
    reason: str
    # Prepared for the theory-textbook search (see GUARD_SYSTEM). lookup=False: nothing to look up.
    lookup: bool = True
    search_query: str = ""
    # Set only when the message asks to hear an interval or a mode (see GUARD_SYSTEM). "" = no.
    soggy_pattern: Literal["", "interval", "scale", "arpeggio"] = ""
    soggy_key: str = ""
    soggy_intervals: list[str] = Field(default_factory=list)
    soggy_modes: list[str] = Field(default_factory=list)
    soggy_together: bool = False
    soggy_from_piece: bool = False  # the modes are to be found in the uploaded music, not named by the person


class ChatTurn(BaseModel):
    role: str  # "user" | "assistant" (validated at the API boundary)
    content: str


def map_llm_error(exc: Exception) -> AppError:
    """Turn SDK exceptions into app errors, most specific first."""
    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return AppError(ErrorCode.LLM_AUTH, "Claude rejected the credentials. Check the server's Claude setup.")
    if isinstance(exc, anthropic.RateLimitError):
        return AppError(ErrorCode.MODEL_THROTTLED, "Claude is busy right now. Please try again in a moment.")
    if isinstance(exc, anthropic.NotFoundError):
        return AppError(ErrorCode.MODEL_UNAVAILABLE, "The configured Claude model isn't available to this account or region.")
    if isinstance(exc, anthropic.BadRequestError):
        return AppError(ErrorCode.INTERNAL, "The request to Claude was rejected.", {"detail": exc.message})
    if isinstance(exc, anthropic.APIStatusError):
        return AppError(ErrorCode.MODEL_UNAVAILABLE, f"Claude returned an error ({exc.status_code}). Please retry.")
    if isinstance(exc, (anthropic.APITimeoutError, anthropic.APIConnectionError)):
        return AppError(ErrorCode.MODEL_UNAVAILABLE, "Couldn't reach Claude. Please retry.")
    if isinstance(exc, anthropic.AnthropicError):
        return AppError(ErrorCode.LLM_AUTH, "Claude credentials are missing. See the README to set them up.")
    return AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude couldn't be reached.", {"error_type": type(exc).__name__})


class LLM:
    def __init__(self, settings: Settings):
        self.s = settings
        self.budget = shared_budget(settings)
        if settings.llm_provider == "anthropic":
            # Credentials: ANTHROPIC_API_KEY, or a profile from `ant auth login`.
            self.client: Any = anthropic.AsyncAnthropic(timeout=settings.llm_timeout_s)
        elif settings.llm_provider == "bedrock":
            # Credentials: the standard AWS chain (env vars, ~/.aws profile, or the Lambda role).
            fallback = {"model": self.model_id(settings.bedrock_fallback_model)}
            self.client = anthropic.AsyncAnthropicBedrockMantle(
                aws_region=settings.aws_region,
                timeout=settings.llm_timeout_s,
                middleware=[anthropic.BetaRefusalFallbackMiddleware([fallback])],
            )
        else:
            raise AppError(ErrorCode.LLM_NOT_CONFIGURED, "No AI model is configured on this server.")

    def model_id(self, name: str) -> str:
        if self.s.llm_provider == "bedrock" and not name.startswith(("anthropic.", "global.", "us.", "eu.", "arn:")):
            return f"anthropic.{name}"
        return name

    def _fallback_kwargs(self, model: str) -> dict[str, Any]:
        if self.s.llm_provider == "anthropic" and model in _SERVER_FALLBACK_MODELS:
            return {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        return {}

    def _log_usage(self, call: str, model: str, message: Any, started: float) -> None:
        usage = getattr(message, "usage", None)
        self.budget.record(usage)
        log_event(
            "llm_call",
            call=call,
            model=model,
            served_by=getattr(message, "model", None),
            stop_reason=getattr(message, "stop_reason", None),
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", None),
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", None),
            provider_request_id=getattr(message, "_request_id", None),
            duration_ms=round((time.perf_counter() - started) * 1000),
        )

    @staticmethod
    def _check_refusal(message: Any) -> None:
        if getattr(message, "stop_reason", None) == "refusal":
            details = getattr(message, "stop_details", None)
            raise AppError(
                ErrorCode.MODEL_REFUSAL,
                "Claude declined this request.",
                {"category": getattr(details, "category", None)},
            )

    async def vision(self, jpeg: bytes) -> VisionReading:
        self.budget.check()
        model = self.s.vision_model
        started = time.perf_counter()
        try:
            message = await self.client.beta.messages.parse(
                model=self.model_id(model),
                max_tokens=16000,
                output_config={"effort": self.s.vision_effort},
                output_format=VisionReading,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/jpeg",
                                    "data": base64.standard_b64encode(jpeg).decode("ascii"),
                                },
                            },
                            {"type": "text", "text": VISION_PROMPT},
                        ],
                    }
                ],
                **self._fallback_kwargs(model),
            )
        except Exception as exc:  # noqa: BLE001
            raise map_llm_error(exc) from exc
        self._log_usage("vision", model, message, started)
        self._check_refusal(message)
        if message.parsed_output is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude's reading of the photo was incomplete.")
        return message.parsed_output

    async def correct_notes(self, jpeg: bytes, transcription: str, key_line: str = "") -> str:
        """The note reader's bars with their accidentals checked against the photo (text in the same format). `rewrite.apply` decides whether to trust it."""
        self.budget.check()
        model = self.s.vision_model
        started = time.perf_counter()
        try:
            message = await self.client.messages.parse(
                model=self.model_id(model),
                max_tokens=12000,
                output_config={"effort": "low"},  # copy-and-correct: at medium effort it spent all 20,000 tokens thinking and returned nothing
                output_format=AccidentalCheck,  # data only: there is no place in the answer to write a comment
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.standard_b64encode(jpeg).decode("ascii")}},
                    {"type": "text", "text": CORRECT_PROMPT.format(key_line=key_line) + transcription},
                ]}],
            )
        except Exception as exc:  # noqa: BLE001
            raise map_llm_error(exc) from exc
        self._log_usage("correct_notes", model, message, started)
        self._check_refusal(message)
        check = message.parsed_output
        if check is None:
            return ""  # unusable: the caller keeps the note reader's accidentals
        return "\n".join(f"{bar.bar}: {' '.join(bar.items)}" for bar in check.bars) or "NONE"

    async def guard(self, text: str, history: list | None = None) -> TopicVerdict:
        """On-topic check. Fails closed: if the classifier itself errors, the chat stops with that error and nothing reaches the chat model."""
        self.budget.check()
        model = self.s.guard_model
        started = time.perf_counter()
        try:
            message = await self.client.messages.parse(
                model=self.model_id(model),
                max_tokens=2048,
                system=GUARD_SYSTEM,
                output_config={"effort": "low"},
                output_format=TopicVerdict,
                messages=[{"role": "user", "content": guard_input(text, history)}],
            )
        except Exception as exc:  # noqa: BLE001
            err = map_llm_error(exc)
            log_event("guard_unavailable", logging.WARNING, code=err.code.value)
            raise err from exc  # never let a message through unchecked
        self._log_usage("guard", model, message, started)
        if message.stop_reason == "refusal" or message.parsed_output is None:
            # The classifier declining to judge is itself a strong off-topic signal.
            return TopicVerdict(on_topic=False, reason="classifier declined")
        return message.parsed_output

    async def chat(self, analysis: Analysis, history: list[ChatTurn], message: str, library: str = "") -> AsyncIterator[ChatEvent]:
        """Stream a reply. Yields ("text", str) and ("play", first, last) events.

        A manual tool loop: when Claude calls play_measures, the range is checked against the
        piece, a play event goes to the browser, and Claude gets a tool_result and continues.
        """
        self.budget.check()
        model = self.s.chat_model
        context = json.dumps(analysis.model_dump(mode="json", exclude_none=True), indent=1)
        messages: list[dict[str, Any]] = [{"role": t.role, "content": t.content} for t in history]
        messages.append({"role": "user", "content": message})
        system = [
            {"type": "text", "text": CHAT_SYSTEM},
            # Cached: the analysis is identical on every turn of a conversation.
            {"type": "text", "text": f"<analysis>\n{context}\n</analysis>", "cache_control": {"type": "ephemeral"}},
        ]
        if library:  # differs per question, so it goes after the cached analysis
            system.append({"type": "text", "text": library})
        for _round in range(MAX_TOOL_ROUNDS):
            started = time.perf_counter()
            try:
                async with self.client.beta.messages.stream(
                    model=self.model_id(model),
                    max_tokens=self.s.chat_max_tokens,
                    output_config={"effort": self.s.chat_effort},
                    system=system,
                    tools=[PLAY_TOOL],
                    messages=messages,
                    **self._fallback_kwargs(model),
                ) as stream:
                    async for event in stream:
                        if event.type == "text":
                            yield ("text", event.text)
                    final = await stream.get_final_message()
            except ValueError as exc:
                # Eager tool-input streaming can surface unparseable JSON here.
                raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude's reply came back garbled. Please retry.") from exc
            except Exception as exc:  # noqa: BLE001
                raise map_llm_error(exc) from exc
            self._log_usage("chat", model, final, started)
            self._check_refusal(final)
            if final.stop_reason == "max_tokens":
                yield ("text", "\n\n*(Cut off here to keep replies short. Ask me to go on if you want the rest.)*")
                return
            if final.stop_reason != "tool_use":
                return

            results = []
            for block in final.content:
                if block.type != "tool_use":
                    continue
                if block.name != "play_measures":
                    results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                    "content": f"Unknown tool {block.name}."})
                    continue
                ok, text, span = check_play_range(block.input, analysis)
                log_event("tool_play_measures", ok=ok, input=block.input)
                if ok and span:
                    yield ("play", span[0], span[1])
                results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": not ok, "content": text})
            messages.append({"role": "assistant", "content": final.content})
            messages.append({"role": "user", "content": results})
        yield ("text", "\n\n*(Stopped after several playback requests.)*")


def check_play_range(raw: Any, analysis: Analysis) -> tuple[bool, str, tuple[int, int] | None]:
    """Validate play_measures input against the piece. Returns (ok, tool_result text, range)."""
    lo, hi = analysis.first_measure, analysis.last_measure
    if not isinstance(raw, dict):
        return False, "Input must be an object with first and last.", None
    first, last = raw.get("first"), raw.get("last")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (first, last)):
        return False, "first and last must be whole measure numbers.", None
    if hi == 0:
        return False, "This reading has no measures to play.", None
    if first > last:
        first, last = last, first
    if first < lo or last > hi:
        return False, f"Out of range: this reading has measures {lo}–{hi}.", None
    what = f"measure {first}" if first == last else f"measures {first}–{last}"
    return True, f"Now playing {what} in the user's browser.", (first, last)
