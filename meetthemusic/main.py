"""Meet the Music: HTTP API and static web app.

    POST /api/analyze   photo → MusicXML + music21 analysis (+ signature for chat)
    POST /api/fresh     a fresh app for the next photo
    POST /api/recheck   the same photo again, for the things the person says are wrong
    POST /api/edit      changes the person asked for in the chat
    POST /api/chat      streaming tutor reply (Server-Sent Events)
    GET  /api/health

Run locally:  .venv/bin/uvicorn meetthemusic.main:app --reload
"""
from __future__ import annotations

import asyncio

import base64
import hashlib
import json
import logging
import re
import time
import uuid
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Literal

from fastapi import FastAPI, File, Form, Request, UploadFile
from PIL import Image
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool

from .analysis import Analysis, Playback, Weak, analyze
from .config import Settings, get_settings
from .soggynotes import ESTIMATE, named_interval, about_this_piece, asks_why, chord_modes, named_arpeggio, several_named, in_turn, offer, accepts_measure, summarize_chord_modes, app_wrote, describe_chord, asked_separate, asked_together, build_request as soggy_request, asks_about_modes, bar_modes, describe_bar_modes, home_major_of, key_named, same_notes, summarize_bar_modes, asks_for_every_mode, MODE_NAMES
from .errors import AppError, ErrorCode
from .converse import ConverseLLM
from .local import OllamaLLM
from .bars import bars_block, cited_bars, cited_chord
from .budget import shared_budget, visitor_var
from .readings import clean_reading
from .library import Library, format_library, nothing_found, sources_of, tokenize
from .llm import LLM, ChatTurn, VisionReading, ASKS_ITSELF
from .logging_setup import configure_logging, log_event, request_id_var, timed, why
from .omr import OmrResult, read_music
from .orientation import axis_candidates, rotate
from . import best, changes, confidence, edits, lines, progress, recheck, retries, serve, speed, starts, stock, trace
from .layout import Layout, apply_layout, drop_unprinted_clefs, drop_unproven_changes, fitting_time, from_reading as layout_from_reading
from .barfix import drop_false_endings, drop_filler, pad_short_bars
from .pagecheck import PhotoFault
from .pagecheck import check as check_photo, count_staves, joined_staves
from .prepare import printed_text
from .lines import drop_extra_bars, fit, line_bars, place_chords
from .notices import warn
from .systems import count_bars, placed, read_by_systems, read_rows, refill_short_bars
from .prompts import OFF_TOPIC_REPLY, TURNED_DOWN_NOTE, edit_input
from .reply_limit import ReplyLimiter, without_notes
from .signing import sign, sign_music, verify, verify_music
from . import tracing
from .songs import cut_after, lines_of, numbered, staves_on
from .validation import check_declared_type, to_jpeg_bytes, validate_and_normalize

settings = get_settings()
configure_logging(settings.log_level, settings.log_dir)
PRODUCTION = settings.env == "production"
# In production the interactive API docs and the schema are not served.
app = FastAPI(title="Meet the Music", version="0.1.0",
              docs_url=None if PRODUCTION else "/docs", redoc_url=None if PRODUCTION else "/redoc",
              openapi_url=None if PRODUCTION else "/openapi.json")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"

budget = shared_budget(settings)
PHOTO_PATHS = ("/api/analyze", "/api/recheck")
MUSIC_PATHS = ("/api/edit",)  # the whole song comes along: as big as a photo may be
MULTIPART_OVERHEAD = 256 * 1024  # form boundaries and headers around an uploaded file
library = Library.load(embeddings=settings.embeddings, aws_region=settings.aws_region, titan_model=settings.titan_embed_model)  # Open Music Theory passages; empty (and harmless) if kb/omt2.jsonl is missing
log_event("library_loaded", passages=len(library.passages))
log_event("server_started", env=settings.env, llm_provider=settings.llm_provider, vision_model=settings.vision_model, chat_model=settings.chat_model,
          embeddings=settings.embeddings, soggy_notes=settings.soggy_notes_url, log_dir=settings.log_dir or None)
tracing.start(settings)
tracing.start_private(settings)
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
        # Set by our CloudFront function: "1.2.3.4" or "2001:db8::1" (CloudFront's own header adds a port: "1.2.3.4:5678", "[2001:db8::1]:5678").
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
            f"frame-src {soggy_origin}; object-src 'none'; base-uri 'none'; form-action 'self'{' ' + settings.private_phoenix_url.rstrip('/') if settings.private_phoenix_url else ''}; frame-ancestors 'none'"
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
        if (
            request.method == "POST"
            and request.url.path.startswith("/api/")
            and request.url.path != "/api/client-log"  # its own limit, so logging never uses up a visitor's messages
            and _rate_limited(client, settings.rate_limit_per_minute)
        ):
            err = AppError(ErrorCode.RATE_LIMITED, "Too many requests. Please wait a minute.")
            log_event("rate_limited", logging.WARNING, path=request.url.path[:80], client=client, limit=settings.rate_limit_per_minute)
            response = JSONResponse(err.to_dict(request_id, PRODUCTION), status_code=err.status)
        else:
            response = await call_next(request)
        response.headers["x-request-id"] = request_id
        if PRODUCTION:
            for name, value in _security_headers().items():
                response.headers.setdefault(name, value)
        if request.url.path.startswith("/api/") and request.url.path != "/api/client-log":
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


HEALTH_LOAD_S = 50.0  # under CloudFront's 60


@app.get("/api/health")
async def health(load: bool = False) -> dict[str, Any]:
    if load:  # the visit that keeps the live site awake: Lambda only works during a request, so this one stays until the search model is loaded
        await asyncio.to_thread(library.wait_for_model, HEALTH_LOAD_S)
    return {"status": "ok", "llm_provider": settings.llm_provider, "client_log": CLIENT_LOG,
            "observability": settings.observability_url or settings.phoenix_url or None,  # the page links to it
            "private_phoenix": settings.private_phoenix_url.rstrip("/") or None}


# --- What the page itself did (development only) -------------------------------------------
# Playback, saving, Soggy Notes and the score drawing happen in the browser, so the server's log can't see them. The page sends short
# notes about them here (web/log.js). Production doesn't have this address: a visitor's clicks are not collected.
CLIENT_LOG = not PRODUCTION
_CLIENT_LOGS_PER_MINUTE = 120


class ClientEvent(BaseModel):
    model_config = {"extra": "forbid"}

    event: str = Field(pattern=r"^[a-z_]{2,40}$")
    at_ms: int = Field(ge=0)  # time since the page opened
    fields: dict[str, str | int | float | bool | None] = Field(default_factory=dict, max_length=16)

    @field_validator("fields")
    @classmethod
    def short(cls, v: dict) -> dict:
        return {k[:40]: x[:300] if isinstance(x, str) else x for k, x in v.items()}


class ClientEvents(BaseModel):
    model_config = {"extra": "forbid"}

    page: str = Field(pattern=r"^[a-z0-9]{6,20}$")
    events: list[ClientEvent] = Field(max_length=60)


if CLIENT_LOG:
    @app.post("/api/client-log")
    async def client_log(body: ClientEvents, request: Request) -> dict[str, bool]:
        if _rate_limited("log:" + _client_key(request), _CLIENT_LOGS_PER_MINUTE):
            return {"ok": False}
        for e in body.events:
            log_event("browser", action=e.event, page=body.page, at_ms=e.at_ms, detail=e.fields)
        return {"ok": True}


class AnalyzeResponse(BaseModel):
    request_id: str | None
    analysis: Analysis
    signature: str
    musicxml: str
    playback: Playback
    preview_jpeg: str  # base64 JPEG of the upright page, for browsers that can't show HEIC
    music_signature: str = ""  # proves `musicxml` is ours when it comes back for a double check


async def _read_upload(file: UploadFile, s: Settings) -> bytes:
    limit = int(s.max_upload_mb * 1024 * 1024)
    data = await file.read(limit + 1)  # never buffer more than the limit
    if len(data) > limit:
        raise AppError(ErrorCode.IMAGE_TOO_LARGE, f"The image is larger than {s.max_upload_mb:g} MB.")
    return data


async def _fresh_start() -> bool:
    """Replaces this app by a new one if it has read a photo, so none is read among what an earlier one left behind (serve.py). True if it was replaced."""
    with_it = time.monotonic()
    outcome = await asyncio.to_thread(serve.renew_if_used)
    if outcome == "ready":
        serve.stop_listening()
    if outcome is not None:
        log_event("server_cleared", logging.INFO if outcome == "ready" else logging.WARNING, outcome=outcome, duration_ms=round((time.monotonic() - with_it) * 1000))
    return outcome == "ready"


HOLD_S, HOLD_LINE_S = 60.0, 2.0  # the longest a slow server keeps busy, and how often it says so meanwhile


SERVER_NAMES = r"^([0-9a-f]{12}(,[0-9a-f]{12}){0,19})?$"


async def _pass_on(tried: str) -> str | None:
    """Why the photo should go to another server, if it should. `tried`: the names of those that have read it, separated by commas."""
    if speed.name() in tried.split(","):
        return "tried"
    return "slow" if await asyncio.to_thread(speed.is_slow, settings.slow_server_ms) else None


async def _hold(why: str) -> AsyncIterator[str]:
    """Keeps this server busy, so that Lambda gives the photo to another. It ends when the page lets go."""
    until = time.monotonic() + HOLD_S
    while time.monotonic() < until:
        yield json.dumps({"held": why}) + "\n"
        await asyncio.sleep(HOLD_LINE_S)


class FreshRequest(BaseModel):
    model_config = {"extra": "forbid"}

    any_server: bool = False  # the page has moved on often enough: a slow server will do
    tried: str = Field(default="", max_length=300, pattern=SERVER_NAMES)


@app.post("/api/fresh", response_model=None)
async def fresh(body: FreshRequest) -> dict[str, bool] | StreamingResponse:
    """The page asks this before it sends a photo. A server that is slow, or has tried this photo, answers in lines of JSON
    to keep busy, and isn't made fresh."""
    if not body.any_server and (why := await _pass_on(body.tried)):
        log_event("server_held", reason=why)
        return StreamingResponse(_hold(why), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})
    return {"replaced": await _fresh_start()}


@app.post("/api/analyze", response_model=AnalyzeResponse)
async def analyze_photo(image: Annotated[UploadFile, File(description="Photo of sheet music")],
                        anyway: Annotated[bool, Form(description="Read the photo even if it should be retaken")] = False,
                        stream: Annotated[bool, Form(description="Answer in lines of JSON: how the reading is going, then the result")] = False,
                        any_server: Annotated[bool, Form(description="Read the photo even on a slow server")] = True,
                        tried: Annotated[str, Form(description="Servers that have tried this photo", max_length=300, pattern=SERVER_NAMES)] = ""):
    if not any_server and await _pass_on(tried):  # the page asked another copy of the app. It asks again, which keeps this one busy, and sends the photo again
        raise AppError(ErrorCode.SLOW_SERVER, "Another server should read this. Please send the photo again.")
    if await _fresh_start():  # the page asked another copy of the app, or didn't ask. It sends the photo again
        raise AppError(ErrorCode.FRESH_START, "The app has just started over. Please send the photo again.")
    trace.begin(settings.log_dir)
    serve.used()
    log_event("upload", content_type=image.content_type, size_bytes=image.size)
    budget.check_song()  # this visitor's songs for the day (and a pause if the totals can't be read)
    check_declared_type(image.content_type, image.filename)
    data = await _read_upload(image, settings)
    if stream:
        now = progress.begin(LONGEST_READING_S)
        return StreamingResponse(_with_progress(_read_photo(data, anyway), now), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "x-server": speed.name()})
    return await _read_photo(data, anyway)


