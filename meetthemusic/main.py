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

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from .analysis import Analysis, Playback, analyze
from .config import Settings, get_settings
from .soggynotes import ESTIMATE, named_interval, about_this_piece, asks_why, chord_modes, named_arpeggio, offer, accepts_measure, summarize_chord_modes, app_wrote, describe_chord, asked_separate, asked_together, build_request as soggy_request, asks_about_modes, bar_modes, describe_bar_modes, home_major_of, key_named, same_notes, summarize_bar_modes, asks_for_every_mode, MODE_NAMES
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
from . import lines, progress, stock, trace
from .layout import Layout, apply_layout, fitting_time, from_reading as layout_from_reading
from .barfix import drop_false_endings, drop_filler, pad_short_bars
from .pagecheck import PhotoFault
from .pagecheck import check as check_photo, joined_staves
from .prepare import printed_text
from .lines import drop_extra_bars, fit, line_bars, place_chords
from .notices import warn
from .systems import count_bars, read_by_systems, refill_short_bars, read_solo_and_piano, read_solo_line, replace_solo_part
from .prompts import OFF_TOPIC_REPLY
from .reply_limit import ReplyLimiter, without_notes
from .signing import sign, verify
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
MULTIPART_OVERHEAD = 256 * 1024  # form boundaries and headers around an uploaded file
library = Library.load(embeddings=settings.embeddings, aws_region=settings.aws_region, titan_model=settings.titan_embed_model)  # Open Music Theory passages; empty (and harmless) if kb/omt2.jsonl is missing
log_event("library_loaded", passages=len(library.passages))
log_event("server_started", env=settings.env, llm_provider=settings.llm_provider, vision_model=settings.vision_model, chat_model=settings.chat_model,
          embeddings=settings.embeddings, soggy_notes=settings.soggy_notes_url, log_dir=settings.log_dir or None)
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


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "llm_provider": settings.llm_provider, "client_log": CLIENT_LOG}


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


async def _read_upload(file: UploadFile, s: Settings) -> bytes:
    limit = int(s.max_upload_mb * 1024 * 1024)
    data = await file.read(limit + 1)  # never buffer more than the limit
    if len(data) > limit:
        raise AppError(ErrorCode.IMAGE_TOO_LARGE, f"The image is larger than {s.max_upload_mb:g} MB.")
    return data


@app.post("/api/analyze", response_model=AnalyzeResponse)
async def analyze_photo(image: Annotated[UploadFile, File(description="Photo of sheet music")],
                        anyway: Annotated[bool, Form(description="Read the photo even if it should be retaken")] = False,
                        stream: Annotated[bool, Form(description="Answer in lines of JSON: how the reading is going, then the result")] = False):
    trace.begin(settings.log_dir)
    log_event("upload", content_type=image.content_type, size_bytes=image.size)
    budget.check_song()  # this visitor's songs for the day (and a pause if the totals can't be read)
    check_declared_type(image.content_type, image.filename)
    data = await _read_upload(image, settings)
    if stream:
        now = progress.begin()
        return StreamingResponse(_with_progress(_read_photo(data, anyway), now), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})
    return await _read_photo(data, anyway)


PROGRESS_EVERY_S = 2.0
LONGEST_READING_S = 180.0  # a photo that isn't read by then needs a better picture (Lambda's own limit, in deploy/template.yaml, is a little longer)
_stopping: set[asyncio.Task] = set()  # readings that were stopped and are winding down


async def _with_progress(reading, now: progress.Progress) -> AsyncIterator[str]:
    """One line of JSON every two seconds while the photo is read ({"progress": ...}), then {"result": ...} or {"error": ...}. If the person
    goes away or stops it, or it isn't done in three minutes, the reading is stopped too."""
    task = asyncio.create_task(reading)
    try:
        while not task.done():
            state = now.state()
            yield json.dumps({"progress": {**state, "left": round(max(LONGEST_READING_S - state["elapsed"], 0), 1)}}) + "\n"
            await asyncio.wait({task}, timeout=PROGRESS_EVERY_S)
            if not task.done() and now.state()["elapsed"] >= LONGEST_READING_S:
                err = AppError(ErrorCode.OMR_TIMEOUT, "This photo couldn't be read in 3 minutes. Please take a better picture: closer, flat and in even light.")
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


