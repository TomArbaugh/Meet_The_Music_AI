"""Private Phoenix copies: one visitor, one Phoenix, deleted after IDLE_S without use.

  Meet the Music (holds KEEPER_KEY)   POST /v1/traces: each chat message, with the key the visitor's browser made for itself
  the visitor's browser               POST /open with that key, which becomes a cookie; then /go, which shows their chat, and Phoenix's pages, to look at only

Chats wait here, in memory, from the first message. Only when their visitor asks to see them do they go into a Phoenix: a process with a folder of its
own, reachable only through here. COPIES of them are kept running and empty, so that it opens at once; one is used by one visitor only, then deleted.
Keys are kept only as a hash.

What counts as use: a trace that arrives (a chat), and a click, key press, touch or scroll in a Phoenix tab that is being looked at (use.html says so, at
/keeper/used). Nothing else does. An open tab, a page that loads itself again and Phoenix's own refreshing all pass through without resetting the time.
Chats nobody asked for are deleted after the same time. After LONGEST_S a copy ends whatever happens, so a script that fakes clicks can't hold a place.
"""
from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs

import httpx
from graphql import OperationDefinitionNode, OperationType, parse
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

KEY = os.environ["KEEPER_KEY"]
COPIES = int(os.environ.get("COPIES", "2"))
IDLE_S = float(os.environ.get("IDLE_S", 31 * 60))
LONGEST_S = float(os.environ.get("LONGEST_S", 4 * 3600))
START_S = float(os.environ.get("START_S", 180))
CHECK_S = float(os.environ.get("CHECK_S", 5))
AGAIN_S = float(os.environ.get("AGAIN_S", 60))  # before another try, when a Phoenix didn't start
FROM = {o.strip() for o in os.environ.get("OPEN_FROM", "https://meetthemusic.live").split(",")}  # the sites that may hand over a key
COOKIE = "__Host-phoenix-copy"
MAX_TRACE, MAX_QUERY = 5_000_000, 200_000
MAX_WAITING, MAX_ONE = 30_000_000, 6_000_000  # bytes of chats in memory, packed: everybody's together and one visitor's. The oldest go first
CLOSED = ("/v1", "/mcp", "/auth", "/oauth2", "/agents", "/chat", "/keeper")
A_KEY, A_CHAT = re.compile(r"[A-Za-z0-9_-]{43}"), re.compile(r"[A-Za-z0-9-]{8,64}")
assert len(KEY) >= 32


@dataclass
class Copy:
    hash: str  # of its visitor's key; empty while it waits for one
    port: int
    folder: Path
    process: asyncio.subprocess.Process
    began: float = field(default_factory=time.monotonic)
    used: float = field(default_factory=time.monotonic)
    ready: bool = False
    filling: asyncio.Lock = field(default_factory=asyncio.Lock)

    def left(self) -> float:
        now = time.monotonic()
        return min(IDLE_S - (now - self.used), LONGEST_S - (now - self.began))


@dataclass
class Waiting:
    """A visitor's chats that are in no Phoenix yet."""
    traces: list[bytes] = field(default_factory=list)
    used: float = field(default_factory=time.monotonic)

    def size(self) -> int:
        return sum(map(len, self.traces))


copies: dict[str, Copy] = {}
spares: list[Copy] = []  # running, empty, nobody's
waiting: dict[str, Waiting] = {}
changing = asyncio.Lock()
no_start_before = 0.0
http: httpx.AsyncClient


def say(event: str, **facts) -> None:
    print(json.dumps({"event": event, "open": len(copies), "spare": len(spares), "waiting": len(waiting), **facts}), flush=True)  # never a key, an address or a chat