PROGRESS_EVERY_S = 2.0
CANNOT_READ = "I'm sorry, this picture cannot be read"
LONGEST_READING_S = 300.0  # a photo that isn't read by then needs a better picture (Lambda's own limit, in deploy/template.yaml, is a little longer)
FINISH_S = 20.0  # of those, kept for the last checks and the analysis once the notes are read
LOOKS_DONE_S, CHANGES_DONE_S = 4.0, 11.0  # the last questions to Claude must be answered by this long before the end. They only check: unanswered, the reading is shown without them
CLAUDE_STARTS_S = 90.0  # the longest the notes wait for Claude to name a clef that homr is unsure of
LEAST_FOR_ROWS_S = 30.0  # with less time than this left, the page isn't cut into rows
_stopping: set[asyncio.Task] = set()  # readings that were stopped and are winding down


@dataclass
class Again:
    """What a second reading of a photo hands back before it is analyzed, for the double check to compare with the first."""
    musicxml: str = ""
    reading: VisionReading | None = None


async def _with_progress(reading, now: progress.Progress) -> AsyncIterator[str]:
    """One line of JSON every two seconds while the photo is read ({"progress": ...}), then {"result": ...} or {"error": ...}. If the person
    goes away or stops it, or it isn't done in five minutes, the reading is stopped too."""
    task = asyncio.create_task(reading)
    try:
        while not task.done():
            state = now.state()
            yield json.dumps({"progress": {**state, "left": round(max(LONGEST_READING_S - state["elapsed"], 0), 1)}}) + "\n"
            await asyncio.wait({task}, timeout=PROGRESS_EVERY_S)
            if not task.done() and now.state()["elapsed"] >= LONGEST_READING_S:
                err = AppError(ErrorCode.OMR_TIMEOUT, "This photo couldn't be read in 5 minutes. Please take a better picture: closer, flat and in even light.")
                log_event("app_error", logging.WARNING, code=err.code.value, error_message=err.message, details=err.details)
                yield json.dumps(err.to_dict(request_id_var.get(), PRODUCTION)) + "\n"
                return  # the reading is stopped below
        try:
            yield '{"result": ' + task.result().model_dump_json() + "}\n"
            log_event("reading_done", **now.state())
        except AppError as err:
            log_event("app_error", logging.WARNING, code=err.code.value, error_message=err.message, details=err.details)
            yield json.dumps(err.to_dict(request_id_var.get(), PRODUCTION)) + "\n"
        except Exception:  # noqa: BLE001 - the answer has already started, so the usual handler can't send this
            logging.getLogger("meetthemusic").exception("unhandled_error", extra={"event": "unhandled_error"})
            yield json.dumps(AppError(ErrorCode.INTERNAL, "Something went wrong on our side.").to_dict(request_id_var.get(), PRODUCTION)) + "\n"
    finally:
        if not task.done():
            now.stop()
            task.cancel()
            _stopping.add(task)
            task.add_done_callback(lambda t: (_stopping.discard(t), t.cancelled() or t.exception()))
            log_event("reading_stopped", **now.state())