async def _read_photo(data: bytes, anyway: bool) -> AnalyzeResponse:
    with timed("validate_image") as log:
        norm = await run_in_threadpool(validate_and_normalize, data, settings)
        log.update(sha256=norm.sha256, format=norm.original_format, size=list(norm.original_size))
    warnings: list[str] = []
    if settings.check_photos:
        with timed("check_photo") as log:
            try:
                checked_photo = await run_in_threadpool(check_photo, norm.image, norm.full, anyway)
            except PhotoFault as fault:  # before it counts as one of the visitor's songs, and before any model is paid for
                log.update(retake=str(fault))
                raise AppError(ErrorCode.RETAKE_PHOTO, f"{fault}.") from None
            log.update(fixes=len(checked_photo.fixed), notes=len(checked_photo.notes))
            norm.image = checked_photo.image
            for kind, detail in checked_photo.fixed + checked_photo.notes:
                warn(warnings, kind, detail)
    norm.full = None  # a full-size photo is large, and nothing after this needs it
    budget.count_song()  # a real image: it counts, whether or not it turns out to be sheet music

    reading: VisionReading | None = None
    turned = False  # the page was turned over before Claude read it
    flip_hint: bool | None = None  # for the note reader: is the photo upside down? None means unsure, so it reads the page both ways up
    if settings.llm_provider == "none":
        warn(warnings, "Chord symbols and titles unavailable", "no AI model is configured on this server")
    elif not getattr(get_llm(), "supports_vision", True):
        warn(warnings, "Chord symbols and titles unavailable", "the local model can't see images, so only the notes were read")
    else:
        with timed("vision") as log:
            upright = await run_in_threadpool(lambda: rotate(norm.image, axis_candidates(norm.image)[0]))
            checked = await _is_upside_down(upright)
            log_event("orientation", upside_down=checked)
            if checked:
                turned = True
                upright = await run_in_threadpool(rotate, upright, 180)
            try:
                reading = await get_llm().vision(await run_in_threadpool(to_jpeg_bytes, upright))
                if checked is None:
                    flip_hint = turned = reading.upside_down  # no quick check: Claude read the page as it came, and says which way up it was
                else:
                    flip_hint = None if reading.upside_down else turned  # the full reading disagrees with the quick check
                log_event("model_output", call="vision", output=_clip(reading.model_dump_json()))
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
            raise AppError(ErrorCode.NOT_SHEET_MUSIC, "This photo doesn't look like sheet music.")
    progress.page_read()
    apart = reading is not None and bool(reading.solo_line)  # the solo and the piano are read apart, one line at a time
    progress.expect(80 if apart else 25, reread=apart)

    omr = None
    split = None
    if reading is not None and reading.solo_line:
        # A solo line above the piano: the page is cut along clean lines into the solo and the piano of every system, and each is
        # read on its own. If the pieces don't line up (the same number of bars in both), the whole page is read the usual way.
        turn = axis_candidates(norm.image)[0] + (180 if turned else 0)
        upright_page = await run_in_threadpool(rotate, norm.image, turn)
        beats = _bar_beats(reading)
        with timed("omr_split") as log:
            split = await run_in_threadpool(read_solo_and_piano, upright_page, settings, reading.clef or "bass", beats)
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
        if reading and reading.staves_per_system == 1:
            homr_args["page_layout"] = {"clef": reading.clef, "sharps": reading.key_sharps}
        if omr is None:
            omr = await run_in_threadpool(
                lambda: read_music(norm.image, settings, flip_hint, **homr_args)
            )
            log.update(rotation=omr.rotation, staffs=omr.staffs, attempts=len(omr.attempts))
    if await _settle_key(reading, omr):  # every note that carries the key's sharps or flats depends on it
        homr_args["page_layout"] = {"clef": reading.clef, "sharps": reading.key_sharps}
        with timed("omr_again") as log:
            omr = await run_in_threadpool(lambda: read_music(norm.image, settings, flip_hint, **homr_args))
            log.update(sharps=reading.key_sharps)

    musicxml = omr.musicxml
    await run_in_threadpool(_first_facts, musicxml, omr)
    await run_in_threadpool(trace.stage, "first-reading", musicxml, split=split is not None)
    seen = getattr(omr, "printed", None)
    if seen and (seen["clef"], seen["sharps"]) != (reading.clef, reading.key_sharps):
        # homr saw the clef and key printed at the start of the music: its reading of them is used, not Claude's.
        log_event("printed_layout", clef=seen["clef"], sharps=seen["sharps"], claude_clef=reading.clef, claude_sharps=reading.key_sharps)
        reading.clef, reading.key_sharps = seen["clef"], seen["sharps"]
    page_image = omr.upright_image
    if reading is not None and reading.solo_line and split is None:
        # homr misses the solo staff (heavy ledger lines); each solo band is cut out, read alone and put back in order
        expected = await run_in_threadpool(count_bars, musicxml)  # the piano's bars as read, which the solo line must match
        solo = await run_in_threadpool(read_solo_line, page_image, settings, reading.clef or "bass", _bar_beats(reading))
        if solo is not None and solo[1] == expected:
            musicxml = await run_in_threadpool(replace_solo_part, musicxml, solo[0])
            await run_in_threadpool(trace.stage, "solo-replaced", musicxml)
            warn(warnings, "Solo line read separately", f"{solo[1]} bars")
        else:
            # A solo line with a different number of bars would drift away from the piano, so the first reading stays.
            warn(warnings, "Solo line couldn't be read separately", f"separate reading had {solo[1] if solo else 'nothing'}, the page has {expected} bars")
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
        counted = await _check_bar_count(musicxml, reading, page_image, warnings, seen)
        if counted is not musicxml:
            musicxml, read_by_line = counted, True
            await run_in_threadpool(trace.stage, "line-by-line", musicxml)
    if reading is not None and reading.staves_per_system == 1 and not reading.solo_line and not read_by_line:
        progress.expect(25)
        try:
            with timed("short_bars"):
                musicxml, filled = await run_in_threadpool(refill_short_bars, musicxml, page_image, settings, _bar_beats(reading), seen, gone_lines)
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
    layout = layout_from_reading(reading) if reading is not None else None
    if layout is not None:
        # The layout (clef, key and time signature) is what Claude read from the photo; the note reader only supplies the notes.
        musicxml, layout_notes = await run_in_threadpool(apply_layout, musicxml, layout)
        if layout_notes:
            warn(warnings, "Layout set from the printed page", "; ".join(layout_notes))
            await run_in_threadpool(trace.stage, "layout", musicxml, notes=layout_notes)
    # A bar that is too short, and could not be re-read to fit, gets a rest so the bars after it start in the right place.
    musicxml, padded, too_long = await run_in_threadpool(pad_short_bars, musicxml)
    trace.fact(bars_padded=padded, bars_long=too_long)
    if padded:
        await run_in_threadpool(trace.stage, "short-bars-filled", musicxml, padded=padded, too_long=too_long)
    if padded:
        warn(warnings, "Short bars filled with rests", f"{padded} bars were short and could not be read to fit")
    if too_long:
        warn(warnings, "Some bars are too long", f"{too_long} bars are longer than the time signature")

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
                analyze, musicxml, chords, reading.titles if reading else None, omr.rotation, page_text,
                bool(reading and reading.solo_line), sure, reading.key_sharps if reading else None,
            )
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AppError(ErrorCode.ANALYSIS_FAILED, "The music was read but couldn't be analyzed.") from exc
        result.warnings = warnings + result.warnings
        log.update(measures=result.measures, quality=result.quality, key=result.estimated_key, key_signature=result.key_signature,
                   time_signatures=result.time_signatures, clefs=result.clefs, notes=result.notes, rests=result.rests,
                   chords=len(result.chords), warnings=len(result.warnings), warning_kinds=result.warnings)
    await run_in_threadpool(trace.stage, "shown", merged_xml)
    await run_in_threadpool(trace.report, merged_xml, result, playback)

    return AnalyzeResponse(
        request_id=request_id_var.get(),
        analysis=result,
        signature=sign(result, settings.signing_secret),
        musicxml=merged_xml,
        playback=playback,
        preview_jpeg=base64.b64encode(
            await run_in_threadpool(to_jpeg_bytes, omr.upright_image, 2000, 82)
        ).decode("ascii"),
    )