def hashed(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def copy_of(key: str | None) -> Copy | None:
    """The copy this key opens, unless its time is up (it may not have been cleared away yet)."""
    copy = copies.get(hashed(key)) if key else None
    return copy if copy and copy.left() > 0 and copy.process.returncode is None else None


async def end(copy: Copy, why: str) -> None:
    if copy in spares:
        spares.remove(copy)
    else:
        copies.pop(copy.hash, None)
        waiting.pop(copy.hash, None)
    if copy.process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(copy.process.pid, signal.SIGKILL)
        await copy.process.wait()
    shutil.rmtree(copy.folder, ignore_errors=True)
    say("ended", why=why, minutes=round((time.monotonic() - copy.began) / 60, 1), folder_gone=not copy.folder.exists())


async def begin() -> None:
    """Start a Phoenix for whoever asks next."""
    port = next(p for p in range(7001, 7001 + COPIES) if p not in {c.port for c in (*copies.values(), *spares)})
    folder = Path(tempfile.mkdtemp(prefix="copy-"))
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "PYTHONPATH", "SSL_CERT_FILE") if k in os.environ}  # not KEEPER_KEY
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "phoenix.server.main", "serve", cwd=folder, start_new_session=True, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        env={**keep, "HOME": str(folder), "TMPDIR": str(folder), "PHOENIX_WORKING_DIR": str(folder), "PHOENIX_HOST": "127.0.0.1", "PHOENIX_PORT": str(port),
             "PHOENIX_GRPC_PORT": str(port + 100), "PHOENIX_ENABLE_AUTH": "false", "PHOENIX_TELEMETRY_ENABLED": "false", "PHOENIX_DISABLE_AGENT_ASSISTANT": "true",
             "PHOENIX_ENABLE_MCP_SERVER": "false", "PHOENIX_ALLOWED_SANDBOX_PROVIDERS": "NONE"})
    copy = Copy("", port, folder, process)
    spares.append(copy)
    with contextlib.suppress(OSError):  # if memory runs out, a copy goes, not this
        Path(f"/proc/{process.pid}/oom_score_adj").write_text("800")
    say("started", port=port)
    asyncio.create_task(wait_until_ready(copy))


def alive(copy: Copy) -> bool:
    return copy in spares or copies.get(copy.hash) is copy


async def wait_until_ready(copy: Copy) -> None:
    global no_start_before
    started = time.monotonic()  # copy.began moves when a visitor gets it
    while alive(copy) and copy.process.returncode is None and not copy.ready and time.monotonic() - started < START_S:
        with contextlib.suppress(httpx.HTTPError):
            copy.ready = (await http.get(f"http://127.0.0.1:{copy.port}/healthz", timeout=2)).status_code == 200
        await asyncio.sleep(0.5)
    say("ready" if copy.ready else "never_ready", seconds=round(time.monotonic() - started, 1))
    if copy.ready:
        await fill(copy)
        return
    no_start_before = time.monotonic() + AGAIN_S
    async with changing:
        if alive(copy):
            await end(copy, "didn't start")


async def fill(copy: Copy) -> None:
    """Put the chats that wait for this copy's visitor into it, in order. What can't be put in now stays for the next time."""
    async with copy.filling:
        while copy.ready and copy.hash and copies.get(copy.hash) is copy and (held := waiting.get(copy.hash)) and held.traces:
            try:
                sent = await http.post(f"http://127.0.0.1:{copy.port}/v1/traces", content=held.traces[0],
                                       headers={"content-type": "application/x-protobuf", "content-encoding": "gzip"}, timeout=10)
            except httpx.HTTPError:
                return
            if sent.status_code >= 500:
                return
            if sent.status_code != 200:
                say("trace_refused", status=sent.status_code)
            if held.traces:
                held.traces.pop(0)
        if copies.get(copy.hash) is copy and not (waiting.get(copy.hash) or Waiting()).traces:
            waiting.pop(copy.hash, None)


async def tidy() -> None:
    """End what is over, forget chats nobody asked for in time, and keep COPIES running."""
    for copy in [*copies.values(), *spares]:
        over = copy.process.returncode is not None
        if over or (copy.hash and copy.left() <= 0):
            await end(copy, "stopped by itself" if over else "time is up")
    for key in [k for k, w in waiting.items() if k not in copies and time.monotonic() - w.used > IDLE_S]:
        del waiting[key]
    while len(copies) + len(spares) < COPIES and time.monotonic() >= no_start_before:
        await begin()


async def sweep() -> None:
    while True:
        try:
            async with changing:
                await tidy()
            for copy in list(copies.values()):
                await fill(copy)
        except Exception as exc:  # noqa: BLE001 - it has to go on: it is what deletes the chats
            say("sweep_failed", error=type(exc).__name__)
        await asyncio.sleep(CHECK_S)


# ---- for Meet the Music

def from_app(request: Request) -> bool:
    return hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {KEY}".encode())


async def body_of(request: Request, most: int) -> bytes | None:
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > most:
            return None
    return bytes(body)


