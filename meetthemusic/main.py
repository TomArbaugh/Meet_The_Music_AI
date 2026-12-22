"""Meet the Music: HTTP API and static web app.

    POST /api/analyze   photo → MusicXML + music21 analysis (+ signature for chat)
    POST /api/chat      streaming tutor reply (Server-Sent Events)
    GET  /api/health

Run locally:  .venv/bin/uvicorn meetthemusic.main:app --reload
"""
from __future__ import annotations

import asyncio

import base64
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Literal

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from .analysis import Analysis, Playback, analyze
from .config import Settings, get_settings
from .soggynotes import asked_together, build_request as soggy_request, asks_about_modes, bar_modes, describe_bar_modes, home_major_of, key_in_message, summarize_bar_modes
from .errors import AppError, ErrorCode
from .converse import ConverseLLM
from .local import OllamaLLM
from .bars import bars_block, cited_bars
from .budget import shared_budget, visitor_var
from .readings import clean_reading
from .library import Library, format_library, sources_of, tokenize
from .llm import LLM, ChatTurn, VisionReading
from .logging_setup import configure_logging, log_event, request_id_var, timed
from .omr import OmrResult, read_music
from .orientation import axis_candidates, rotate
from . import rewrite, stock
from .layout import apply_layout, from_reading as layout_from_reading
from .barfix import pad_short_bars
from .prepare import printed_text
from .notices import warn
from .systems import count_bars, read_by_systems, read_solo_and_piano, read_solo_line, replace_solo_part
from .prompts import OFF_TOPIC_REPLY
from .signing import sign, verify
from .validation import check_declared_type, to_jpeg_bytes, validate_and_normalize

settings = get_settings()
configure_logging(settings.log_level)
PRODUCTION = settings.env == "production"
# In production the interactive API docs and the schema are not served.
app = FastAPI(title="Meet the Music", version="0.1.0",
              docs_url=None if PRODUCTION else "/docs", redoc_url=None if PRODUCTION else "/redoc",
              openapi_url=None if PRODUCTION else "/openapi.json")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"

budget = shared_budget(settings)
MULTIPART_OVERHEAD = 256 * 1024  # form boundaries and headers around an uploaded file
library = Library.load(embeddings=settings.embeddings, aws_region=settings.aws_region, titan_model=settings.titan_embed_model)  # Open Music Theory passages; empty (and harmless) if kb/omt2.jsonl is missing
log_event("library_loaded", passages=len(library.passages))
_llm: LLM | ConverseLLM | OllamaLLM | None = None


def get_llm() -> LLM | ConverseLLM | OllamaLLM:
    global _llm
    if _llm is None:
        if settings.llm_provider == "converse":
            _llm = ConverseLLM(settings)
        elif settings.llm_provider == "ollama":
            _llm = OllamaLLM(settings)
        else:
            _llm = LLM(settings)  # raises LLM_NOT_CONFIGURED when the provider is "none"
    return _llm


# --- Middleware: request id, access log, rate limit ---------------------------------------

_hits: dict[str, deque[float]] = defaultdict(deque)


def _client_key(request: Request) -> str:
    ip = request.client.host if request.client else "unknown"
    if settings.client_ip_header:
        # CloudFront's own header ("1.2.3.4:5678" or "[2001:db8::1]:5678"); only reached by requests that passed the origin check.
        seen = request.headers.get(settings.client_ip_header, "").strip()
        if seen:
            ip = seen[1:].split("]")[0] if seen.startswith("[") else seen.rsplit(":", 1)[0] if seen.count(":") == 1 else seen
    return hashlib.sha256(ip.encode()).hexdigest()[:12]  # never log raw IPs


def _rate_limited(client: str, limit: int) -> bool:
    now = time.monotonic()
    window = _hits[client]
    while window and now - window[0] > 60:
        window.popleft()
    if len(_hits) > 2000:  # forget visitors with nothing recent, so the table can't grow without end
        for stale in [k for k, w in _hits.items() if not w or now - w[-1] > 60]:
            del _hits[stale]
    window = _hits[client]
    if len(window) >= limit:
        return True
    window.append(now)
    return False