async def _read_photo(data: bytes, anyway: bool, again: Again | None = None) -> AnalyzeResponse | None:
    """`again`: a double check. The picture is the one the app stored, already checked, upright and cut to its first song, and it was accepted before,
    so those steps and the least score are skipped. The music is put in `again` and nothing is returned."""
    retries.begin(settings.max_retries, settings.max_retries_total)  # the re-reads this photo may have, for each part of the music
    with timed("validate_image") as log:
        norm = await run_in_threadpool(validate_and_normalize, data, settings)
        log.update(sha256=norm.sha256, format=norm.original_format, size=list(norm.original_size))
    warnings: list[str] = []
    starts.remember([], 0)
    full = norm.full.convert("L") if norm.full is not None else None  # the starts of the staves are cut from the photo at its full size
    if settings.check_photos and again is None:
        with timed("check_photo") as log:
            try:
                checked_photo = await run_in_threadpool(check_photo, norm.image, norm.full, anyway)
            except PhotoFault as fault:  # before it counts as one of the visitor's songs, and before any model is paid for
                log.update(retake=str(fault))
                raise AppError(ErrorCode.RETAKE_PHOTO, f"{fault}.") from None
            log.update(fixes=len(checked_photo.fixed), notes=len(checked_photo.notes))
            if checked_photo.image is not norm.image:
                full = None  # straightened, cropped or lit evenly: the full-size photo is no longer the same picture
            norm.image = checked_photo.image
            for kind, detail in checked_photo.fixed + checked_photo.notes:
                warn(warnings, kind, detail)
    norm.full = None  # a full-size photo is large, and nothing after this needs it in colour
    budget.count_song()  # a real image: it counts, whether or not it turns out to be sheet music

    reading: VisionReading | None = None
    turned = False  # the page was turned over before Claude read it
    trimmed = False  # the photo was cut to its first song; the picture now stored is upright, so nothing below finds its way up again
    next_title = ""  # the title of the second song, which is not this song's
    offset = 0  # degrees the photo as it came was turned before a cut; the note reader's rotation is relative to the cut picture
    opening: asyncio.Task | None = None  # homr's look at the start of every staff
    upright, way = None, 0  # the page standing up, and how far the picture was turned for that
    flip_hint: bool | None = None  # for the note reader: is the photo upside down? None means unsure, so it reads the page both ways up
    if settings.llm_provider == "none":
        warn(warnings, "Chord symbols and titles unavailable", "no AI model is configured on this server")
    elif not getattr(get_llm(), "supports_vision", True):
        warn(warnings, "Chord symbols and titles unavailable", "the local model can't see images, so only the notes were read")
    else:
        with timed("vision") as log:
            axis = (await run_in_threadpool(axis_candidates, norm.image))[0]
            upright = await run_in_threadpool(rotate, norm.image, axis)
            checked = await _is_upside_down(upright)
            log_event("orientation", upside_down=checked)
            if checked:
                turned = True
                upright = await run_in_threadpool(rotate, upright, 180)
            way = axis + (180 if turned else 0)
            if checked is not None:  # known to be the right way up, so it needn't wait for Claude. The whole page is looked at, not yet cut to its first song
                opening = asyncio.create_task(_homrs_starts(upright, full, way))
            if checked is not None and again is None:  # only on a page known to be the right way up is the first song the first one
                first = await _first_song_only(upright, warnings)
                if first is not None:
                    offset, trimmed, turned = axis + (180 if turned else 0), True, False
                    norm.image = upright = first  # the cut picture is stored upright
                    next_title = first.info.get("second_title", "")
            if trimmed:
                way = 0
            try:
                reading = await get_llm().vision(await run_in_threadpool(to_jpeg_bytes, upright))
                if checked is None:
                    flip_hint = turned = reading.upside_down  # no quick check: Claude read the page as it came, and says which way up it was
                else:
                    flip_hint = None if reading.upside_down else turned  # the full reading disagrees with the quick check
                log_event("model_output", call="vision", output=_clip(reading.model_dump_json()))
                if next_title:
                    reading.titles = [t for t in reading.titles if not _same_title(t, next_title)]
                reading, vetted = clean_reading(reading)  # only short, plain text goes on to be treated as fact
                trace.fact(claude_measures=reading.measures, claude_sharps=reading.key_sharps, claude_time=reading.time_signature, claude_clef=reading.clef,
                           claude_staves=reading.staves_per_system, claude_solo_line=reading.solo_line)
                log_event("page_reading", clef=reading.clef, sharps=reading.key_sharps, time=reading.time_signature, staves_per_system=reading.staves_per_system,
                          solo_line=reading.solo_line, clef_first_line_only=reading.clef_first_line_only, measures=reading.measures, titles=reading.titles,
                          upside_down=reading.upside_down, chords={c.measure: c.symbols for c in reading.chord_symbols}, chords_left_out=vetted)
                if reading.staves_per_system and not reading.solo_line:
                    await _check_joined(reading, upright, warnings)
                if vetted:
                    warn(warnings, "Some chord names weren't used", " | ".join(vetted))
                log.update(
                    chords=sum(len(c.symbols) for c in reading.chord_symbols),
                    titles=len(reading.titles),
                    upside_down=flip_hint,
                )
            except AppError as err:
                # Degrade gracefully: OMR and music21 still work without the vision stage.
                log.update(vision_error=err.code.value)
                warn(warnings, "Chord symbols and titles unavailable", f"the photo reading failed: {err.message}")
        if reading is not None and not reading.is_sheet_music:
            if opening is not None:
                opening.cancel()
            raise AppError(ErrorCode.NOT_SHEET_MUSIC, "This photo doesn't look like sheet music.")
        if opening is None:
            if reading is not None and reading.upside_down:
                upright, way = await run_in_threadpool(rotate, upright, 180), way + 180
            opening = asyncio.create_task(_homrs_starts(upright, full, way))
    progress.page_read()
    evidence = confidence.Evidence()
    # What is printed at the beginnings of the lines is looked at while the notes are read: it says whether the clef and the key can be trusted.
    start_of_lines = asyncio.create_task(_look_at_starts(upright)) if reading is not None else None
    # The order of tries: the whole page at once, then cut into its rows, then the best of each. All of it within LONGEST_READING_S.
    many = reading is not None and (bool(reading.solo_line) or (reading.staves_per_system or 1) > 1)  # more than one staff to a row
    progress.expect(100 if many else 25, reread=many)
    if opening is not None:
        full = None
        found_starts = [s for s in await opening if s.line[0][1] < upright.height]  # those of the first song
        await _settle_starts(found_starts, start_of_lines, upright, way)

    with timed("omr") as log:
        homr_args = {"staves": reading.staves_per_system} if reading and reading.staves_per_system else {}  # Claude read this from the photo
        if reading and reading.staves_per_system == 1:
            if top := starts.first():
                reading.clef, reading.key_sharps = top.clef, top.sharps
            homr_args["page_layout"] = {"clef": reading.clef, "sharps": reading.key_sharps}
        omr = await run_in_threadpool(lambda: read_music(norm.image, settings, flip_hint, **homr_args, **_axes_if_trimmed(trimmed)))
        log.update(rotation=omr.rotation, staffs=omr.staffs, attempts=len(omr.attempts))
    if omr.rotation % 360 != way % 360:
        starts.remember([], 0)  # the page was read the other way up: what was seen on it says nothing
    if not starts.known() and await _settle_key(reading, omr):  # every note that carries the key's sharps or flats depends on it
        homr_args["page_layout"] = {"clef": reading.clef, "sharps": reading.key_sharps}
        with timed("omr_again") as log:
            omr = await run_in_threadpool(lambda: read_music(norm.image, settings, flip_hint, **homr_args, **_axes_if_trimmed(trimmed)))
            log.update(sharps=reading.key_sharps)

    musicxml = omr.musicxml
    await run_in_threadpool(_first_facts, musicxml, omr)
    await run_in_threadpool(trace.stage, "first-reading", musicxml)
    seen = getattr(omr, "printed", None)
    if reading is not None and reading.staves_per_system == 1 and (top := starts.first()):
        seen = {"one_key": len({s.sharps for s in starts.known()}) == 1, **(seen or {}), "clef": top.clef, "sharps": top.sharps}
    if seen and (seen["clef"], seen["sharps"]) != (reading.clef, reading.key_sharps):
        # homr saw the clef and key printed at the start of the music: its reading of them is used, not Claude's.
        log_event("printed_layout", clef=seen["clef"], sharps=seen["sharps"], claude_clef=reading.clef, claude_sharps=reading.key_sharps)
        reading.clef, reading.key_sharps = seen["clef"], seen["sharps"]
    page_image = omr.upright_image
    found = getattr(omr, "staves", None)
    staves = placed(found, page_image.size) if found else None  # noted during the first reading, so the page needn't be searched for them again
    progress.keep_back(FINISH_S)  # the whole page is read: from here on, running out of time only ends the search for something better
    second: list[list[int]] | None = None  # the notes of the second reading, to compare with the first
    if many:
        musicxml, second = await _best_of_rows(musicxml, reading, page_image, warnings, evidence, staves)
    # The time signature is the one the bars add up to, whichever reader (if either) named it. This runs without Claude too.
    said = layout_from_reading(reading).time if reading is not None else None
    fits = await run_in_threadpool(fitting_time, musicxml, said)
    log_event("time_signature", page_reading=reading.time_signature if reading else None, used=f"{fits[0]}/{fits[1]}" if fits else "as the note reader has it")
    if fits is not None and fits != said:
        if said is not None:
            warn(warnings, "Time signature set from the bars", f"the page was read as {said[0]}/{said[1]}, the bars add up to {fits[0]}/{fits[1]}")
        if reading is not None:
            reading.time_signature = f"{fits[0]}/{fits[1]}"
        else:
            musicxml, _ = await run_in_threadpool(apply_layout, musicxml, Layout(time=fits))
            await run_in_threadpool(trace.stage, "time-signature", musicxml)
    gone_lines: list[int] = []
    read_by_line = False  # read line by line, where short bars have already been read again
    if reading is not None and reading.measures:
        read = musicxml
        musicxml, extra = await run_in_threadpool(drop_extra_bars, musicxml, reading.bars_per_line)
        if extra:
            gone_lines = lines.dropped_lines(read, extra)
            log_event("extra_bars", dropped=extra, printed=reading.bars_per_line)
            warn(warnings, "Extra bars left out", f"bar {', '.join(map(str, extra))} of the reading held nothing that is on the page")
            await run_in_threadpool(trace.stage, "extra-bars", musicxml, dropped=extra)
        counted, by_lines = await _best_of_lines(musicxml, reading, page_image, warnings, seen, evidence, staves, gone_lines)
        second = by_lines or second
        if counted is not musicxml:
            musicxml, read_by_line = counted, True
            await run_in_threadpool(trace.stage, "best-of-lines", musicxml)
    if reading is not None and reading.staves_per_system == 1 and not reading.solo_line and not read_by_line:
        progress.expect(25)
        try:
            with timed("short_bars"):
                musicxml, filled = await run_in_threadpool(refill_short_bars, musicxml, page_image, settings, _bar_beats(reading), seen, gone_lines, staves)
        except AppError as err:  # the first reading stands
            log_event("short_bars_failed", logging.WARNING, error=err.code.value)
            filled = []
        if filled:
            warn(warnings, "Short bars read again", f"bars {', '.join(map(str, filled))} had lost a note")
            await run_in_threadpool(trace.stage, "short-bars-read-again", musicxml, bars_filled=filled)
    musicxml, endings = await run_in_threadpool(drop_false_endings, musicxml)
    musicxml, voices = await run_in_threadpool(drop_filler, musicxml)
    log_event("bars_tidied", false_endings=endings, voices_with_filler_removed=voices)
    if endings or voices:
        await run_in_threadpool(trace.stage, "tidied", musicxml, false_endings=endings, voices=voices)
    printed_staves = (3 if reading.solo_line else reading.staves_per_system) if reading is not None else None
    sure, why_sure = await run_in_threadpool(best.score, musicxml, omr.musicxml, second, _bar_beats(reading) if reading is not None else None, printed_staves)
    log_event("score", score=sure, least=settings.min_score, passed=sure >= settings.min_score, **why_sure)
    layout = layout_from_reading(reading) if reading is not None else None
    page = await _changes_printed(musicxml, layout, page_image, gone_lines, reading is not None)
    if layout is not None:
        # The layout (clef, key and time signature) is what Claude read from the photo; the note reader only supplies the notes.
        musicxml, layout_notes = await run_in_threadpool(apply_layout, musicxml, layout, page)
        if layout_notes:
            warn(warnings, "Layout set from the printed page", "; ".join(layout_notes))
            await run_in_threadpool(trace.stage, "layout", musicxml, notes=layout_notes)
    musicxml, signs = await run_in_threadpool(drop_unproven_changes, musicxml, page, starts.keys_of_parts)
    musicxml, clefs_dropped = await run_in_threadpool(drop_unprinted_clefs, musicxml, page)
    signs["dropped"] += clefs_dropped
    log_event("signature_changes", **signs)
    if signs["dropped"]:
        await run_in_threadpool(trace.stage, "unproven-changes-dropped", musicxml, **signs)
    weak: list[Weak] = []
    if again is None and settings.min_score > 0:
        evidence.first, evidence.second = await run_in_threadpool(best.voices_of, omr.musicxml) if second else [], second or []
        weak = await _too_weak(musicxml, evidence, start_of_lines, seen, why_sure, reading, printed_staves)
    # A bar that is too short, and could not be re-read to fit, gets a rest so the bars after it start in the right place.
    musicxml, padded, too_long = await run_in_threadpool(pad_short_bars, musicxml)
    trace.fact(bars_padded=padded, bars_long=too_long)
    if padded:
        await run_in_threadpool(trace.stage, "short-bars-filled", musicxml, padded=padded, too_long=too_long)
    if padded:
        warn(warnings, "Short bars filled with rests", f"{padded} bars were short and could not be read to fit")
    if too_long:
        warn(warnings, "Some bars are too long", f"{too_long} bars are longer than the time signature")

    if again is not None:
        again.musicxml, again.reading = musicxml, reading
        return None

    # The words erased from the page for the note reader are kept: the chat looks in them for the history of the piece.
    page_text = await run_in_threadpool(printed_text, page_image)

    with timed("analysis") as log:
        chords, sure = [(c.measure, c.symbols) for c in reading.chord_symbols] if reading else None, None
        if chords and reading.lines:
            ours = [len(line) for line in line_bars(musicxml)]
            chords, sure, unsure = place_chords(chords, reading.bars_per_line, ours)
            log_event("chords_by_line", printed=reading.bars_per_line, read=ours, sure=sure, unsure_lines=unsure)
            if unsure:
                warn(warnings, "Some chord symbols may be a bar off", f"line {', '.join(map(str, unsure))} of the page has a different number of bars in the reading")
        try:
            result, merged_xml, playback = await run_in_threadpool(
                analyze, musicxml, chords, reading.titles if reading else None, (offset + omr.rotation) % 360, page_text,
                bool(reading and reading.solo_line), sure, reading.key_sharps if reading else None,
            )
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AppError(ErrorCode.ANALYSIS_FAILED, "The music was read but couldn't be analyzed.") from exc
        result.warnings = warnings + result.warnings
        result.turned_down = weak
        log.update(measures=result.measures, quality=result.quality, key=result.estimated_key, key_signature=result.key_signature,
                   time_signatures=result.time_signatures, clefs=result.clefs, notes=result.notes, rests=result.rests,
                   chords=len(result.chords), warnings=len(result.warnings), warning_kinds=result.warnings)
    await run_in_threadpool(trace.stage, "shown", merged_xml)
    await run_in_threadpool(trace.report, merged_xml, result, playback)

    tracing.note(output=f"{' / '.join(result.titles) or 'Untitled'}: {result.measures} bars, {result.estimated_key or 'key unknown'}, {len(result.chords)} chord symbols, reading quality {result.quality}")
    signature = sign(result, settings.signing_secret)
    answer = AnalyzeResponse(
        request_id=request_id_var.get(),
        analysis=result,
        signature=signature,
        musicxml=merged_xml,
        music_signature=sign_music(merged_xml, signature, settings.signing_secret),
        playback=playback,
        preview_jpeg=base64.b64encode(
            await run_in_threadpool(to_jpeg_bytes, omr.upright_image, 2000, 82)
        ).decode("ascii"),
    )
    if weak:  # turned down, but the reading goes along: the person can ask the chat why, and open it anyway
        err = AppError(ErrorCode.CANNOT_READ, CANNOT_READ)
        err.extra = {"reading": answer.model_dump(mode="json")}
        raise err
    return answer


async def _homrs_starts(page, full, way: int) -> list[starts.Start]:
    """Every staff of the upright page with the clef and key homr reads at its start. `full`: the photo at its full size, turned by `way` to stand like the page.
    An empty list when that can't be had: the reading goes on without it."""
    def find() -> list[starts.Start]:
        big = full
        if big is not None and way % 360:
            big = rotate(big, way)
        if big is not None and abs(big.width / big.height - page.width / page.height) > 0.02:
            big = None  # not the same picture
        return starts.look(page, big, settings)

    try:
        return await run_in_threadpool(find)
    except progress.Stopped:
        raise
    except Exception as exc:  # noqa: BLE001 - homr reads the clefs on the whole page then, as it did before
        log_event("starts_failed", logging.WARNING, error=str(exc)[:200])
        return []


async def _settle_starts(found: list[starts.Start], claude, page, way: int) -> None:
    """Decides the clef and key at the start of every staff and keeps them for the note reader. Claude's answer is only waited for when homr is unsure of a clef."""
    if not found:
        return
    starts.settle(found, [], [])
    unsure = [s for s in found if not s.by]
    if unsure and claude is not None:
        looked = (await _in_time([asyncio.shield(claude)], CLAUDE_STARTS_S))[0]
        if isinstance(looked, tuple):
            on_page = await run_in_threadpool(staves_on, page)
            boxes = sorted(on_page.staves, key=lambda s: s.top + s.bottom) if on_page else []  # as recheck.start_pictures numbers them
            starts.settle(found, looked[2], boxes)
    starts.remember(found, way)
    log_event("starts_settled", staves=[{"y": round(s.line[0][1]), "clef": s.clef, "sharps": s.sharps, "by": s.by or None, "homr": s.looks} for s in found])


