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
from pydantic import BaseModel, Field, ValidationError, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import from_json

from . import progress
from .analysis import Analysis
from .budget import shared_budget
from .config import Settings
from .errors import AppError, ErrorCode
from .logging_setup import log_event
from .identity import IdentityError, credentials
from .prompts import CHAT_SYSTEM, EDIT_SYSTEM, GUARD_SYSTEM, FIRST_KEY_PROMPT, FIRST_SONG_PROMPT, LINE_STARTS_PROMPT, ROW_SIGNS_PROMPT, ORIENTATION_PROMPT, PLAY_TOOL, SOGGY_TOOL, VISION_PROMPT, guard_input
from .soggynotes import MAX_ITEMS, home_major_of, part_of_bar

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOOL_ROUNDS = 4
WHOLE_ANSWER_CHARS = 160
ORIENTATION_TIMEOUT_S = 10.0  # the quick look takes 1 to 2 seconds; the full reading also says which way up the page is
LINE_STARTS_TIMEOUT_S = 30.0
# ("text", str), ("play", first_measure, last_measure), ("soggy", arguments for soggynotes.build_request),
# ("answer", str: the whole reply, written by the app) or ("cut_off",)
ChatEvent = Union[tuple[str, str], tuple[str, int, int], tuple[str, dict], tuple[str]]
CHAT_TOOLS = (PLAY_TOOL, SOGGY_TOOL)
# Models that accept the server-side `fallbacks` parameter.
_SERVER_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}


class Orientation(BaseModel):
    upside_down: bool


MAX_LINES, MAX_BARS_IN_LINE = 40, 40


class VisionChords(BaseModel):
    measure: int
    symbols: list[str]


class LineChords(BaseModel):
    bar: int  # counted from 1 at the start of the line
    symbols: list[str]


class FirstKey(BaseModel):
    flats: int = Field(ge=0, le=7)
    sharps: int = Field(ge=0, le=7)


class FirstSong(BaseModel):
    second_song_line: int  # the numbered line where a second song starts; 0 if the page holds one song
    second_title: str = ""  # that title as printed, or "" if none is printed


class LineStart(BaseModel):
    line: int  # its number in the picture (recheck.start_pictures)
    clef: Literal["treble", "bass", "alto", "tenor"] | None
    sharps: int
    flats: int
    time: str | None


class LineStarts(BaseModel):
    lines: list[LineStart]


class PrintedSign(BaseModel):
    staff: int
    at_start: bool
    clef: Literal["treble", "bass", "alto", "tenor"] | None
    sharps: int | None
    flats: int | None
    time: str | None


class RowSigns(BaseModel):
    picture: int
    signs: list[PrintedSign]


class RowsSigns(BaseModel):
    rows: list[RowSigns]


class VisionLine(BaseModel):
    bars: int
    chords: list[LineChords]


class VisionReading(BaseModel):
    is_sheet_music: bool
    upside_down: bool
    # The page's layout as printed at the start of the first staff. These are set from the photo, not from the note reader.
    clef: Literal["treble", "bass", "alto", "tenor"] | None = None
    key_sharps: int | None = None  # sharps as a positive number, flats as a negative one, 0 for none
    time_signature: str | None = None  # "4/4", "3/4", "2/2"; "C" for common time, "cut" for cut time
    staves_per_system: int | None = None  # 1 for a single melody line, 2 for a piano grand staff
    solo_line: bool = False  # each system has a single-instrument staff above a piano grand staff (a solo part with piano)
    clef_first_line_only: bool = False  # the clef is printed on the first line and not repeated on the lines below (fake-book style)
    titles: list[str]
    lines: list[VisionLine] = []  # every line of music on the page: how many bars it has, and the chord symbols over them
    # Worked out from `lines`, so the model isn't asked for them (they are left out of the schema it is given).
    measures: SkipJsonSchema[int | None] = None  # how many bars (measures) the page has in all
    chord_symbols: SkipJsonSchema[list[VisionChords]] = []  # numbered from 1 across the page, by the bars that are printed
    photo_issues: SkipJsonSchema[list[str]] = []  # the model writes no comments of its own

    @model_validator(mode="after")
    def _number_across_the_page(self) -> "VisionReading":
        self.lines = [line for line in self.lines if 1 <= line.bars <= MAX_BARS_IN_LINE][:MAX_LINES]
        if self.lines and self.measures is None:
            before, chords = 0, []
            for line in self.lines:
                chords += [VisionChords(measure=before + min(max(c.bar, 1), line.bars), symbols=c.symbols) for c in line.chords]
                before += line.bars
            self.measures, self.chord_symbols = before, chords
        return self

    @property
    def bars_per_line(self) -> list[int]:
        return [line.bars for line in self.lines]