def _security_headers() -> dict[str, str]:
    soggy_origin = settings.soggy_notes_url.rstrip("/")
    return {
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "font-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
            f"frame-src {soggy_origin}; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        ),
        "Strict-Transport-Security": "max-age=63072000",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "camera=(self), microphone=(), geolocation=(), autoplay=(self \"" + soggy_origin + "\")",
    }


@app.middleware("http")
async def request_context(request: Request, call_next):
    incoming = request.headers.get("x-request-id", "")
    request_id = incoming if re.fullmatch(r"[A-Za-z0-9-]{8,64}", incoming) else uuid.uuid4().hex
    token = request_id_var.set(request_id)
    client = _client_key(request)
    visitor_token = visitor_var.set(client)
    started = time.perf_counter()
    try:
        if PRODUCTION and request.url.path != "/api/health" and not hmac.compare_digest(
            request.headers.get("x-origin-secret", "").encode(), settings.origin_secret.encode()
        ):
            err = AppError(ErrorCode.FORBIDDEN, "Not available at this address.")
            log_event("origin_rejected", logging.WARNING, path=request.url.path[:80])
            response = JSONResponse(err.to_dict(request_id, PRODUCTION), status_code=err.status)
        elif (
            request.method == "POST"
            and request.url.path.startswith("/api/")
            and _rate_limited(client, settings.rate_limit_per_minute)
        ):
            err = AppError(ErrorCode.RATE_LIMITED, "Too many requests. Please wait a minute.")
            response = JSONResponse(err.to_dict(request_id, PRODUCTION), status_code=err.status)
        else:
            response = await call_next(request)
        response.headers["x-request-id"] = request_id
        if PRODUCTION:
            for name, value in _security_headers().items():
                response.headers.setdefault(name, value)
        if request.url.path.startswith("/api/"):
            log_event(
                "http_request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                client=client,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
        return response
    finally:
        visitor_var.reset(visitor_token)
        request_id_var.reset(token)


# --- Error handlers: every failure leaves as the same envelope ----------------------------


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    log_event("app_error", logging.WARNING, code=exc.code.value, error_message=exc.message, details=exc.details)
    return JSONResponse(exc.to_dict(request_id_var.get(), PRODUCTION), status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    problems = [
        {"field": ".".join(str(p) for p in e.get("loc", [])[1:]), "problem": e.get("msg")} for e in exc.errors()
    ]
    err = AppError(ErrorCode.INVALID_REQUEST, "The request is invalid.", {"problems": problems})
    log_event("invalid_request", logging.WARNING, problems=problems)
    return JSONResponse(err.to_dict(request_id_var.get(), PRODUCTION), status_code=err.status)


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    logging.getLogger("meetthemusic").exception("unhandled_error", extra={"event": "unhandled_error"})
    err = AppError(ErrorCode.INTERNAL, "Something went wrong on our side.")
    return JSONResponse(err.to_dict(request_id_var.get(), PRODUCTION), status_code=err.status)


# --- Endpoints ----------------------------------------------------------------------------


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "llm_provider": settings.llm_provider}


class AnalyzeResponse(BaseModel):
    request_id: str | None
    analysis: Analysis
    signature: str
    musicxml: str
    playback: Playback
    preview_jpeg: str  # base64 JPEG of the upright page, for browsers that can't show HEIC


async def _read_upload(file: UploadFile, s: Settings) -> bytes:
    limit = int(s.max_upload_mb * 1024 * 1024)
    data = await file.read(limit + 1)  # never buffer more than the limit
    if len(data) > limit:
        raise AppError(ErrorCode.IMAGE_TOO_LARGE, f"The image is larger than {s.max_upload_mb:g} MB.")
    return data


@app.post("/api/analyze", response_model=AnalyzeResponse)
async def analyze_photo(image: Annotated[UploadFile, File(description="Photo of sheet music")]):
    budget.check_song()  # this visitor's songs for the day (and a pause if the totals can't be read)
    check_declared_type(image.content_type, image.filename)
    data = await _read_upload(image, settings)

    with timed("validate_image") as log:
        norm = await run_in_threadpool(validate_and_normalize, data, settings)
        log.update(sha256=norm.sha256, format=norm.original_format, size=list(norm.original_size))
    budget.count_song()  # a real image: it counts, whether or not it turns out to be sheet music

    warnings: list[str] = []
    reading: VisionReading | None = None
    upright_jpeg = b""
    if settings.llm_provider == "none":
        warn(warnings, "Chord symbols and titles unavailable", "no AI model is configured on this server")
    elif not getattr(get_llm(), "supports_vision", True):
        warn(warnings, "Chord symbols and titles unavailable", "the local model can't see images, so only the notes were read")
    else:
        with timed("vision") as log:
            upright = await run_in_threadpool(lambda: rotate(norm.image, axis_candidates(norm.image)[0]))
            try:
                upright_jpeg = await run_in_threadpool(to_jpeg_bytes, upright)
                reading = await get_llm().vision(upright_jpeg)
                log_event("model_output", call="vision", output=_clip(reading.model_dump_json()))
                reading, vetted = clean_reading(reading)  # only short, plain text goes on to be treated as fact
                if vetted:
                    warn(warnings, "Some chord names weren't used", " | ".join(vetted))
                log.update(
                    chords=sum(len(c.symbols) for c in reading.chord_symbols),
                    titles=len(reading.titles),
                    upside_down=reading.upside_down,
                )
            except AppError as err:
                # Degrade gracefully: OMR and music21 still work without the vision stage.
                log.update(vision_error=err.code.value)
                warn(warnings, "Chord symbols and titles unavailable", f"the photo reading failed: {err.message}")
        if reading is not None and not reading.is_sheet_music:
            raise AppError(ErrorCode.NOT_SHEET_MUSIC, "This photo doesn't look like sheet music.")

    omr = None
    split = None
    if reading is not None and reading.solo_line and reading.upside_down is not None:
        # A solo line above the piano: the page is cut along clean lines into the solo and the piano of every system, and each is
        # read on its own. If the pieces don't line up (the same number of bars in both), the whole page is read the usual way.
        turn = axis_candidates(norm.image)[0] + (180 if reading.upside_down else 0)
        upright_page = await run_in_threadpool(rotate, norm.image, turn)
        with timed("omr_split") as log:
            split = await run_in_threadpool(read_solo_and_piano, upright_page, settings, reading.clef or "bass")
            log.update(split=split is not None, solo_bars=split[1] if split else None, piano_bars=split[2] if split else None)
        if split is not None and split[1] == split[2]:
            omr = OmrResult(musicxml=split[0], rotation=turn % 360, staffs=3 * len(split[3]), upright_image=upright_page, attempts=[])
            warn(warnings, "Solo line read separately", f"{split[1]} bars")
        else:
            split = None  # the full read below tries the solo line again, and reports if it can't
    with timed("omr") as log:
        if omr is not None:
            log.update(rotation=omr.rotation, staffs=omr.staffs, attempts=0)
        homr_args = {"staves": reading.staves_per_system} if reading and reading.staves_per_system else {}  # Claude read this from the photo
        if omr is None:
            omr = await run_in_threadpool(
                lambda: read_music(norm.image, settings, reading.upside_down if reading else None, **homr_args)
            )
            log.update(rotation=omr.rotation, staffs=omr.staffs, attempts=len(omr.attempts))

    musicxml = omr.musicxml
    page_image = omr.upright_image
    if reading is not None and reading.solo_line and split is None:
        # homr misses the solo staff (heavy ledger lines); each solo band is cut out, read alone and put back in order
        expected = await run_in_threadpool(count_bars, musicxml)  # the piano's bars as read, which the solo line must match
        solo = await run_in_threadpool(read_solo_line, page_image, settings, reading.clef or "bass", expected)
        if solo is not None and solo[1] == expected:
            musicxml = await run_in_threadpool(replace_solo_part, musicxml, solo[0])
            warn(warnings, "Solo line read separately", f"{solo[1]} bars")
        else:
            # A solo line with a different number of bars would drift away from the piano, so the first reading stays.
            warn(warnings, "Solo line couldn't be read separately", f"separate reading had {solo[1] if solo else 'nothing'}, the page has {expected} bars")
    if reading is not None and reading.measures:
        musicxml = await _check_bar_count(musicxml, reading, page_image, warnings)
    layout = layout_from_reading(reading) if reading is not None else None
    if layout is not None:
        # The layout (clef, key and time signature) is what Claude read from the photo; the note reader only supplies the notes.
        musicxml, layout_notes = await run_in_threadpool(apply_layout, musicxml, layout)
        if layout_notes:
            warn(warnings, "Layout set from the printed page", "; ".join(layout_notes))
    if reading is not None and reading.hard_style:
        # the photo as the note reader saw it (turned the right way up), not as it was uploaded
        key_line = f"The key signature is {_key_words(layout.sharps)}. " if layout is not None and layout.sharps is not None else ""
        musicxml = await _second_look(await run_in_threadpool(to_jpeg_bytes, omr.upright_image), musicxml, warnings, key_line)

    # A bar that is too short, and could not be re-read to fit, gets a rest so the bars after it start in the right place.
    musicxml, padded, too_long = await run_in_threadpool(pad_short_bars, musicxml)
    if padded:
        warn(warnings, "Short bars filled with rests", f"{padded} bars were short and could not be read to fit")
    if too_long:
        warn(warnings, "Some bars are too long", f"{too_long} bars are longer than the time signature")

    # The words erased from the page for the note reader are kept: the chat looks in them for the history of the piece.
    page_text = await run_in_threadpool(printed_text, page_image)

    with timed("analysis") as log:
        chords = [(c.measure, c.symbols) for c in reading.chord_symbols] if reading else None
        try:
            result, merged_xml, playback = await run_in_threadpool(
                analyze, musicxml, chords, reading.titles if reading else None, omr.rotation, page_text
            )
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AppError(ErrorCode.ANALYSIS_FAILED, "The music was read but couldn't be analyzed.") from exc
        result.warnings = warnings + result.warnings
        log.update(measures=result.measures, quality=result.quality, key=result.estimated_key,
                   chords=len(result.chords), warnings=len(result.warnings))

    return AnalyzeResponse(
        request_id=request_id_var.get(),
        analysis=result,
        signature=sign(result, settings.signing_secret),
        musicxml=merged_xml,
        playback=playback,
        preview_jpeg=base64.b64encode(
            await run_in_threadpool(to_jpeg_bytes, omr.upright_image, 900, 80)
        ).decode("ascii"),
    )


async def _check_bar_count(musicxml: str, reading, image, warnings: list[str]) -> str:
    """Claude counted the bars on the page. If the first reading found a different number, read the page system by system and put
    it back together (more homr runs, so only when the count is wrong). Keeps whichever reading is closer to Claude's count."""
    expected = reading.measures
    time = layout_from_reading(reading).time
    bar_beats = time[0] * 4 / time[1] if time else None
    first = await run_in_threadpool(count_bars, musicxml)
    log_event("bar_count", expected=expected, first_reading=first)
    if first == expected:
        return musicxml
    if reading.solo_line:
        return musicxml  # Claude's count is unreliable with a solo line above the piano; the solo read is checked against the piano's bars instead
    if reading.staves_per_system not in (None, 1):
        warn(warnings, "Bar count differs from the page", f"Claude counted {expected}, the reading found {first}")
        return musicxml
    try:
        result = await run_in_threadpool(read_by_systems, image, settings, bar_beats)
    except AppError as err:
        log_event("systems_failed", error=err.code.value)
        result = None
    if result is None or abs(result.bars - expected) >= abs(first - expected):
        warn(warnings, "Bar count differs from the page", f"Claude counted {expected}, the first reading found {first}; reading by systems did not come closer")
        return musicxml
    log_event("bar_count_fixed", expected=expected, first_reading=first, by_systems=result.bars, order_ok=result.order_ok)
    note = (f"The first reading found {first} bars and Claude counted {expected} on the page, so the page was read one system at a time "
            f"({len(result.pieces)} crops, numbered top to bottom, put back in order: {'checked' if result.order_ok else 'ORDER CHECK FAILED'}). "
            f"That gave {result.bars} bars.")
    if result.dropped:
        note += f" Crop(s) {', '.join(map(str, result.dropped))} held no full bar and were left out."
    if result.bars != expected:
        note += f" Check the bars against your page (expected {expected})."
    warn(warnings, "Page read system by system", note)
    return result.musicxml


def _key_words(sharps: int) -> str:
    return "no sharps or flats" if sharps == 0 else f"{abs(sharps)} {'sharp' if sharps > 0 else 'flat'}{'s' if abs(sharps) != 1 else ''}"


async def _second_look(jpeg: bytes, musicxml: str, warnings: list[str], key_line: str = "") -> str:
    """Hard-to-read style: Claude checks the accidentals the note reader wrote against the photo. Falls back to the reader's own result."""
    llm = get_llm()
    if not hasattr(llm, "correct_notes"):
        warn(warnings, "Accidentals not double-checked", "this model can't check accidentals against the photo")
        return musicxml
    lines = await run_in_threadpool(rewrite.to_lines, musicxml)
    with timed("second_look") as log:
        try:
            answer = await llm.correct_notes(jpeg, lines, key_line)
            log_event("model_output", call="correct_notes", output=_clip(answer))
            fixed = await run_in_threadpool(rewrite.apply, musicxml, answer)
        except AppError as err:
            log.update(error=err.code.value)
            fixed = None
        log.update(accepted=fixed is not None, changed=len(fixed.changed) if fixed else 0)
    if fixed is None:
        warn(warnings, "Accidentals not double-checked", "the check could not be used, so these are the first reading")
        return musicxml
    if fixed.changed:
        warn(warnings, "Accidentals changed by Claude's check", f"bars: {', '.join(fixed.changed)}")
    return fixed.musicxml


@app.get("/api/stock")
async def stock_list() -> dict[str, Any]:
    """The public-domain songs a visitor can open without a photo."""
    return {"songs": stock.listing()}


@app.get("/api/stock/{song_id}", response_model=AnalyzeResponse)
async def stock_song(song_id: str):
    """A stock song, read and signed like a photographed page. No model call, and it doesn't count as one of the visitor's songs."""
    if song_id not in stock.BY_ID:
        raise AppError(ErrorCode.INVALID_REQUEST, "That isn't one of the stock songs.")
    analysis, musicxml, playback, picture = await run_in_threadpool(stock.open_song, song_id)
    return AnalyzeResponse(
        request_id=request_id_var.get(),
        analysis=analysis,
        signature=sign(analysis, settings.signing_secret),
        musicxml=musicxml,
        playback=playback,
        preview_jpeg=picture,
    )


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=settings.max_history_chars)

    @field_validator("content")
    @classmethod
    def clean(cls, v: str) -> str:
        return _CONTROL_CHARS.sub("", v)