async def _look_at_starts(page) -> tuple[list[bytes], int, list] | None:
    """(the enlarged pictures of the lines' beginnings, how many staves the page has, what Claude sees on them). None when that can't be had: the
    reading goes on without it."""
    ask = getattr(get_llm(), "line_starts", None)
    if ask is None:
        return None
    try:
        found = await run_in_threadpool(recheck.start_pictures, page)
        if found is None:
            return None
        jpegs = [await run_in_threadpool(to_jpeg_bytes, p, 1568, 88) for p in found[0]]
        return jpegs, found[1], await ask(jpegs)
    except Exception as exc:  # noqa: BLE001 - only a check: it must not stop a reading
        log_event("line_starts_failed", logging.WARNING, error=exc.code.value if isinstance(exc, AppError) else str(exc)[:200])
        return None


async def _in_time(asked: list, left: float) -> list:
    """What came of each of these questions to Claude: the answer, the error, or TimeoutError for one not answered with more than `left` seconds of the
    reading's time to go."""
    seconds = progress.until_the_end() - left
    tasks = [asyncio.ensure_future(a) for a in asked]
    try:
        if tasks:
            await asyncio.wait(tasks, timeout=None if seconds == float("inf") else max(seconds, 0.0))
    finally:
        for t in tasks:
            t.cancel()
    late = sum(not t.done() for t in tasks)
    if late:
        log_event("check_cut_short", unanswered=late, of=len(tasks), seconds_left=round(progress.until_the_end(), 1))
    return [TimeoutError() if not t.done() or t.cancelled() else t.exception() or t.result() for t in tasks]