def _first_facts(musicxml: str, omr: OmrResult) -> None:
    """What homr read as the opening clef, key and time, before anything is changed (for the report)."""
    try:
        staves = [trace.summary(s) for s in trace.outline(musicxml)]
        trace.fact(homr_clef=[s["clefs"][0][2] if s["clefs"] else None for s in staves], homr_sharps=[s["keys"][0][1] if s["keys"] else None for s in staves],
                   homr_times=[s["times"][0][1] if s["times"] else None for s in staves], homr_printed=omr.printed and {"clef": omr.printed["clef"], "sharps": omr.printed["sharps"]})
    except Exception as exc:  # noqa: BLE001 - a log must not stop a reading
        log_event("trace_failed", step="first-facts", error=str(exc)[:200])


ORIENTATION_WAIT_S = 22.0  # two tries of 10 seconds, whichever model is used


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


async def _check_bar_count(musicxml: str, reading, image, warnings: list[str], printed: dict | None = None) -> str:
    """Claude counted the bars on the page. If the first reading found a different number, or changed clef part-way, the page is read again line
    by line and put back together, unless nearly every bar of the first reading already adds up (more homr runs: a minute or more). The
    reading with more bars that add up is kept; Claude's count only settles a near tie."""
    expected = reading.measures
    layout = layout_from_reading(reading)
    bar_beats = _bar_beats(reading)
    first = await run_in_threadpool(count_bars, musicxml)
    one_staff = reading.staves_per_system in (None, 1) and not reading.solo_line
    one = await run_in_threadpool(fit, musicxml, layout.clef)
    why = lines.needs_second_look(one, reading.bars_per_line, expected) if one_staff else ""
    log_event("bar_count", expected=expected, first_reading=first, printed_lines=reading.bars_per_line, first_lines=one.lines, bars_that_fit=round(one.share, 2),
              second_look=why or None)
    if not why:
        if first != expected and not reading.solo_line:  # Claude's count is unreliable with a solo line above the piano
            warn(warnings, "Bar count differs from the page", f"Claude counted {expected}, the reading found {first}")
        return musicxml
    progress.expect(60, reread=True)
    try:
        result = await run_in_threadpool(read_by_systems, image, settings, bar_beats, None, layout.clef, reading.clef_first_line_only, printed, (len(one.lines), len(reading.lines)))
    except AppError as err:
        log_event("systems_failed", error=err.code.value)
        result = None
    if result is not None:
        result.musicxml, extra = await run_in_threadpool(drop_extra_bars, result.musicxml, reading.bars_per_line)
        result.bars -= len(extra)
        two = await run_in_threadpool(fit, result.musicxml, layout.clef)
        kept = "second" if lines.better(one, two, expected) else "first"
        log_event("readings_compared", kept=kept, expected=expected, extra_dropped=extra, first=[one.bars, one.good, one.bad, one.notes],
                  second=[two.bars, two.good, two.bad, two.notes], columns="bars, good bars, wrong bars, notes")
    if result is None or kept == "first":
        warn(warnings, "Bar count differs from the page" if first != expected else "First reading kept",
             f"Claude counted {expected}, the first reading found {first}; reading line by line was not better")
        return musicxml
    log_event("bar_count_fixed", expected=expected, first_reading=first, by_systems=result.bars, order_ok=result.order_ok)
    note = (f"The first reading found {first} bars and Claude counted {expected} on the page ({why}), so the page was read one system at a time "
            f"({len(result.pieces)} crops, numbered top to bottom, put back in order: {'checked' if result.order_ok else 'ORDER CHECK FAILED'}). "
            f"That gave {result.bars} bars.")
    if result.dropped:
        note += f" Crop(s) {', '.join(map(str, result.dropped))} held no full bar and were left out."
    if result.bars != expected:
        note += f" Check the bars against your page (expected {expected})."
    warn(warnings, "Page read system by system", note)
    return result.musicxml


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
    log_event("chat_request", chars=len(req.message), turns=len(req.history), measures=req.analysis.measures, chords_lined_up=req.analysis.chords_aligned,
              asked=None if PRODUCTION else req.message)  # in production what a visitor types is not logged

    history = [ChatTurn(role=t.role, content=without_notes(t.content) if t.role == "assistant" else t.content) for t in req.history]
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
    named, named_reply = None if accepted else named_arpeggio(req.message, guess[0] if guess else None, small), ""
    if named:
        together = asked_together(req.message) or not (named.get("separate") or asked_separate(req.message))
        soggy = soggy_request("arpeggio", named["key"], [], named["modes"], together, settings.soggy_notes_url)
        named_reply = describe_chord(named["title"], named["key"], int(named["modes"][0]))
        log_event("soggy_notes", pattern="arpeggio", opened=bool(soggy), label=named["title"])
    if soggy:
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
        kind = "those intervals from that note" if soggy["config"]["pattern"] == "interval" else "that chord" if named_reply else "those modes and no others, by those names, in that key"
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
            several = len(r["config"].get("modes") or r["config"].get("intervals") or []) > 1
            how = ("with each note played against the root" if by_root else "" if r["config"]["pattern"] == "interval" and not together else "with the notes together" if together else "one note at a time")
            said.append(("" if "".join(said).endswith("\n\n") else "\n\n") + offer([h.content for h in history if h.role == "assistant"], several, how))
            return [_sse({"type": "text", "text": said[-1]}), _sse({"type": "soggy", "url": r["url"], "origin": r["origin"], "config": r["config"], "label": label})]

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
                elif event[0] == "soggy" and waiting:
                    continue  # one offer per reply
                elif event[0] == "soggy":
                    asked = dict(event[1])
                    title, say = asked.pop("title"), asked.pop("say", "")
                    together = asked_together(req.message) or (asked["pattern"] == "arpeggio" and not asked.pop("separate", False) and not asked_separate(req.message))
                    asked.pop("separate", None)
                    if asked["pattern"] == "arpeggio":
                        say = describe_chord(title, asked["key"], int(asked["modes"][0]))
                    if opened := soggy_request(**asked, together=together, base_url=settings.soggy_notes_url):
                        log_event("soggy_notes", pattern=asked["pattern"], opened=True, label=title)
                        waiting, by_root = (opened, title, together), "The intervals include:" in say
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