class ChatRequest(BaseModel):
    model_config = {"extra": "forbid"}

    analysis: Analysis
    signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    history: list[Turn] = Field(default_factory=list, max_length=settings.max_history_turns * 2)
    message: str = Field(min_length=1, max_length=settings.max_message_chars)

    @field_validator("message")
    @classmethod
    def clean_message(cls, v: str) -> str:
        v = _CONTROL_CHARS.sub("", v).strip()
        if not v:
            raise ValueError("message is empty")
        return v

    @field_validator("history")
    @classmethod
    def alternating(cls, v: list[Turn]) -> list[Turn]:
        for i, turn in enumerate(v):
            if turn.role != ("user" if i % 2 == 0 else "assistant"):
                raise ValueError("history must alternate user/assistant, starting with user")
        return v


def _clip(text: str, limit: int = 20000) -> str:
    return text if len(text) <= limit else text[:limit] + f"…[{len(text) - limit} more characters]"


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@app.post("/api/chat")
async def chat(req: ChatRequest):
    if not verify(req.analysis, req.signature, settings.signing_secret):
        raise AppError(
            ErrorCode.INVALID_SIGNATURE,
            "This analysis wasn't produced by this server (or the server restarted). Please analyze the photo again.",
        )
    llm = get_llm()

    history = [ChatTurn(role=t.role, content=t.content) for t in req.history]
    verdict = None
    if settings.guard_enabled:
        with timed("guard") as log:
            verdict = await llm.guard(req.message, history)
            log.update(on_topic=verdict.on_topic, reason=verdict.reason, lookup=verdict.lookup, search_query=verdict.search_query[:200])
        log_event("model_output", call="guard", output=_clip(verdict.model_dump_json()))
        if not verdict.on_topic:
            log_event("model_output", call="off_topic_reply", text=OFF_TOPIC_REPLY)
            async def redirect() -> AsyncIterator[str]:
                yield _sse({"type": "text", "text": OFF_TOPIC_REPLY})
                yield _sse({"type": "done", "guarded": True})

            return StreamingResponse(redirect(), media_type="text/event-stream")

    request_id = request_id_var.get()

    # Did they ask to hear an interval or a mode? Soggy Notes (soggynotes.com) opens in a pop-up and plays it.
    soggy = None
    worked_out = ""
    direct_reply = ""
    asked_bars, _ = cited_bars(req.message)
    if verdict is not None and not verdict.soggy_pattern and asked_bars and asks_about_modes(req.message):
        # A small classifier can miss this: bars were named and the question is about modes, so it is about the music.
        verdict.soggy_pattern, verdict.soggy_from_piece = "arpeggio", True
    if verdict is not None and verdict.soggy_pattern:
        key, modes, together, message = verdict.soggy_key, verdict.soggy_modes, verdict.soggy_together and asked_together(req.message), req.message
        if verdict.soggy_pattern != "interval" and (verdict.soggy_from_piece or asked_bars):
            # "What modes are in bars 1-3": work them out from the notes, and sound them together.
            said = next((k for k in (key_in_message(x) for x in [req.message] + [h.content for h in reversed(req.history) if h.role == "user"]) if k), None)
            guess = home_major_of(req.analysis.estimated_key)
            home = said or (guess[0] if guess else "C")
            pairs = bar_modes(req.analysis.measure_text, asked_bars, home)
            if pairs:
                found = list(dict.fromkeys(mode for _, mode in pairs))
                key, modes, together, message = home, [str(n) for n in found], True, ""
                worked_out = describe_bar_modes(pairs, home)
                direct_reply = summarize_bar_modes(pairs, home, not asked_bars, bool(said), guess[1] if guess else "")
        soggy = soggy_request(verdict.soggy_pattern, key, verdict.soggy_intervals, modes, together, settings.soggy_notes_url, message)
        log_event("soggy_notes", pattern=verdict.soggy_pattern, opened=bool(soggy), label=(soggy or {}).get("label"))
    soggy_note = f"<app_note>The app is opening the Soggy Notes pop-up now, playing exactly: {soggy['label']}. Talk about those modes and no others, by those names, in that key.{' The app worked this out from the notes, so state it as fact and explain it plainly: ' + worked_out if worked_out else ''} When you name notes, use letter names only (C, E, G or B♭), never octave numbers like C4.</app_note>" if soggy else ""

    # Which bars did the user name? They are counted against the piece, and the phrase is dropped from the search.
    cited, plain = cited_bars(req.message)
    bars = bars_block(req.analysis, cited)
    if cited:
        log_event("bars_cited", bars=[str(b) for b in cited][:16], found=bool(bars) and "not in this reading" not in bars)

    # Theory passages. The model words the search (a clean phrase in textbook terms, or "no lookup");
    # if it gave nothing (guard off or unavailable), search the question itself.
    if verdict is not None and not verdict.lookup:
        query = ""
    elif verdict is not None and verdict.search_query.strip():
        query = verdict.search_query.strip()[:200]
    else:
        query = plain
        if len(tokenize(query)) < 2 and history:  # a bare follow-up ("why?") borrows the previous question
            query = f"{history[-2].content if len(history) >= 2 else ''} {query}"
    passages, trace = [], {"keyword": [], "meaning": []}
    if query:
        passages, trace = await asyncio.to_thread(library.search_with_trace, query)  # embedding the question takes a moment
    log_event("library_search", query=query, passages=[p.id for p in passages], **trace)

    visitor = visitor_var.get()

    async def events() -> AsyncIterator[str]:
        token = request_id_var.set(request_id)  # streaming runs after the middleware returns
        visitor_token = visitor_var.set(visitor)
        chars = 0
        said: list[str] = []
        plays: list[list[int]] = []
        try:
            if soggy:
                yield _sse({"type": "soggy", "url": soggy["url"], "origin": soggy["origin"], "config": soggy["config"], "label": soggy["label"]})
            if passages:
                yield _sse({"type": "sources", "sources": sources_of(passages)})
            if direct_reply:  # worked out from the notes, so no model is asked to guess it
                said.append(direct_reply)
                yield _sse({"type": "text", "text": direct_reply})
                yield _sse({"type": "done"})
                log_event("chat_complete", reply_chars=len(direct_reply), direct=True)
                return
            async for event in llm.chat(req.analysis, history, req.message, "\n\n".join(b for b in (soggy_note, bars, format_library(passages)) if b)):  # bars + theory passages
                if event[0] == "play":
                    plays.append([event[1], event[2]])
                    yield _sse({"type": "play", "first": event[1], "last": event[2]})
                else:
                    chars += len(event[1])
                    said.append(event[1])
                    yield _sse({"type": "text", "text": event[1]})
            yield _sse({"type": "done"})
            log_event("chat_complete", reply_chars=chars)
        except AppError as err:
            log_event("chat_error", logging.WARNING, code=err.code.value, reply_chars=chars)
            yield _sse({"type": "error", **err.to_dict(request_id, PRODUCTION)["error"]})
        except Exception:  # noqa: BLE001
            logging.getLogger("meetthemusic").exception("chat_stream_failed", extra={"event": "chat_stream_failed"})
            yield _sse({"type": "error", "code": "INTERNAL", "message": "The reply stopped unexpectedly.",
                        "request_id": request_id})
        finally:
            # Every reply is logged as it was sent, whether it finished, was stopped by the visitor or failed part-way.
            log_event("model_output", call="chat", text=_clip("".join(said)), plays=plays, soggy=(soggy or {}).get("label"))
            visitor_var.reset(visitor_token)
            request_id_var.reset(token)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