async def _changes_printed(musicxml: str, layout, page_image, gone: list[int], ask: bool) -> changes.Page:
    """The changes of clef, key and time that the note reader detected and that Claude, shown those lines of the photo, reads there too. Claude is only asked
    when the note reader detected one. When it can't be asked, or the lines can't be found on the photo, no change of key or time counts; clefs stay as they
    were read, as the notes after them were named by them."""
    def find() -> tuple:
        _score, parts = best.parts_of(musicxml)
        times, keys = changes.detected(parts, layout and layout.time, layout and layout.sharps)
        clefs = changes.detected_clefs(parts, layout and layout.clef)
        starts = changes.line_starts(parts)
        bars = {bar for bar, *_ in (*times, *keys, *clefs)}
        rows = {max(i for i, s in enumerate(starts) if s <= bar) for bar in bars}
        rows |= {r - 1 for r in rows if r and starts[r] in {bar for bar, *_ in (*times, *keys)}}  # a warning may stand at the end of the row before
        on_page = staves_on(page_image) if rows else None
        found = recheck.rows_on(on_page, len(starts), len(parts), gone) if on_page else None
        wanted = sorted(rows) if found else []
        return times, keys, clefs, starts, wanted, [j for p in recheck.row_pictures(page_image, on_page, found, wanted, len(parts)) for j in recheck.in_sizes(p)] if found else [], len(parts)

    times, keys, clefs, starts, wanted, pictures, staves = await run_in_threadpool(find)
    if not times and not keys and not clefs:
        return changes.Page()
    look = getattr(get_llm(), "row_signs", None) if ask else None
    answers, why = {}, None if pictures else "the lines couldn't be found on the photo"
    if look is None:
        why = "Claude can't be asked"
    elif pictures:  # one line at a time: with several in one question the signs are miscounted more often
        looks = await _in_time([look([p], staves) for p in pictures], CHANGES_DONE_S)
        for i, said in enumerate(looks):
            if isinstance(said, AppError):
                why = said.code.value
            elif isinstance(said, TimeoutError):
                why = "the time was up"
            elif isinstance(said, BaseException):
                raise said
            else:
                answers.setdefault(wanted[i // len(recheck.SIGN_WIDTHS)], []).append([s for a in said for s in a.signs])
    page = recheck.printed_signs(times, keys, clefs, starts, answers)
    log_event("changes_validated", detected_times=times, detected_keys=keys, detected_clefs=clefs, lines=[r + 1 for r in wanted], printed_times=sorted(page.times),
              printed_keys=sorted(page.keys), printed_clefs=sorted(page.clefs or []), problem=why,
              seen={r + 1: [[[s.staff, "start" if s.at_start else "later", s.clef, s.sharps, s.flats, s.time] for s in one] for one in said] for r, said in answers.items()})
    return page


async def _too_weak(musicxml: str, evidence: confidence.Evidence, start_of_lines, seen: dict | None, sure: dict, reading, staves: int | None) -> list[Weak]:
    """The categories the app is less sure of than `min_score`."""
    looked = (await _in_time([start_of_lines], LOOKS_DONE_S))[0] if start_of_lines is not None else None
    if isinstance(looked, TimeoutError):
        looked = None
    elif isinstance(looked, BaseException):
        raise looked
    if seen:
        evidence.seen_clef, evidence.seen_sharps = seen["clef"], seen["sharps"]
    if (top := starts.first()) is not None:
        # The clefs and keys were settled from pictures of their own, where homr has the last word on the key: Claude's looks don't count against them.
        evidence.seen_clef, evidence.seen_sharps = top.clef, top.sharps
    elif looked is not None:
        jpegs, on_page, said = looked
        parts = await run_in_threadpool(lambda: len(best.parts_of(musicxml)[1]))
        evidence.looks = [recheck.printed(said, on_page, parts)]
        if await run_in_threadpool(confidence.contradicted, musicxml, evidence.looks[0]):  # one answer isn't enough to turn a photo down
            more = await _in_time([get_llm().line_starts(jpegs) for _ in range(recheck.LOOKS_WANTED - 1)], LOOKS_DONE_S)
            evidence.looks += [recheck.printed(m, on_page, parts) for m in more if not isinstance(m, BaseException)]
            if len(evidence.looks) < 2:
                evidence.looks = []
    scores = await run_in_threadpool(confidence.estimate, musicxml, sure["sure"], sure["notes"], _bar_beats(reading) if reading is not None else None,
                                     staves, reading.bars_per_line if reading is not None else [], evidence)
    weak = confidence.too_weak(scores, settings.min_score)
    log_event("category_scores", least=settings.min_score, passed=not weak, scores={k: s.value for k, s in scores.items()}, why={w.category: w.why for w in weak},
              looks=[[p.clefs, p.keys, p.time] for p in evidence.looks], lines={"claude": reading.bars_per_line if reading else [], "page": evidence.first_lines, "rows": evidence.second_lines})
    return weak


def _first_facts(musicxml: str, omr: OmrResult) -> None:
    """What homr read as the opening clef, key and time, before anything is changed (for the report)."""
    try:
        staves = [trace.summary(s) for s in trace.outline(musicxml)]
        trace.fact(homr_clef=[s["clefs"][0][2] if s["clefs"] else None for s in staves], homr_sharps=[s["keys"][0][1] if s["keys"] else None for s in staves],
                   homr_times=[s["times"][0][1] if s["times"] else None for s in staves], homr_printed=omr.printed and {"clef": omr.printed["clef"], "sharps": omr.printed["sharps"]})
    except Exception as exc:  # noqa: BLE001 - a log must not stop a reading
        log_event("trace_failed", step="first-facts", error=str(exc)[:200])


ORIENTATION_WAIT_S = 22.0  # two tries of 10 seconds, whichever model is used
FIRST_SONG_TITLE_CHARS = 100  # Claude's title is untrusted text: only this much of it goes to the log, and never to the person


def _same_title(a: str, b: str) -> bool:
    plain = [re.sub(r"\W+", "", t).casefold() for t in (a, b)]
    return bool(plain[0]) and plain[0] == plain[1]


def _axes_if_trimmed(trimmed: bool) -> dict[str, list[int]]:
    """A cut picture is stored upright: the note reader must not look for its way up again (a short crop can look sideways)."""
    return {"axes": [0]} if trimmed else {}


async def _first_song_only(page, warnings: list[str]) -> Image.Image | None:
    """If the page holds a second song, the picture cut just above it (the first song only). None to read the whole page: no model that can
    tell, the setting is off, no staves are found, fewer than two lines, Claude finds one song, or it can't answer in time.

    Every line of music is numbered and Claude says on which line a second song starts. One answer can vary from run to run, so a line is
    cut at only when two answers agree: a second ask when the first names a line, and a third when the two differ. A failed ask never
    stops the reading."""
    ask = getattr(get_llm(), "first_song", None)
    if ask is None or not settings.first_song_only:
        return None
    try:
        found = await run_in_threadpool(staves_on, page)
        if found is None:
            return None
        lines = await run_in_threadpool(lines_of, found)
        if len(lines) < 2:
            return None
        jpeg = await run_in_threadpool(lambda: to_jpeg_bytes(numbered(page, found)))
        said: list[tuple[int, str]] = []  # (line, title) for each answer; a line outside 2..N, or without a title, counts as 0

        async def ask_once() -> None:
            answer = await asyncio.wait_for(ask(jpeg), ORIENTATION_WAIT_S)
            named = 2 <= answer.second_song_line <= len(lines) and answer.second_title.strip()  # a song starts at a title: no title, no song
            said.append((answer.second_song_line if named else 0, answer.second_title))

        cut = None
        failure = None
        try:
            await ask_once()
            if said[0][0] >= 2:
                await ask_once()
                if said[1][0] == said[0][0]:
                    cut = said[0][0]
                else:
                    await ask_once()
                    if said[2][0] >= 2 and said[2][0] in (said[0][0], said[1][0]):  # two of three agree on a line
                        cut = said[2][0]
        except (AppError, TimeoutError) as err:
            failure = err
        # the title given with the line that was cut at, else the first answer's title (for the log only)
        title = next((t for line, t in said if cut and line == cut), said[0][1] if said else "")
        log_event("first_song", lines=len(lines), answers=[line for line, _ in said], cut_after=cut - 1 if cut else None,
                  second_title=title[:FIRST_SONG_TITLE_CHARS])
        if failure is not None:
            log_event("first_song_failed", logging.WARNING, error=failure.code.value if isinstance(failure, AppError) else "took too long")
            return None
        if cut is None:
            return None
        cropped = await run_in_threadpool(cut_after, page, lines, cut - 1)
        cropped.info["second_title"] = title  # its heading can still show at the foot of the cut picture
    except Exception as exc:  # noqa: BLE001 - a step that only saves the second song's notes must not stop the first song's reading
        log_event("first_song_failed", logging.WARNING, error=str(exc)[:200])
        return None
    warn(warnings, "Only the first song was read", f"the page has {len(lines)} lines of music; the second song starts at line {cut}")
    return cropped


async def _is_upside_down(page) -> bool | None:
    """Whether the page is upside down, from a quick look at a small copy. None if the model has no such check or it failed."""
    check = getattr(get_llm(), "upside_down", None)
    if check is None:
        return None
    try:
        return await asyncio.wait_for(check(await run_in_threadpool(to_jpeg_bytes, page, 1000, 85)), ORIENTATION_WAIT_S)
    except (AppError, TimeoutError) as err:
        log_event("orientation_failed", logging.WARNING, error=err.code.value if isinstance(err, AppError) else "took too long")
        return None


async def _check_joined(reading: VisionReading, page, warnings: list[str]) -> None:
    """Claude sometimes takes joined staves for single ones, or a staff with tablature under it for two. The lines that join staves can be
    seen on the photo, so when it is clear, the photo decides."""
    joined = await run_in_threadpool(joined_staves, page)
    log_event("staves_joined", claude=reading.staves_per_system, photo=joined)
    if joined is None or (joined == 1) == (reading.staves_per_system == 1):
        return  # not clear, or they agree on whether staves are joined; how many is then left to Claude
    said, reading.staves_per_system = reading.staves_per_system, joined
    if joined == 1:
        warn(warnings, "Staves read one at a time", f"Claude saw {said} joined staves, but no line on the photo joins them")
        return
    # Claude counted the bars of every staff; the staves of a system share theirs. Without chords the counts are only a check.
    reading.lines, reading.chord_symbols = reading.lines[::joined], []
    reading.measures = sum(reading.bars_per_line) or None
    warn(warnings, "Staves joined", f"the lines on the photo join the staves in groups of {joined}")


async def _settle_key(reading: VisionReading | None, omr: OmrResult) -> bool:
    """The note reader and Claude read different key signatures and neither is sure: Claude is asked about the key alone, and two votes out
    of three win. True if that changes the key. A note reader's "no sharps or flats" is no vote: it says that when it sees none."""
    guess = getattr(omr, "key_guess", None)
    if reading is None or reading.staves_per_system != 1 or not guess or guess == reading.key_sharps:
        return False
    ask, third = getattr(get_llm(), "first_key", None), None
    if ask is not None:
        try:
            third = await ask(await run_in_threadpool(to_jpeg_bytes, omr.upright_image))
        except AppError as err:
            log_event("first_key_failed", logging.WARNING, error=err.code.value)
    log_event("key_vote", note_reader=guess, claude=reading.key_sharps, claude_again=third)
    if third != guess:
        return False
    reading.key_sharps = guess
    return True


def _bar_beats(reading) -> float | None:
    """The length of a bar in quarter notes, from the time signature Claude read (4 for 4/4)."""
    time = layout_from_reading(reading).time
    return time[0] * 4 / time[1] if time else None


async def _best_of_rows(musicxml: str, reading: VisionReading, image, warnings: list[str], evidence: confidence.Evidence, found: list[dict] | None = None) -> tuple[str, list[list[int]] | None]:
    """A page with a piano, and maybe a solo line above it. Unless the first reading is as good as it can be, the page is cut into its rows and read again;
    every row's solo and piano are then taken from the better reading. (the music, the notes of the second reading if there was one)"""
    fits = await run_in_threadpool(fitting_time, musicxml, layout_from_reading(reading).time)
    beats = _bar_beats(reading) or (fits[0] * 4 / fits[1] if fits else None)  # one row alone can be taken for another time signature
    on_page = await run_in_threadpool(count_staves, image) if image is not None else 0
    per_row = max(reading.staves_per_system or 1, 3 if reading.solo_line else 2)
    if await run_in_threadpool(best.nothing_to_gain, musicxml, beats, reading.measures, per_row, on_page):
        progress.expect(5)
        return musicxml, None
    if progress.time_left() < LEAST_FOR_ROWS_S:
        log_event("rows_skipped", seconds_left=round(progress.time_left(), 1))
        return musicxml, None
    staves = await run_in_threadpool(lambda: len(best.parts_of(musicxml)[1]))
    try:
        with timed("omr_rows") as log:
            good, rows_read = await run_in_threadpool(best.good_rows, musicxml, beats, reading.bars_per_line, per_row, on_page)
            if len(good) == rows_read:  # something is wrong, but not in one row: all of them are read
                good = {}
            pieces = await run_in_threadpool(read_rows, image, settings, reading.clef or "bass", beats, bool(reading.solo_line) or staves == 3, found, good, rows_read)
            log.update(read={kind: len(rows) for kind, rows in pieces.items()} if pieces else None)
        chosen = await run_in_threadpool(best.best_of_each, musicxml, pieces, beats, reading.measures, good) if pieces else None
    except AppError as err:  # the whole page's reading stands
        log_event("rows_failed", logging.WARNING, error=err.code.value)
        chosen = None
    if chosen is None:
        warn(warnings, "Read as a whole page only", "reading the page by its rows gave nothing better")
        return musicxml, None
    if "solo" in pieces:
        reading.solo_line = True
    trace.fact(bars_per_line=chosen.bars_per_line)
    evidence.first_lines, evidence.second_lines = ([t["piano"].get(k, [0])[0] for t in chosen.taken] for k in ("page", "row"))
    if chosen.from_rows:
        warn(warnings, "Best of two readings", f"{chosen.from_rows} of {chosen.pieces} pieces come from the reading by rows")
        await run_in_threadpool(trace.stage, "best-of-rows", chosen.musicxml)
        return chosen.musicxml, chosen.second
    return musicxml, chosen.second


async def _best_of_lines(musicxml: str, reading, image, warnings: list[str], printed: dict | None, evidence: confidence.Evidence,
                         found: list[dict] | None = None, gone: list[int] | None = None) -> tuple[str, list[list[int]] | None]:
    """A page with one staff to a row. Unless every bar adds up and there are as many as Claude counted, the page is cut into its lines and read again, and
    every line is taken from the better reading. If the lines of the two can't be matched, the better reading is taken whole.
    (the music, the notes of the second reading if there was one)"""
    expected = reading.measures
    layout = layout_from_reading(reading)
    bar_beats = _bar_beats(reading)
    first = await run_in_threadpool(count_bars, musicxml)
    one_staff = reading.staves_per_system in (None, 1) and not reading.solo_line
    one = await run_in_threadpool(fit, musicxml, layout.clef)
    why = lines.needs_second_look(one, reading.bars_per_line, expected) if one_staff else ""
    if why and progress.time_left() < LEAST_FOR_ROWS_S:
        log_event("rows_skipped", seconds_left=round(progress.time_left(), 1))
        why = ""
    log_event("bar_count", expected=expected, first_reading=first, printed_lines=reading.bars_per_line, first_lines=one.lines, bars_that_fit=round(one.share, 2),
              second_look=why or None)
    differs = f"Claude counted {expected}, the reading found {first}"
    if not why:
        if first != expected and not reading.solo_line:  # Claude's count is unreliable with a solo line above the piano
            warn(warnings, "Bar count differs from the page", differs)
        return musicxml, None
    if found and gone and len(found) == len(one.lines) + len(gone):
        found = [st for i, st in enumerate(found) if i not in gone]  # those weren't music
    good: dict[int, str] = {}
    if found and len(found) == len(one.lines):  # only the lines with something wrong are read again
        right = await run_in_threadpool(lines.good_lines, musicxml, layout.clef, reading.bars_per_line)
        if len(right) < len(one.lines):
            good = await run_in_threadpool(best.lines_as_xml, musicxml, right, bar_beats)
    progress.expect(60, reread=True)
    try:
        result = await run_in_threadpool(read_by_systems, image, settings, bar_beats, found, layout.clef, reading.clef_first_line_only, printed, (len(one.lines), len(reading.lines)), good)
    except AppError as err:
        log_event("systems_failed", error=err.code.value)
        result = None
    if result is None:
        warn(warnings, "Bar count differs from the page" if first != expected else "First reading kept", f"{differs}; the page couldn't be read line by line")
        return musicxml, None
    result.musicxml, extra = await run_in_threadpool(drop_extra_bars, result.musicxml, reading.bars_per_line)
    result.bars -= len(extra)
    evidence.first_lines = one.lines
    evidence.second_lines = [len(line) for line in await run_in_threadpool(line_bars, result.musicxml)]
    # Lines that weren't read again say nothing new: only what was read twice counts as found twice.
    twice = getattr(result, "again", None) if good else result.musicxml
    evidence.first_rests = await run_in_threadpool(confidence.rests_in, musicxml)
    evidence.second_rests = await run_in_threadpool(confidence.rests_in, twice) if twice else Counter()
    found_again = await run_in_threadpool(best.voices_of, twice) if twice else None
    chosen = await run_in_threadpool(best.best_lines, musicxml, result.musicxml, reading.bars_per_line, bar_beats, layout.clef)
    if chosen is not None:
        music, second_reading = chosen.musicxml if chosen.from_rows else musicxml, found_again
        note = f"{chosen.from_rows} of {chosen.pieces} lines come from the reading line by line"
    else:
        two = await run_in_threadpool(fit, result.musicxml, layout.clef)
        wins = lines.better(one, two, expected)
        log_event("readings_compared", kept="second" if wins else "first", expected=expected, extra_dropped=extra, first=[one.bars, one.good, one.bad, one.notes],
                  second=[two.bars, two.good, two.bad, two.notes], columns="bars, good bars, wrong bars, notes")
        music = result.musicxml if wins else musicxml
        second_reading = found_again
        note = "the reading line by line was better" if wins else "the reading of the whole page was better"
    bars = await run_in_threadpool(count_bars, music)
    log_event("best_kept", expected=expected, first_reading=first, bars=bars, order_ok=result.order_ok, note=note)
    if music is not musicxml:
        note += f" ({why}; {'order checked' if result.order_ok else 'ORDER CHECK FAILED'})"
        warn(warnings, "Page read system by system", note)
    if bars != expected:
        warn(warnings, "Bar count differs from the page", f"Claude counted {expected}, the reading has {bars}; {note}")
    return music, second_reading


# --- The double check -----------------------------------------------------------------------


class Song(BaseModel):
    """A song as the browser keeps it."""
    model_config = {"extra": "forbid"}

    analysis: Analysis
    signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    musicxml: str = Field(max_length=8_000_000)
    music_signature: str = Field(default="", pattern=r"^([0-9a-f]{64})?$")  # "" on songs saved before the double check existed


class RecheckResponse(BaseModel):
    request_id: str | None
    analysis: Analysis
    signature: str
    musicxml: str
    music_signature: str
    playback: Playback
    changes: list[dict[str, Any]]  # for every ticked box: category, label, changed, text
    text: str  # the same in words, for the chat


@app.post("/api/recheck", response_model=RecheckResponse)
async def recheck_photo(image: Annotated[UploadFile, File(description="The page as the app stored it")],
                        song: Annotated[UploadFile, File(description="JSON: analysis, signature, musicxml, music_signature")],
                        checks: Annotated[str, Form(description="What to check again, separated by commas", max_length=200)],
                        clef: Annotated[Literal["", "treble", "bass", "alto", "tenor"], Form(description="The clef the person says is printed")] = ""):
    """Answers in lines of JSON like a photo that is read: how it is going, then the result."""
    trace.begin(settings.log_dir)
    serve.used()
    ticked = [c for c in recheck.CATEGORIES if c in {x.strip() for x in checks.split(",")}]
    if not ticked:
        raise AppError(ErrorCode.INVALID_REQUEST, "Choose at least one thing to check.")
    try:
        old = Song.model_validate_json(await song.read(BodyLimit.limit_for({"method": "POST", "path": "/api/recheck"})))
    except ValidationError:
        raise AppError(ErrorCode.INVALID_REQUEST, "The request is invalid.") from None
    if not verify(old.analysis, old.signature, settings.signing_secret):
        raise AppError(ErrorCode.INVALID_SIGNATURE, "This analysis wasn't produced by this server. Please analyze the photo again.")
    if old.music_signature and not verify_music(old.musicxml, old.signature, old.music_signature, settings.signing_secret):
        raise AppError(ErrorCode.INVALID_SIGNATURE, "This music wasn't produced by this server. Please analyze the photo again.")
    get_llm()  # raises when no model is set up
    data = await _read_upload(image, settings)
    log_event("double_check", ticked=ticked, clef_named=clef or None, size_bytes=len(data), has_music=bool(old.music_signature))
    if recheck.REREAD & set(ticked) or not old.music_signature:
        budget.check_song()  # the whole photo is read again, which counts as a song
    now = progress.begin(LONGEST_READING_S)
    return StreamingResponse(_with_progress(_double_check(data, old, ticked, clef), now), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


async def _double_check(data: bytes, song: Song, ticked: list[str], clef: str) -> RecheckResponse:
    want = set(ticked)
    # Music without our signature could be anything, so it is not opened: the photo is read afresh instead.
    old_xml = await run_in_threadpool(recheck.without_chords, song.musicxml) if song.music_signature else None
    whole = old_xml is None or bool(want & recheck.REREAD)
    page = (await run_in_threadpool(validate_and_normalize, data, settings)).image
    looks: list[list] = []
    staves = 0
    unsure: set[str] = set()

    async def look() -> None:
        nonlocal staves
        ask = getattr(get_llm(), "line_starts", None)
        found = await run_in_threadpool(recheck.start_pictures, page) if ask else None
        if found is None:
            return
        pictures, staves = found
        jpegs = [await run_in_threadpool(to_jpeg_bytes, p, 1568, 88) for p in pictures]
        answers = await asyncio.gather(*[ask(jpegs) for _ in range(recheck.LOOKS_WANTED)], return_exceptions=True)
        for a in answers:
            if isinstance(a, BaseException):
                log_event("double_check_look_failed", logging.WARNING, error=a.code.value if isinstance(a, AppError) else str(a)[:200])
            else:
                looks.append(a)

    async def chord_look() -> VisionReading | None:
        try:
            return clean_reading(await get_llm().vision(await run_in_threadpool(to_jpeg_bytes, page)))[0]
        except AppError as err:
            log_event("double_check_look_failed", logging.WARNING, error=err.code.value)
            return None

    again = Again()
    progress.expect(100 if whole else 30, reread=whole)
    one_staff = old_xml is not None and await run_in_threadpool(lambda: len(best.parts_of(old_xml)[1])) == 1
    told = {"clefs"} if clef and one_staff else set()  # the person has the page in front of them: no need to ask
    jobs = [look()] if want & recheck.LOOKS - told else []
    n_chords = (1 if whole else 2) if "chords" in want else 0  # the photo read again brings a chord reading of its own
    jobs += [chord_look() for _ in range(n_chords)]
    if whole:
        jobs.append(_read_photo(data, True, again))
    results = await _all_or_stop(jobs)
    readings = [r for r in results if isinstance(r, VisionReading)] + ([again.reading] if again.reading is not None else [])

    # 1. What is printed at the beginnings of the lines goes on the music there is.
    base = old_xml or again.musicxml
    parts = await run_in_threadpool(lambda: len(best.parts_of(base)[1]))
    if want & recheck.LOOKS:
        said = [recheck.printed(a, staves, parts) for a in looks]
        sure = recheck.agreed(said)
        clefs = (clef,) if clef and parts == 1 else sure.clefs
        keys = sure.keys if any(k is not None for k in sure.keys) else tuple(await run_in_threadpool(recheck.even_keys, base))
        log_event("double_check_looks", staves=staves, parts=parts, said=[[s.clefs, s.keys, s.time] for s in said], agreed=[clefs, keys, sure.time])
        use = recheck.Printed(clefs if "clefs" in want else (), keys if "key" in want else (), sure.time if "time" in want else None)
        base = await run_in_threadpool(recheck.set_header, base, use)
        unsure = {name for name, seen in (("clefs", any(use.clefs)), ("key", any(k is not None for k in use.keys)), ("time", bool(use.time))) if name in want and not seen}
        await run_in_threadpool(trace.stage, "double-check-looks", base)

    # 2. The notes: every row from the better of the two readings.
    music, taken = base, 0
    if whole and old_xml is not None:
        new = await run_in_threadpool(recheck.lined_up, again.musicxml, base)
        printed_staves = (3 if again.reading.solo_line else again.reading.staves_per_system) if again.reading is not None else None
        music, taken, _rows = await run_in_threadpool(recheck.better_of, base, new, printed_staves)
        await run_in_threadpool(trace.stage, "double-check-notes", music, rows_taken=taken)

    # 3. The chords, on the bars there are now.
    had: dict[int, list[str]] = {}
    for c in song.analysis.chords:
        if c.measure is not None:
            had.setdefault(c.measure, []).append(c.symbol)
    ours = [len(line) for line in await run_in_threadpool(line_bars, music)]
    placed = [place_chords([(c.measure, c.symbols) for c in r.chord_symbols], r.bars_per_line, ours) for r in readings]
    moved = sum(ours) != song.analysis.measures
    chords, chords_sure = had, song.analysis.chords_aligned if had else None
    if moved and placed and placed[-1][0]:  # other bars than before: the old numbers no longer say where a chord stands
        chords, chords_sure = dict(placed[-1][0]), placed[-1][1]
    if "chords" in want:
        if len(placed) < 2:
            unsure.add("chords")
        elif placed[0][1] and placed[1][1]:
            chords = recheck.settle_chords(chords, [dict(p[0]) for p in placed[:2]])
            chords_sure = True
        else:
            unsure.add("chords")

    with timed("analysis") as log:
        a = song.analysis
        try:
            result, merged, playback = await run_in_threadpool(analyze, music, sorted(chords.items()) or None, a.titles, a.rotation_applied, a.printed_text,
                                                               await run_in_threadpool(lambda: len(best.parts_of(music)[1])) == 3, chords_sure, None, True)
        except Exception as exc:  # noqa: BLE001
            raise AppError(ErrorCode.ANALYSIS_FAILED, "The music was read but couldn't be analyzed.") from exc
        kept = [w for w in a.warnings if w not in recheck.ANALYSIS_WARNINGS]
        result.warnings = list(dict.fromkeys(kept + result.warnings))
        log.update(measures=result.measures, notes=result.notes, key_signature=result.key_signature, clefs=result.clefs, chords=len(result.chords))
    after = await run_in_threadpool(recheck.facts, merged, result)
    before = await run_in_threadpool(recheck.facts, song.musicxml, a) if song.music_signature else None
    changes = recheck.compare(ticked, before, after, unsure)
    put_right = {c["category"] for c in changes if c["changed"]}
    result.turned_down = [w for w in a.turned_down if w.category not in put_right]  # what is still doubtful on a page that was opened anyway
    log_event("double_check_done", changes=[[c["category"], c["changed"], c["text"]] for c in changes], rows_taken=taken, unsure=sorted(unsure))
    await run_in_threadpool(trace.stage, "shown", merged)
    signature = sign(result, settings.signing_secret)
    return RecheckResponse(request_id=request_id_var.get(), analysis=result, signature=signature, musicxml=merged,
                           music_signature=sign_music(merged, signature, settings.signing_secret), playback=playback, changes=changes, text=recheck.in_words(changes))


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=settings.max_history_chars)

    @field_validator("content")
    @classmethod
    def clean(cls, v: str) -> str:
        return _CONTROL_CHARS.sub("", v)


class EditRequest(Song):
    message: str = Field(min_length=1, max_length=settings.max_message_chars)
    history: list[Turn] = Field(default_factory=list, max_length=settings.max_history_turns * 2)


class EditResponse(BaseModel):
    request_id: str | None
    changed: bool
    text: str  # the reply in the chat
    analysis: Analysis | None = None
    signature: str = ""
    musicxml: str = ""
    music_signature: str = ""
    playback: Playback | None = None


@app.post("/api/edit", response_model=EditResponse)
async def edit_song(req: EditRequest):
    tracing.note(input=req.message)
    answer = await _edit_song(req)
    tracing.note(output=answer.text)
    return answer


async def _edit_song(req: EditRequest) -> EditResponse:
    """Changes the reading the way the person asked for in the chat (edits.py). Asked for by the page when /api/chat says that the message is such a request."""
    if not verify(req.analysis, req.signature, settings.signing_secret):
        raise AppError(ErrorCode.INVALID_SIGNATURE, "This analysis wasn't produced by this server. Please analyze the photo again.")
    if not req.music_signature or not verify_music(req.musicxml, req.signature, req.music_signature, settings.signing_secret):
        raise AppError(ErrorCode.INVALID_SIGNATURE, "This music wasn't produced by this server. Please analyze the photo again.")
    message, a = _CONTROL_CHARS.sub("", req.message).strip(), req.analysis
    chords: dict[int, list[str]] = {}
    for c in a.chords:
        if c.measure is not None:
            chords.setdefault(c.measure, []).append(c.symbol)
    music = await run_in_threadpool(recheck.without_chords, req.musicxml)
    history = [ChatTurn(role=t.role, content=t.content) for t in req.history]
    with timed("edits") as log:
        plan = await get_llm().edits(edit_input(message, await run_in_threadpool(edits.listing, music, chords), history))
        log.update(edits=len(plan.edits), unclear=bool(plan.unclear))
    log_event("model_output", call="edits", output=_clip(plan.model_dump_json()))
    if plan.unclear.strip() and not plan.edits:
        return EditResponse(request_id=request_id_var.get(), changed=False, text=plan.unclear.strip()[:300])
    try:
        music, chords, said, settled = await run_in_threadpool(edits.apply, music, chords, plan)
        solo = await run_in_threadpool(lambda: len(best.parts_of(music)[1])) == 3
        result, merged, playback = await run_in_threadpool(analyze, music, sorted(chords.items()) or None, a.titles, a.rotation_applied, a.printed_text, solo, a.chords_aligned, None, True)
    except edits.CannotEdit as no:
        log_event("edit_refused", why=str(no))
        return EditResponse(request_id=request_id_var.get(), changed=False, text=f"{no}" + ("" if "nothing changed" in str(no) else " Nothing was changed."))
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("meetthemusic").exception("edit_failed", extra={"event": "edit_failed"})
        raise AppError(ErrorCode.ANALYSIS_FAILED, "The change couldn't be made.") from exc
    result.warnings = list(dict.fromkeys([w for w in a.warnings if w not in recheck.ANALYSIS_WARNINGS] + result.warnings))
    if not result.wrong_length_measures:
        settled |= {"beats", "rests"}
    result.turned_down = [w for w in a.turned_down if w.category not in settled]  # what is still doubtful
    log_event("edit_made", said=said, measures=result.measures, chords=len(result.chords))
    signature = sign(result, settings.signing_secret)
    return EditResponse(request_id=request_id_var.get(), changed=True, text=edits.in_words(said), analysis=result, signature=signature, musicxml=merged,
                        music_signature=sign_music(merged, signature, settings.signing_secret), playback=playback)


async def _all_or_stop(jobs: list) -> list:
    """Runs them side by side. When one fails, or the person stops the check, the others are stopped too."""
    tasks = [asyncio.create_task(j) for j in jobs]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()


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
    log_event("stock_song", song=song_id, measures=analysis.measures, key=analysis.estimated_key, chords=len(analysis.chords))
    return AnalyzeResponse(
        request_id=request_id_var.get(),
        analysis=analysis,
        signature=(signature := sign(analysis, settings.signing_secret)),
        musicxml=musicxml,
        music_signature=sign_music(musicxml, signature, settings.signing_secret),
        playback=playback,
        preview_jpeg=picture,
    )


class ChatRequest(BaseModel):
    model_config = {"extra": "forbid"}

    analysis: Analysis
    signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    history: list[Turn] = Field(default_factory=list, max_length=settings.max_history_turns * 2)
    message: str = Field(min_length=1, max_length=settings.max_message_chars)
    not_opened: bool = False  # the photo was turned down, and the person hasn't opened it anyway
    can_recheck: bool = False  # the browser has the photo of this page, so it can be checked again
    can_edit: bool = False  # the browser has the signed music, so it can be changed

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
    log_event("chat_request", chars=len(req.message), turns=len(req.history), measures=req.analysis.measures, chords_lined_up=req.analysis.chords_aligned,
              asked=None if PRODUCTION else req.message)  # in production what a visitor types is not logged

    tracing.note(input=req.message)
    turned_down = req.analysis.turned_down if req.not_opened else []
    history = [ChatTurn(role=t.role, content=without_notes(t.content) if t.role == "assistant" else t.content) for t in req.history]
    verdict = None
    if settings.guard_enabled:
        with timed("guard") as log:
            verdict = await llm.guard(req.message, history)
            log.update(on_topic=verdict.on_topic, reason=verdict.reason, lookup=verdict.lookup, search_query=verdict.search_query[:200])
        log_event("model_output", call="guard", output=_clip(verdict.model_dump_json()))
        # Only what they ask for themselves. None of it is ever offered.
        if verdict.edit_request:
            log_event("edit_asked", can=req.can_edit, turned_down=bool(turned_down))
            tracing.note(output="A change to the song: see the next trace, \"edit song\"." if req.can_edit else OLD_SONG)
            return _sse_reply(_one_event({"type": "edit"}) if req.can_edit else _one_event({"type": "text", "text": OLD_SONG}))
        if turned_down and verdict.open_anyway:
            return _sse_reply(_open_anyway(turned_down))
        if verdict.check_again and req.can_recheck and not turned_down:
            parts = [c for c in recheck.CATEGORIES if c in verdict.wrong_parts] or list(recheck.CATEGORIES)
            log_event("double_check_asked", named=verdict.wrong_parts[:12], clef_named=verdict.right_clef or None)
            tracing.note(output="Reads the page again: see the next trace, \"check reading again\".")
            return _sse_reply(_one_event({"type": "recheck", "checks": parts, "clef": verdict.right_clef}))
        if not verdict.on_topic:
            log_event("model_output", call="off_topic_reply", text=OFF_TOPIC_REPLY)
            tracing.note(output=OFF_TOPIC_REPLY)
            async def redirect() -> AsyncIterator[str]:
                yield _sse({"type": "text", "text": OFF_TOPIC_REPLY})
                yield _sse({"type": "done", "guarded": True})

            return StreamingResponse(redirect(), media_type="text/event-stream")

    if turned_down:
        return _sse_reply(_talk_about_it(llm, req, turned_down, history))

    request_id = request_id_var.get()

    # Did they ask to hear an interval or a mode? Soggy Notes (soggynotes.com) opens in a pop-up and plays it.
    soggy = None
    worked_out = ""
    direct_reply = ""
    explain = False
    by_chord: dict[int, list[tuple[int, str]]] = {}
    asked_bars, _ = cited_bars(req.message)
    if verdict is not None and not verdict.soggy_pattern and asked_bars and asks_about_modes(req.message):
        # A small classifier can miss this: bars were named and the question is about modes, so it is about the music.
        verdict.soggy_pattern, verdict.soggy_from_piece = "arpeggio", True
    # Less than a bar of this piece: the chat model reads the notes from the analysis and opens Soggy Notes with them.
    last_reply = history[-1].content if history and history[-1].role == "assistant" else ""
    accepted = accepts_measure(req.message, last_reply)
    if accepted and verdict is not None:
        verdict.soggy_pattern = ""
    part = verdict is not None and not accepted and not asks_about_modes(req.message) and (
        verdict.part_of_bar or (verdict.soggy_pattern == "interval" and bool(asked_bars)) or (verdict.soggy_pattern != "" and bool(cited_chord(req.message, req.analysis))))
    # A seventh chord, or the relative or natural minor, asked for by name: played as its mode's arpeggio, straight from their words.
    small = verdict is not None and (verdict.part_of_bar or bool(verdict.soggy_pattern))
    guess = home_major_of(req.analysis.estimated_key)
    home_key = guess[0] if guess else None
    in_a_row = [] if accepted else several_named(req.message, home_key, small)
    named, named_reply = None if accepted or in_a_row else named_arpeggio(req.message, home_key, small), ""
    if in_a_row:  # several things, to hear one after the other
        for one in in_a_row:
            together = asked_together(req.message) or (one["pattern"] == "arpeggio" and not asked_separate(req.message))
            if opened := soggy_request(one["pattern"], one["key"], one["intervals"], one["modes"], together, settings.soggy_notes_url):
                soggy = in_turn(*([soggy] if soggy else []), {**opened, "label": one["title"], "basis": ""})
                if one["pattern"] == "arpeggio":
                    named_reply += ("\n" if named_reply else "") + "- " + describe_chord(one["title"], one["key"], int(one["modes"][0]))
        log_event("soggy_notes", pattern="several", opened=bool(soggy), label=(soggy or {}).get("label"))
    if named:
        together = asked_together(req.message) or not (named.get("separate") or asked_separate(req.message))
        soggy = soggy_request("arpeggio", named["key"], [], named["modes"], together, settings.soggy_notes_url)
        named_reply = describe_chord(named["title"], named["key"], int(named["modes"][0]))
        log_event("soggy_notes", pattern="arpeggio", opened=bool(soggy), label=named["title"])
    if in_a_row and soggy:
        part = False
    elif soggy:
        part, soggy["label"], soggy["basis"] = False, named["title"].strip(",").split(",")[0], ""
    elif verdict is not None and verdict.soggy_pattern and not part:
        key, modes, together, message = verdict.soggy_key, verdict.soggy_modes, verdict.soggy_together and asked_together(req.message), req.message
        if verdict.soggy_pattern != "interval":
            together = not asked_separate(req.message)  # modes sound all together
        if verdict.soggy_pattern != "interval" and (asked_bars or (verdict.soggy_from_piece and not asks_for_every_mode(req.message))):
            # "What modes are in bars 1-3": work them out from the notes, and sound them together.
            said = next((k for k in (key_named(x) for x in [req.message] + [h.content for h in reversed(req.history) if h.role == "user"]) if k), None)
            guess = home_major_of(req.analysis.estimated_key)
            home = said[0] if said else (guess[0] if guess else "C")
            basis = (same_notes(said[1]) if said[1] else "") if said else (guess[1] if guess else "")
            chords = [(c.measure, c.symbol, c.pitches) for c in req.analysis.chords] if req.analysis.chords_aligned else []
            by_chord, outside = chord_modes(chords, asked_bars, home, req.analysis.last_measure)
            pairs = [] if by_chord or outside else bar_modes(req.analysis.measure_text, asked_bars, home)
            if by_chord or outside:
                key, modes, message = home, [str(n) for n in by_chord], ""
                direct_reply = summarize_chord_modes(by_chord, outside, home, bool(said), basis)
                if asks_why(req.message):  # explain it instead of listing it
                    worked_out, direct_reply, explain = direct_reply, "", True
            elif pairs:
                found = list(dict.fromkeys(mode for _, mode in pairs))
                key, modes, together, message = home, [str(n) for n in found], together, ""
                worked_out = describe_bar_modes(pairs, home)
                direct_reply = summarize_bar_modes(pairs, home, not asked_bars, bool(said), basis)
        again = bool(direct_reply) and direct_reply.split("\n\n")[0].strip() == last_reply.split("\n\n")[0].strip()
        if again:  # "go on" after the list of modes: explain it further, don't say and play the same thing twice
            direct_reply = ""
        # Two notes named in the message: the interval is worked out from them, not taken from the classifier, which guesses.
        between = named_interval(req.message) if verdict.soggy_pattern == "interval" else None
        if between:
            soggy = soggy_request("interval", between["key"], between["intervals"], [], together, settings.soggy_notes_url) if between["pattern"] == "interval" else None
            if soggy:
                soggy["label"] = between["title"]
        else:
            soggy = None if again or explain or (direct_reply and not modes) else soggy_request(verdict.soggy_pattern, key, verdict.soggy_intervals, modes, together, settings.soggy_notes_url, message)
        log_event("soggy_notes", pattern=verdict.soggy_pattern, opened=bool(soggy), label=(soggy or {}).get("label"))
    soggy_note = ""
    if explain:
        soggy_note = ("<app_note>The app worked this out, so state it as fact and explain why it is so: a measure takes its mode from the root of the chord on its downbeat, when every note of that "
                      f"chord is in the key; the mode's number is the scale degree of that root. {worked_out}</app_note>")
    if soggy:
        kind = "those, in that order, and how they differ or follow on from each other" if soggy.get("steps") else "those intervals from that note" if soggy["config"]["pattern"] == "interval" else "that chord" if named_reply else "those modes and no others, by those names, in that key"
        soggy_note = f"<app_note>They want to hear: {soggy['label']}. {ASKS_ITSELF} In a few short sentences, talk about {kind}."
        if named_reply:
            soggy_note += f' The app has already told them: "{named_reply}" That is right; don\'t repeat, correct or doubt it. Say which notes it has and, if this piece has it, where. If it isn\'t in this piece, just say what it is.'
        if re.search(r"\b[A-G]b\b", soggy["label"]):
            soggy_note += " (Its keyboard shows sharps only, so it labels some flats as sharps; keep the spelling given here.)"
        if worked_out:
            soggy_note += " The app worked this out from the notes, so state it as fact and explain it plainly: " + worked_out
        if soggy["basis"]:
            soggy_note += f" The modes are counted in {soggy['basis']}; say so."
        soggy_note += " When you name notes, use letter names only (C, E, G or B♭), never octave numbers like C4.</app_note>"
    if part:
        soggy_note = "<app_note>They are asking about, or want to hear, something shorter than a bar. Find the notes or the chord in the analysis (the piano is in lower_staves) and call open_soggy_notes before writing anything. If it isn't clear which they mean, choose the likeliest and say which you chose.</app_note>"
    if accepted:
        soggy_note = "<app_note>They said yes to hearing the whole measure or measures those notes are in. Work out which from the conversation and call play_measures now.</app_note>"
    if app_wrote(last_reply):
        soggy_note += ("<app_note>Your last reply was worked out by the app from the notes in this reading, not by you. Its modes, bar counts and intervals are correct, even though "
                       "<analysis> doesn't list them. Build on it. Don't correct it, take it back or say it can't be confirmed.</app_note>")
    may_play = ("play_measures",) if accepted else () if soggy else ("open_soggy_notes",) if part else ("play_measures", "open_soggy_notes")

    # Which bars did the user name? They are counted against the piece, and the phrase is dropped from the search.
    cited, plain = cited_bars(req.message)
    bars = bars_block(req.analysis, cited)
    if cited:
        log_event("bars_cited", bars=[str(b) for b in cited][:16], found=bool(bars) and "not in this reading" not in bars)

    # Theory passages. The model words the search (a clean phrase in textbook terms, or "no lookup");
    # if it gave nothing (guard off or unavailable), search the question itself.
    if soggy and not (verdict.lookup and verdict.search_query.strip()):
        # Something is being played: look up what it is, so it is explained from the book.
        names = [MODE_NAMES[n - 1] for n in soggy["config"].get("modes", [])]
        query = "chord-scale theory Roman numerals related to mode numbers" if by_chord else f"{names[0]} mode" if len(names) == 1 else "diatonic modes" if names else "interval size and quality"
    elif part and verdict.soggy_pattern == "interval":
        query = "interval size and quality"
    elif verdict is not None and not verdict.lookup:
        query = ""
    elif verdict is not None and verdict.search_query.strip():
        query = verdict.search_query.strip()[:200]
    else:
        query = plain
        if len(tokenize(query)) < 2 and history:  # a bare follow-up ("why?") borrows the previous question
            query = f"{history[-2].content if len(history) >= 2 else ''} {query}"
    passages, trace = [], {"keyword": [], "meaning": []}
    if query:
        with tracing.step("library search", "RETRIEVER", **{"input.value": query}):
            passages, trace = await asyncio.to_thread(library.search_with_trace, query)  # embedding the question takes a moment
    log_event("library_search", query=query, passages=[p.id for p in passages], **trace)

    visitor = visitor_var.get()

    async def events() -> AsyncIterator[str]:
        token = request_id_var.set(request_id)  # streaming runs after the middleware returns
        visitor_token = visitor_var.set(visitor)
        chars = 0
        said: list[str] = []
        plays: list[list[int]] = []
        part_open = False
        limit, cut_off = ReplyLimiter(settings.max_reply_tokens, settings.max_sentence_tokens), False
        held = ""  # for less than a bar, text written before the tool is called waits, and is dropped if the app has its own answer

        waiting = (soggy, soggy["label"], soggy["config"]["playback"] != "sequence") if soggy else None  # what Soggy Notes would play

        by_root = False  # three or more notes, each played against the lowest

        about_piece = verdict is not None and (verdict.soggy_from_piece or bool(asked_bars) or app_wrote(last_reply) or (not verdict.soggy_pattern and about_this_piece(req.message)))

        def new_paragraph() -> str:
            """What goes before words of the app's own, so they don't run into the model's last sentence."""
            before = "".join(said)
            return "\n\n" if before.strip() and not before.endswith("\n\n") else ""

        def estimate() -> list[str]:
            """The line that goes with every answer about the modes of this piece, unless the reply already has it."""
            reply = "".join(said)
            if not (about_piece and asks_about_modes(req.message) and asks_about_modes(reply)) or "high-level estimate" in reply:
                return []
            said.append(("" if reply.endswith("\n\n") else "\n\n") + ESTIMATE)
            return [_sse({"type": "text", "text": said[-1]})]

        def asks() -> list[str]:
            """The end of the reply: the question, then what the browser opens if they say yes."""
            if not waiting:
                return []
            r, label, together = waiting
            in_row = len(r.get("steps") or []) > 1
            several = in_row or len(r["config"].get("modes") or r["config"].get("intervals") or []) > 1
            how = ("one after the other" if in_row else "with each note played against the root" if by_root else "" if r["config"]["pattern"] == "interval" and not together else "with the notes together" if together else "one note at a time")
            said.append(("" if "".join(said).endswith("\n\n") else "\n\n") + offer([h.content for h in history if h.role == "assistant"], several, how))
            return [_sse({"type": "text", "text": said[-1]}), _sse({"type": "soggy", "url": r["url"], "origin": r["origin"], "config": r["config"], "label": label,
                                                                             **({"steps": r["steps"]} if in_row else {})})]

        try:
            if named_reply:
                said.append(named_reply + "\n\n")
                yield _sse({"type": "text", "text": said[-1]})
            if passages:
                yield _sse({"type": "sources", "sources": sources_of(passages)})
            if direct_reply:  # worked out from the notes, so no model is asked to guess it
                said.append(direct_reply)
                yield _sse({"type": "text", "text": direct_reply})
                for line in asks():
                    yield line
                yield _sse({"type": "done"})
                log_event("chat_complete", reply_chars=len(direct_reply), direct=True)
                return
            async for event in llm.chat(req.analysis, history, req.message, "\n\n".join(b for b in (soggy_note, bars, format_library(passages) or nothing_found(query)) if b), may_play):  # bars + theory passages
                if event[0] == "cut_off":
                    cut_off = True
                elif event[0] == "soggy" and waiting and soggy:
                    continue  # the app has already worked out what to play
                elif event[0] == "soggy":
                    asked = dict(event[1])
                    title, say = asked.pop("title"), asked.pop("say", "")
                    together = asked_together(req.message) or (asked["pattern"] == "arpeggio" and not asked.pop("separate", False) and not asked_separate(req.message))
                    asked.pop("separate", None)
                    if asked["pattern"] == "arpeggio":
                        say = describe_chord(title, asked["key"], int(asked["modes"][0]))
                    if opened := soggy_request(**asked, together=together, base_url=settings.soggy_notes_url):
                        log_event("soggy_notes", pattern=asked["pattern"], opened=True, label=title)
                        opened["label"] = title
                        if waiting:  # the next of several, to play one after the other
                            opened = in_turn(waiting[0], opened)
                        waiting, by_root = (opened, opened["label"], together), "The intervals include:" in say
                        held, part_open = "", True
                        if say:
                            said.append(new_paragraph() + say + "\n\n")
                            chars += len(said[-1])
                            yield _sse({"type": "text", "text": said[-1]})
                elif event[0] == "answer":  # the app's own words are the whole reply
                    said.append(new_paragraph() + event[1])
                    held, chars = "", chars + len(said[-1])
                    yield _sse({"type": "text", "text": said[-1]})
                    break
                elif part and not part_open and event[0] == "text":
                    held += event[1]
                elif event[0] == "play":
                    if limit.full:
                        continue
                    plays.append([event[1], event[2]])
                    yield _sse({"type": "play", "first": event[1], "last": event[2]})
                elif text := limit.feed(event[1]):  # past the limit the rest is read but not shown, so its cost is still counted
                    chars += len(text)
                    said.append(text)
                    yield _sse({"type": "text", "text": text})
            if text := limit.feed(held) + limit.finish(cut_off):
                chars += len(text)
                said.append(text)
                yield _sse({"type": "text", "text": text})
            for line in estimate() + asks():
                yield line
            yield _sse({"type": "done"})
            log_event("chat_complete", reply_chars=chars, limit_reached=limit.full, model_cut_off=cut_off)
        except AppError as err:
            log_event("chat_error", logging.WARNING, code=err.code.value, reply_chars=chars, **why(err))
            yield _sse({"type": "error", **err.to_dict(request_id, PRODUCTION)["error"]})
        except Exception:  # noqa: BLE001
            logging.getLogger("meetthemusic").exception("chat_stream_failed", extra={"event": "chat_stream_failed"})
            yield _sse({"type": "error", "code": "INTERNAL", "message": "The reply stopped unexpectedly.",
                        "request_id": request_id})
        finally:
            # Every reply is logged as it was sent, whether it finished, was stopped by the visitor or failed part-way.
            tracing.note(input=req.message, output=_clip("".join(said)))
            log_event("model_output", call="chat", text=_clip("".join(said)), plays=plays, soggy=(soggy or {}).get("label"))
            visitor_var.reset(visitor_token)
            request_id_var.reset(token)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


# --- A photo that was turned down -----------------------------------------------------------


OLD_SONG = "This song was saved by an earlier version of the app, so I can't change it. Add the photo again and I can."


async def _one_event(event: dict[str, Any]) -> AsyncIterator[str]:
    yield _sse(event)
    yield _sse({"type": "done"})


def _sse_reply(events: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(events, media_type="text/event-stream", headers={"Cache-Control": "no-store"})


async def _open_anyway(weak: list[Weak]) -> AsyncIterator[str]:
    """They asked for it all the same: it opens, with what will be wrong."""
    log_event("open_anyway", weak={w.category: w.score for w in weak})
    yield _sse({"type": "text", "text": f"Opening it. Expect mistakes in: {confidence.named(weak)}."})
    yield _sse({"type": "open_anyway"})
    yield _sse({"type": "done"})


async def _talk_about_it(llm, req: ChatRequest, weak: list[Weak], history: list[ChatTurn]) -> AsyncIterator[str]:
    """Why the photo was turned down, in the model's words from the app's facts. It isn't said that the page can be opened or changed unless they ask."""
    request_id, visitor = request_id_var.get(), visitor_var.get()
    note = TURNED_DOWN_NOTE.format(least=round(settings.min_score), weak="\n".join(f"- {w.label}: about {w.score:.0f}% sure; {w.why}" for w in weak))

    async def events() -> AsyncIterator[str]:
        tokens = request_id_var.set(request_id), visitor_var.set(visitor)  # streaming runs after the middleware returns
        limit, said = ReplyLimiter(settings.max_reply_tokens, settings.max_sentence_tokens), []
        try:
            cut_off = False
            # Only the reasons go to the model: what was read of the music is what couldn't be trusted.
            async for event in llm.chat(Analysis(turned_down=weak), history, req.message, note, ()):
                if event[0] == "cut_off":
                    cut_off = True
                elif event[0] == "text" and (text := limit.feed(event[1])):
                    said.append(text)
                    yield _sse({"type": "text", "text": text})
            said.append(limit.finish(cut_off))
            yield _sse({"type": "text", "text": said[-1]})
            yield _sse({"type": "done"})
            log_event("chat_complete", reply_chars=len("".join(said)), turned_down=[w.category for w in weak])
        except AppError as err:
            log_event("chat_error", logging.WARNING, code=err.code.value, **why(err))
            yield _sse({"type": "error", **err.to_dict(request_id, PRODUCTION)["error"]})
        except Exception:  # noqa: BLE001
            logging.getLogger("meetthemusic").exception("chat_stream_failed", extra={"event": "chat_stream_failed"})
            yield _sse({"type": "error", "code": "INTERNAL", "message": "The reply stopped unexpectedly.", "request_id": request_id})
        finally:
            tracing.note(input=req.message, output=_clip("".join(said)))
            log_event("model_output", call="chat", text=_clip("".join(said)), turned_down=True)
            visitor_var.reset(tokens[1])
            request_id_var.reset(tokens[0])

    async for line in events():
        yield line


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
        if path in PHOTO_PATHS + MUSIC_PATHS:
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
            if scope["path"] in PHOTO_PATHS:
                err = AppError(ErrorCode.IMAGE_TOO_LARGE, f"The image is larger than {settings.max_upload_mb:g} MB.")
            else:
                err = AppError(ErrorCode.REQUEST_TOO_LARGE, f"That request is larger than {limit // 1024} KB.")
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


app.add_middleware(BodyLimit)  # runs before everything but the tracing
app.add_middleware(tracing.TraceRequests)  # added last, so it runs first and sees the whole answer go out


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