async def traces(request: Request) -> Response:
    if not from_app(request):
        return JSONResponse({"error": "no"}, 403)
    key = request.headers.get("x-phoenix-copy", "")
    if not A_KEY.fullmatch(key):
        return JSONResponse({"error": "no key"}, 400)
    body = await body_of(request, MAX_TRACE)
    if body is None:
        return JSONResponse({"error": "too large"}, 413)
    packed = await asyncio.to_thread(gzip.compress, body, 1)
    held = waiting.setdefault(hashed(key), Waiting())
    held.traces.append(packed)
    held.used = time.monotonic()
    while held.size() > MAX_ONE and len(held.traces) > 1:
        held.traces.pop(0)
    while len(waiting) > 1 and sum(w.size() for w in waiting.values()) > MAX_WAITING:
        del waiting[min(waiting, key=lambda k: waiting[k].used)]
        say("forgot_oldest")
    if copy := copy_of(key):
        copy.used = time.monotonic()
        asyncio.create_task(fill(copy))  # Meet the Music needn't wait for it
    return Response(status_code=200)


# ---- for the visitor's browser

def words(title: str, text: str, again: bool = False) -> str:
    """A page of our own. `again`: it looks again by itself."""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">{'<meta http-equiv="refresh" content="2">' if again else ''}<title>{title}</title>
<body style="margin:0;min-height:100vh;display:grid;place-content:center;text-align:center;font:16px/1.5 system-ui,sans-serif;background:#1a1024;color:#f4ecff;padding:1rem">
<h1 style="font-size:1.5rem">{title}</h1><p>{text}</p>
<p><a style="color:#a6f5ec" href="https://meetthemusic.live">Back to Meet the Music</a></p>"""


EXPIRED = words("Your private Phoenix has expired", "It was deleted, with the chats in it. Send a new message in the chat on Meet the Music, and that one will be here.")
NOTHING = words("No chat to show yet", "Send a message in the chat on Meet the Music first. Chats are deleted after 31 minutes without use.")
STARTING = words("Opening your chat…", "Your private Phoenix is starting. This can take half a minute.", again=True)
ARRIVING = words("Opening your chat…", "Putting your messages in.", again=True)
SAFE = {"x-frame-options": "DENY", "referrer-policy": "no-referrer", "x-content-type-options": "nosniff"}


def mine(request: Request) -> Copy | None:
    return copy_of(request.cookies.get(COOKIE))


def gone(request: Request) -> Response:
    page = request.headers.get("sec-fetch-dest") == "document" or "text/html" in request.headers.get("accept", "")
    made = HTMLResponse(EXPIRED, 410, {**SAFE, "cache-control": "no-store"}) if page else JSONResponse({"error": "expired"}, 410)
    made.delete_cookie(COOKIE, secure=True, httponly=True)
    return made


async def open_copy(request: Request) -> Response:
    """Give this visitor a Phoenix, if their chats are here and a place is free, and show them their chat in it."""
    if request.headers.get("origin") not in FROM:
        return JSONResponse({"error": "no"}, 403)
    said = {k: v[0] for k, v in parse_qs((await body_of(request, 1000) or b"").decode("latin-1")).items()}
    key, chat = said.get("key", ""), said.get("chat", "")
    if not A_KEY.fullmatch(key):
        return HTMLResponse(NOTHING, 404, {**SAFE, "cache-control": "no-store"})
    if not copy_of(key):
        async with changing:
            await tidy()  # a place may just have come free
            if not copy_of(key):
                if not (held := waiting.get(hashed(key))) or not held.traces:
                    return HTMLResponse(NOTHING, 404, {**SAFE, "cache-control": "no-store"})
                if not spares:
                    say("full")
                    return HTMLResponse(full(), 503, {**SAFE, "cache-control": "no-store"})
                copy = min(spares, key=lambda c: not c.ready)
                spares.remove(copy)
                copy.hash, copy.began, copy.used = hashed(key), time.monotonic(), time.monotonic()
                copies[copy.hash] = copy
                say("given", was_ready=copy.ready)
    if copy := copy_of(key):
        copy.used = time.monotonic()  # a real click brought them here
        asyncio.create_task(fill(copy))
    made = RedirectResponse(f"/go?chat={chat}" if A_CHAT.fullmatch(chat) else "/go", 303, SAFE)
    made.set_cookie(COOKIE, key, secure=True, httponly=True, samesite="lax", path="/")
    return made


def full() -> str:
    soonest = max(1, round(min((c.left() for c in copies.values()), default=60) / 60))
    return words("All private copies are in use", f"Your chat is safe for now. A place comes free in {soonest} minutes at the latest if its visitor has left. Then press the button again.")


async def go(request: Request) -> Response:
    """To the visitor's chat: every message with its answer, cost and time. Waits until it is in."""
    copy, chat = mine(request), request.query_params.get("chat", "")
    if not copy:
        return gone(request)
    page = {**SAFE, "cache-control": "no-store"}
    if not copy.ready:
        return HTMLResponse(STARTING, 200, page)
    if not A_CHAT.fullmatch(chat):
        return RedirectResponse("/", 303, page)
    for _ in range(12):  # Phoenix takes a moment to store what it is given
        with contextlib.suppress(httpx.HTTPError, KeyError, TypeError, ValueError):
            asked = {"query": "query($id: String!) { getProjectSessionById(sessionId: $id) { id } }", "variables": {"id": chat}}
            if (await http.post(f"http://127.0.0.1:{copy.port}/graphql", json=asked, timeout=5)).json()["data"]["getProjectSessionById"]:
                return RedirectResponse(f"/redirects/sessions/{chat}", 303, page)
        await asyncio.sleep(0.3)
    if copy.hash in waiting or time.monotonic() - copy.began < 20:
        return HTMLResponse(ARRIVING, 200, page)
    return RedirectResponse("/", 303, page)  # that chat isn't in it, but others may be