def complete_lines(text: str) -> VisionReading | None:
    """What can be used of a page reading that was cut off: everything up to the last line that is certainly whole."""
    try:
        found = from_json(text, allow_partial=True)
        found["lines"] = found["lines"][:-1]
        return VisionReading.model_validate(found) if found["lines"] else None
    except (ValueError, KeyError, TypeError):
        return None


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
    part_of_bar: bool = False  # they want to hear something in the uploaded music that is shorter than a bar
    edit_request: bool = False  # they say what the reading should have instead: that is changed
    check_again: bool = False  # they ask the app to check or read the page again
    wrong_parts: list[str] = Field(default_factory=list)  # what they say is wrong, as recheck.CATEGORIES names it
    right_clef: Literal["", "treble", "bass", "alto", "tenor"] = ""  # the clef they say the page has
    open_anyway: bool = False  # their photo was turned down and they want to use it all the same


class ChatTurn(BaseModel):
    role: str  # "user" | "assistant" (validated at the API boundary)
    content: str


def map_llm_error(exc: Exception) -> AppError:
    """Turn SDK exceptions into app errors, most specific first."""
    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return AppError(ErrorCode.LLM_AUTH, "Claude rejected the credentials. Check the server's Claude setup.")
    if isinstance(exc, IdentityError) or (isinstance(exc, anthropic.WorkloadIdentityError) and not isinstance(exc, anthropic.APIConnectionError)):
        log_event("claude_sign_in_failed", logging.ERROR, error=str(exc)[:300])
        return AppError(ErrorCode.LLM_AUTH, "The server couldn't sign in to Claude.")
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
            if settings.anthropic_federation_rule_id:  # the live site: its AWS role is its sign-in, and there is no key
                self.client: Any = anthropic.AsyncAnthropic(credentials=credentials(settings), timeout=settings.llm_timeout_s)
            else:  # ANTHROPIC_API_KEY, or a profile from `ant auth login`
                self.client = anthropic.AsyncAnthropic(timeout=settings.llm_timeout_s)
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

    async def upside_down(self, jpeg: bytes) -> bool:
        """A quick look at a small copy of the page, before the full reading: is it upside down?"""
        self.budget.check()
        model = self.s.vision_model
        started = time.perf_counter()
        image = {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(jpeg).decode("ascii")}
        try:
            message = await self.client.with_options(timeout=ORIENTATION_TIMEOUT_S, max_retries=1).beta.messages.parse(
                model=self.model_id(model),
                max_tokens=2000,
                output_config={"effort": "low"},
                output_format=Orientation,
                messages=[{"role": "user", "content": [{"type": "image", "source": image}, {"type": "text", "text": ORIENTATION_PROMPT}]}],
                **self._fallback_kwargs(model),
            )
        except Exception as exc:  # noqa: BLE001
            raise map_llm_error(exc) from exc
        self._log_usage("orientation", model, message, started)
        self._check_refusal(message)
        if message.parsed_output is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude couldn't tell which way up the photo is.")
        return message.parsed_output.upside_down

    async def first_key(self, jpeg: bytes) -> int:
        """Only the key signature at the start of the page (sharps, flats as negative): asked when the note reader and the full reading
        disagree about it."""
        self.budget.check()
        model = self.s.vision_model
        started = time.perf_counter()
        image = {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(jpeg).decode("ascii")}
        try:
            message = await self.client.with_options(timeout=ORIENTATION_TIMEOUT_S, max_retries=1).beta.messages.parse(
                model=self.model_id(model),
                max_tokens=3000,
                output_config={"effort": "low"},
                output_format=FirstKey,
                messages=[{"role": "user", "content": [{"type": "image", "source": image}, {"type": "text", "text": FIRST_KEY_PROMPT}]}],
                **self._fallback_kwargs(model),
            )
        except Exception as exc:  # noqa: BLE001
            raise map_llm_error(exc) from exc
        self._log_usage("first_key", model, message, started)
        self._check_refusal(message)
        if message.parsed_output is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude couldn't tell which key signature is printed.")
        return message.parsed_output.sharps - message.parsed_output.flats

    async def first_song(self, jpeg: bytes) -> FirstSong:
        """The numbered picture of the page: on which line a second song starts, if any."""
        self.budget.check()
        model = self.s.vision_model
        started = time.perf_counter()
        image = {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(jpeg).decode("ascii")}
        try:
            message = await self.client.with_options(timeout=ORIENTATION_TIMEOUT_S, max_retries=1).beta.messages.parse(
                model=self.model_id(model),
                max_tokens=3000,
                output_config={"effort": "low"},
                output_format=FirstSong,
                messages=[{"role": "user", "content": [{"type": "image", "source": image}, {"type": "text", "text": FIRST_SONG_PROMPT}]}],
                **self._fallback_kwargs(model),
            )
        except Exception as exc:  # noqa: BLE001
            raise map_llm_error(exc) from exc
        self._log_usage("first_song", model, message, started)
        self._check_refusal(message)
        if message.parsed_output is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude couldn't tell whether the page holds more than one song.")
        return message.parsed_output

    async def line_starts(self, jpegs: list[bytes]) -> list[LineStart]:
        """The clef, key and time signature printed at the start of every line, from the enlarged pictures of them (a double check)."""
        self.budget.check()
        model = self.s.vision_model
        started = time.perf_counter()
        images = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(j).decode("ascii")}} for j in jpegs]
        try:
            message = await self.client.with_options(timeout=LINE_STARTS_TIMEOUT_S, max_retries=1).beta.messages.parse(
                model=self.model_id(model),
                max_tokens=6000,
                output_config={"effort": "medium"},
                output_format=LineStarts,
                messages=[{"role": "user", "content": [*images, {"type": "text", "text": LINE_STARTS_PROMPT}]}],
                **self._fallback_kwargs(model),
            )
        except Exception as exc:  # noqa: BLE001
            raise map_llm_error(exc) from exc
        self._log_usage("line_starts", model, message, started)
        self._check_refusal(message)
        if message.parsed_output is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude couldn't read the beginnings of the lines.")
        return message.parsed_output.lines

    async def row_signs(self, jpegs: list[bytes], staves: int) -> list[RowSigns]:
        """The key and time signatures printed on these lines of music, one picture each. It isn't told what the note reader has there."""
        self.budget.check()
        model = self.s.vision_model
        started = time.perf_counter()
        images = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(j).decode("ascii")}} for j in jpegs]
        try:
            message = await self.client.with_options(timeout=LINE_STARTS_TIMEOUT_S, max_retries=1).beta.messages.parse(
                model=self.model_id(model),
                max_tokens=6000,
                output_config={"effort": "medium"},
                output_format=RowsSigns,
                messages=[{"role": "user", "content": [*images, {"type": "text", "text": ROW_SIGNS_PROMPT % {"staves": "one staff" if staves == 1 else f"{staves} staves"}}]}],
                **self._fallback_kwargs(model),
            )
        except Exception as exc:  # noqa: BLE001
            raise map_llm_error(exc) from exc
        self._log_usage("row_signs", model, message, started)
        self._check_refusal(message)
        if message.parsed_output is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude couldn't read the signs on the lines.")
        return message.parsed_output.rows

    async def vision(self, jpeg: bytes) -> VisionReading:
        """The page as Claude reads it. A dense page can use up the reply on thinking before any of the answer is written. It is then asked
        again with less thinking and more room, and if that is cut off too, the lines that did arrive are used."""
        self.budget.check()
        model = self.s.vision_model
        image = {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(jpeg).decode("ascii")}
        arrived = ""
        for effort, room in ((self.s.vision_effort, 12000), ("medium" if self.s.vision_effort in ("high", "xhigh", "max") else "low", 32000)):
            started = time.perf_counter()
            try:
                async with self.client.beta.messages.stream(  # streamed: a long reading would run into the time limit of a plain call
                    model=self.model_id(model),
                    max_tokens=room,
                    output_config={"effort": effort},
                    output_format=VisionReading,
                    messages=[{"role": "user", "content": [{"type": "image", "source": image}, {"type": "text", "text": VISION_PROMPT}]}],
                    **self._fallback_kwargs(model),
                ) as stream:
                    message = await stream.get_final_message()
            except ValueError:  # the SDK could not read a reply that stopped half-way
                message = stream.current_message_snapshot
            except Exception as exc:  # noqa: BLE001
                raise map_llm_error(exc) from exc
            self._log_usage("vision", model, message, started)
            self._check_refusal(message)
            text = "".join(b.text for b in message.content if b.type == "text")
            if message.stop_reason != "max_tokens":
                try:
                    return VisionReading.model_validate_json(text)
                except ValidationError:
                    break
            arrived = text or arrived
            progress.expect(120, reread=True)  # the second try, and then the notes
            log_event("vision_cut_off", logging.WARNING, effort=effort, max_tokens=room, answer_chars=len(text))
        partial = complete_lines(arrived)
        if partial is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude's reading of the photo was incomplete.")
        log_event("vision_partial", logging.WARNING, lines=len(partial.lines))
        return partial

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

    async def edits(self, request: str) -> "EditPlan":
        """What the person asked to have changed in the reading (edits.py), as a list of edits."""
        from .edits import EditPlan
        self.budget.check()
        model = self.s.chat_model
        started = time.perf_counter()
        try:
            message = await self.client.messages.parse(model=self.model_id(model), max_tokens=6000, system=EDIT_SYSTEM, output_config={"effort": "medium"},
                                                       output_format=EditPlan, messages=[{"role": "user", "content": request}])
        except Exception as exc:  # noqa: BLE001
            raise map_llm_error(exc) from exc
        self._log_usage("edits", model, message, started)
        self._check_refusal(message)
        if message.parsed_output is None:
            raise AppError(ErrorCode.MODEL_UNAVAILABLE, "Claude couldn't work out the change.")
        return message.parsed_output

    async def chat(self, analysis: Analysis, history: list[ChatTurn], message: str, library: str = "",
                   may_play: tuple[str, ...] = ("play_measures", "open_soggy_notes")) -> AsyncIterator[ChatEvent]:
        """Stream a reply. Yields ("text", str) and ("play", first, last) events, and ("cut_off",) if the model hit its
        own token cap. The length of the reply is kept by reply_limit.ReplyLimiter, not here.

        A manual tool loop: a tool call is checked by ToolTurn, its event goes to the browser, and Claude gets a tool_result
        and continues. `may_play` names the tools allowed this time.
        """
        self.budget.check()
        model = self.s.chat_model
        context = json.dumps(analysis.for_chat(), indent=1)
        messages: list[dict[str, Any]] = [{"role": t.role, "content": t.content} for t in history]
        messages.append({"role": "user", "content": message})
        system = [
            {"type": "text", "text": CHAT_SYSTEM},
            # Cached: the analysis is identical on every turn of a conversation.
            {"type": "text", "text": f"<analysis>\n{context}\n</analysis>", "cache_control": {"type": "ephemeral"}},
        ]
        if library:  # differs per question, so it goes after the cached analysis
            system.append({"type": "text", "text": library})
        turn = ToolTurn(analysis, may_play)
        for _round in range(MAX_TOOL_ROUNDS):
            started = time.perf_counter()
            try:
                async with self.client.beta.messages.stream(
                    model=self.model_id(model),
                    max_tokens=self.s.chat_max_tokens,
                    output_config={"effort": self.s.chat_effort},
                    system=system,
                    tools=list(CHAT_TOOLS),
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
                yield ("cut_off",)
                return
            if final.stop_reason != "tool_use":
                return

            results = []
            for block in final.content:
                if block.type != "tool_use":
                    continue
                ok, text, event = turn.run(block.name, block.input)
                if event:
                    yield event
                results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": not ok, "content": text})
            if answered("".join(b.text for b in final.content if b.type == "text"), not any(r["is_error"] for r in results), may_play):
                return
            if gap := between_rounds("".join(b.text for b in final.content if b.type == "text")):
                yield ("text", gap)
            messages.append({"role": "assistant", "content": final.content})
            messages.append({"role": "user", "content": results})
        yield ("text", "\n\n*(Stopped after several playback requests.)*")


def answered(text: str, all_ok: bool, may_play: tuple[str, ...]) -> bool:
    """Whether a round that ended in a tool call already holds the whole answer. Asked to go on, the model writes the answer a second time,
    and the person would see both drafts. A short lead-in ("Here are bars 1 to 3.") isn't the answer yet. For something shorter than a bar, what
    was written before the tool call is held back (main.py), so there the model always goes on. A call that failed has to be put right, except
    when nothing may play because the app makes the offer itself: that refusal is meant, and there is nothing to put right."""
    return (all_ok or not may_play) and len(text.strip()) >= WHOLE_ANSWER_CHARS and may_play != ("open_soggy_notes",)


def between_rounds(text: str) -> str:
    """What goes between the text of one round and the next, so that two sentences never run together."""
    return "\n\n" if text and not text[-1].isspace() else ""


# Said to the chat model whenever Soggy Notes is offered.
ASKS_ITSELF = ("Nothing is playing yet: the app will end your reply by asking whether to open Soggy Notes, and opens it only on a yes. So never say it is open or playing, "
               "don't offer it yourself, and don't end with a question of your own.")


class ToolTurn:
    """The tools of one reply. The music plays once per reply: a second call is refused, because it would start the music again (or play over
    Soggy Notes). Soggy Notes takes several requests, which it plays one after the other."""

    def __init__(self, analysis: Analysis, may_play: tuple[str, ...]):
        self.analysis, self.may_play, self.playing = analysis, may_play, ""
        self.lined_up: list[dict[str, Any]] = []  # what Soggy Notes is asked to play, in order

    def run(self, name: str | None, raw: Any) -> tuple[bool, str, ChatEvent | None]:
        """(ok, text for the model, event for the browser)."""
        event: ChatEvent | None = None
        if name not in {t["name"] for t in CHAT_TOOLS}:
            ok, text = False, f"Unknown tool {name}."
        elif self.playing and not (self.playing == "Soggy Notes" and name == SOGGY_TOOL["name"] and len(self.lined_up) < MAX_ITEMS):
            ok, text = False, f"Not played: {self.playing} is already set to play, and only one thing can play per reply. Write your answer now."
        elif not self.may_play:
            ok, text = False, "Not played: the app is already offering to open Soggy Notes for what they asked. Write your answer now."
        elif name not in self.may_play:
            ok, text = False, ("Not played: they asked for less than a whole bar, so use open_soggy_notes instead." if name == PLAY_TOOL["name"]
                               else "Not played: they want the whole measure, so use play_measures instead.")
        elif name == PLAY_TOOL["name"]:
            ok, text, span = check_play_range(raw, self.analysis)
            if ok and span:
                event, self.playing = ("play", *span), "the music"
        else:
            if "play_measures" in self.may_play and isinstance(raw, dict):  # not asked about the piece, so there is no measure to offer
                raw = {k: v for k, v in raw.items() if k != "measures"}
            home = home_major_of(self.analysis.estimated_key)
            what, args = part_of_bar(raw, {c.symbol: c.pitches for c in self.analysis.chords}, home[0] if home else None)
            ok, text = bool(args), what
            if args and self.lined_up and (args == self.lined_up[-1] or not args["pattern"]):
                ok, text = False, f"{'That is already lined up' if args['pattern'] else 'Soggy Notes cannot play that one: ' + what}. Write your answer, or add the next thing they asked for."
            elif args and not args["pattern"]:  # the same note: nothing to open, and the app has the answer
                event, self.playing = ("answer", args["say"]), "nothing"
            elif args:
                self.lined_up.append(args)
                event, self.playing = ("soggy", args), "Soggy Notes"
                text = f"Ready{f' as number {len(self.lined_up)} in the row' if len(self.lined_up) > 1 else ''}: Soggy Notes would play {what}{'' if args['modes'] else ', lowest note first'}. {ASKS_ITSELF} "
                if "say" in args:
                    text += f'The app has already told them this, so don\'t repeat or contradict it: "{args["say"]}" In one or two short sentences, say where these notes are in the piece.'
                else:
                    if args["modes"]:
                        text += "The app has already said which key and mode the chord belongs to. "
                    text += "In a few short sentences, say what it is and where it is in the piece."
            else:
                text += " Tell them so in one sentence, and offer to play the whole bar instead. Don't play it unless they ask."
        log_event("tool_play", tool=name, ok=ok, input=raw)
        return ok, text, event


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