class BodyLimit:
    """Refuses a request that is bigger than it should be before any of it is read into memory: the upload cap for
    photos, `max_request_kb` for everything else under /api. Checks the declared size first and counts as it reads for
    requests that don't declare one."""

    def __init__(self, app):
        self.app = app

    @staticmethod
    def limit_for(scope) -> int | None:
        path = scope.get("path", "")
        if scope["method"] not in ("POST", "PUT", "PATCH") or not path.startswith("/api/"):
            return None
        if path == "/api/analyze":
            return int(settings.max_upload_mb * 1024 * 1024) + MULTIPART_OVERHEAD
        return settings.max_request_kb * 1024

    async def __call__(self, scope, receive, send):
        limit = self.limit_for(scope) if scope["type"] == "http" else None
        if limit is None:
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        declared = headers.get(b"content-length", b"").decode()
        too_big = declared.isdigit() and int(declared) > limit
        seen, exceeded, answered = 0, False, False

        async def counted_receive():
            nonlocal seen, exceeded
            if exceeded:
                return {"type": "http.request", "body": b"", "more_body": False}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:  # stop feeding the app; whatever it answers is replaced with the 413 below
                    exceeded = True
                    return {"type": "http.request", "body": b"", "more_body": False}
            return message

        async def refuse():
            if scope["path"] == "/api/analyze":
                err = AppError(ErrorCode.IMAGE_TOO_LARGE, f"The image is larger than {settings.max_upload_mb:g} MB.")
            else:
                err = AppError(ErrorCode.REQUEST_TOO_LARGE, f"That request is larger than {settings.max_request_kb} KB.")
            log_event("request_too_large", logging.WARNING, path=scope["path"], declared=declared or None)
            await JSONResponse(err.to_dict(uuid.uuid4().hex, PRODUCTION), status_code=err.status)(scope, receive, send)

        async def guarded_send(message):
            nonlocal answered
            if exceeded:
                if not answered:
                    answered = True
                    await refuse()
                return
            await send(message)

        if too_big:
            return await refuse()
        await self.app(scope, counted_receive, guarded_send)


app.add_middleware(BodyLimit)  # added last, so it runs first


if WEB_DIR.exists():
    class RevalidatingStaticFiles(StaticFiles):
        """Browsers re-check the page files on every load, so edits show up on a normal reload."""

        async def get_response(self, path, scope):
            response = await super().get_response(path, scope)
            # Libraries and fonts we host never change under the same name (a new version gets a new name): keep them for a year.
            versioned = path.startswith(("vendor/", "fonts/")) and response.status_code == 200
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if versioned else "no-cache"
            return response

    app.mount("/", RevalidatingStaticFiles(directory=WEB_DIR, html=True), name="web")