async def used(request: Request) -> Response:
    """Sent by use.html after a real click, key press, touch or scroll. The header can't be sent from another site."""
    if request.headers.get("x-really-used") != "1" or request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return JSONResponse({"error": "no"}, 403)
    if copy := mine(request):
        copy.used = time.monotonic()
        return JSONResponse({"seconds_left": round(copy.left())})
    return gone(request)


async def left(request: Request) -> Response:
    """How long is left. Asking doesn't count as use."""
    copy = mine(request)
    return JSONResponse({"seconds_left": round(copy.left())}, headers={"cache-control": "no-store"}) if copy else gone(request)


def only_looks(body: bytes) -> bool:
    """Whether a GraphQL request reads and changes nothing."""
    try:
        operations = [d for d in parse(json.loads(body)["query"]).definitions if isinstance(d, OperationDefinitionNode)]
    except Exception:  # noqa: BLE001 - whatever can't be read isn't let through
        return False
    return bool(operations) and all(d.operation is OperationType.QUERY for d in operations)


async def page(request: Request) -> Response:
    copy, path = mine(request), request.url.path
    if not copy:
        return gone(request)
    if any(path == c or path.startswith(c + "/") for c in CLOSED):
        return JSONResponse({"error": "closed"}, 403)
    body = b""
    if request.method == "POST":
        body = await body_of(request, MAX_QUERY)
        if path != "/graphql" or body is None or not only_looks(body):
            return JSONResponse({"error": "This copy is for looking only."}, 403)
    headers = {k: v for k in ("accept", "accept-encoding", "accept-language", "content-type", "if-none-match", "if-modified-since") if (v := request.headers.get(k))}
    url = httpx.URL(f"http://127.0.0.1:{copy.port}", raw_path=request.scope["raw_path"] + (b"?" + request.scope["query_string"] if request.scope["query_string"] else b""))
    try:
        answer = await http.send(http.build_request(request.method, url, content=body or None, headers=headers), stream=True)
    except httpx.HTTPError:
        return JSONResponse({"error": "not ready"}, 503)
    back = {k: v for k in ("content-type", "content-encoding", "content-length", "etag", "last-modified", "location") if (v := answer.headers.get(k))}
    back["cache-control"] = "private, max-age=3600" if path.startswith("/assets/") else "no-store"
    return StreamingResponse(answer.aiter_raw(), answer.status_code, {**back, **SAFE}, background=BackgroundTask(answer.aclose))


async def healthz(_: Request) -> Response:
    return JSONResponse({"ok": True})


@contextlib.asynccontextmanager
async def life(_):
    global http
    async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=60)) as http:
        sweeping = asyncio.create_task(sweep())
        yield
        sweeping.cancel()
        for copy in [*copies.values(), *spares]:
            await end(copy, "the server stops")


app = Starlette(lifespan=life, routes=[
    Route("/healthz", healthz), Route("/v1/traces", traces, methods=["POST"]),
    Route("/open", open_copy, methods=["POST"]), Route("/go", go), Route("/keeper/used", used, methods=["POST"]), Route("/keeper/left", left), Route("/{path:path}", page, methods=["GET", "HEAD", "POST"])])
