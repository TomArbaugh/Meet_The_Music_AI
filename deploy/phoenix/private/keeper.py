"""Private Phoenix copies: one visitor, one Phoenix, deleted after IDLE_S without use.

  Meet the Music (holds KEEPER_KEY)   POST /keeper/start, /keeper/status, /v1/traces
  the visitor's browser               POST /open with the copy's key, which becomes a cookie; then Phoenix's pages, to look at only

A copy is a Phoenix process with a folder of its own, reachable only through here. Its key is made here and kept only as a hash.

What counts as use: a trace that arrives (a chat), and a click, key press, touch or scroll in a Phoenix tab that is being looked at (use.html says so, at
/keeper/used). Nothing else does. An open tab, a page that loads itself again and Phoenix's own refreshing all pass through without resetting the time.
After LONGEST_S a copy ends whatever happens, so a script that fakes clicks can't hold a place.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import shutil
import signal
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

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
FROM = {o.strip() for o in os.environ.get("OPEN_FROM", "https://meetthemusic.live").split(",")}  # the sites that may hand over a key
COOKIE = "__Host-phoenix-copy"
MAX_TRACE, MAX_QUERY = 5_000_000, 200_000
CLOSED = ("/v1", "/mcp", "/auth", "/oauth2", "/agents", "/chat", "/keeper")
assert len(KEY) >= 32


@dataclass
class Copy:
    hash: str
    visitor: str
    port: int
    folder: Path
    process: asyncio.subprocess.Process
    began: float = field(default_factory=time.monotonic)
    used: float = field(default_factory=time.monotonic)
    ready: bool = False

    def left(self) -> float:
        now = time.monotonic()
        return min(IDLE_S - (now - self.used), LONGEST_S - (now - self.began))


copies: dict[str, Copy] = {}
changing = asyncio.Lock()
http: httpx.AsyncClient


def say(event: str, **facts) -> None:
    print(json.dumps({"event": event, "open": len(copies), **facts}), flush=True)  # never a key, an address or a chat


def hashed(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def copy_of(key: str | None) -> Copy | None:
    """The copy this key opens, unless its time is up (it may not have been cleared away yet)."""
    copy = copies.get(hashed(key)) if key else None
    return copy if copy and copy.left() > 0 and copy.process.returncode is None else None


async def end(copy: Copy, why: str) -> None:
    copies.pop(copy.hash, None)
    if copy.process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(copy.process.pid, signal.SIGKILL)
        await copy.process.wait()
    shutil.rmtree(copy.folder, ignore_errors=True)
    say("ended", why=why, minutes=round((time.monotonic() - copy.began) / 60, 1), folder_gone=not copy.folder.exists())


async def begin(visitor: str) -> str:
    key = secrets.token_urlsafe(32)
    port = next(p for p in range(7001, 7001 + COPIES) if p not in {c.port for c in copies.values()})
    folder = Path(tempfile.mkdtemp(prefix="copy-"))
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "PYTHONPATH", "SSL_CERT_FILE") if k in os.environ}  # not KEEPER_KEY
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "phoenix.server.main", "serve", cwd=folder, start_new_session=True, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        env={**keep, "HOME": str(folder), "TMPDIR": str(folder), "PHOENIX_WORKING_DIR": str(folder), "PHOENIX_HOST": "127.0.0.1", "PHOENIX_PORT": str(port),
             "PHOENIX_GRPC_PORT": str(port + 100), "PHOENIX_ENABLE_AUTH": "false", "PHOENIX_TELEMETRY_ENABLED": "false", "PHOENIX_DISABLE_AGENT_ASSISTANT": "true",
             "PHOENIX_ENABLE_MCP_SERVER": "false", "PHOENIX_ALLOWED_SANDBOX_PROVIDERS": "NONE"})
    copy = copies[hashed(key)] = Copy(hashed(key), visitor, port, folder, process)
    with contextlib.suppress(OSError):  # if memory runs out, a copy goes, not this
        Path(f"/proc/{process.pid}/oom_score_adj").write_text("800")
    say("started", port=port)
    asyncio.create_task(wait_until_ready(copy))
    return key


async def wait_until_ready(copy: Copy) -> None:
    while copy.hash in copies and not copy.ready and time.monotonic() - copy.began < START_S:
        with contextlib.suppress(httpx.HTTPError):
            copy.ready = (await http.get(f"http://127.0.0.1:{copy.port}/healthz", timeout=2)).status_code == 200
        await asyncio.sleep(0.5)
    say("ready" if copy.ready else "never_ready", seconds=round(time.monotonic() - copy.began, 1))
    if not copy.ready and copy.hash in copies:
        await end(copy, "didn't start")


async def sweep() -> None:
    while True:
        await asyncio.sleep(CHECK_S)
        for copy in list(copies.values()):
            if copy.process.returncode is not None or copy.left() <= 0:
                async with changing:
                    if copy.hash in copies and (copy.process.returncode is not None or copy.left() <= 0):
                        await end(copy, "stopped by itself" if copy.process.returncode is not None else "time is up")


# ---- for Meet the Music

def from_app(request: Request) -> bool:
    return hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {KEY}".encode())


async def start(request: Request) -> Response:
    if not from_app(request):
        return JSONResponse({"error": "no"}, 403)
    visitor = str((await request.json()).get("visitor", ""))[:64]
    async with changing:
        for copy in [c for c in copies.values() if c.left() <= 0 or c.process.returncode is not None]:
            await end(copy, "time is up")
        if visitor and any(c.visitor == visitor for c in copies.values()):
            return JSONResponse({"error": "yours"}, 409)
        if len(copies) >= COPIES:
            say("full")
            return JSONResponse({"error": "full"}, 503)
        return JSONResponse({"key": await begin(visitor)}, 201)


async def status(request: Request) -> Response:
    if not from_app(request):
        return JSONResponse({"error": "no"}, 403)
    copy = copy_of(request.headers.get("x-phoenix-copy"))
    return JSONResponse({"state": "gone"} if not copy else {"state": "ready" if copy.ready else "starting", "seconds_left": round(copy.left())})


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
    copy = copy_of(request.headers.get("x-phoenix-copy"))
    if not copy or not copy.ready:
        return JSONResponse({"error": "gone" if not copy else "starting"}, 410 if not copy else 503)
    body = await body_of(request, MAX_TRACE)
    if body is None:
        return JSONResponse({"error": "too large"}, 413)
    copy.used = time.monotonic()
    sent = await http.post(f"http://127.0.0.1:{copy.port}/v1/traces", content=body, headers={"content-type": "application/x-protobuf"}, timeout=10)
    return Response(status_code=sent.status_code)


# ---- for the visitor's browser

EXPIRED = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Phoenix has expired</title>
<body style="margin:0;min-height:100vh;display:grid;place-content:center;text-align:center;font:16px/1.5 system-ui,sans-serif;background:#1a1024;color:#f4ecff;padding:1rem">
<h1 style="font-size:1.5rem">Your private Phoenix has expired</h1><p>It was deleted, with the chats in it. You can start a new one from the chat on Meet the Music.</p>
<p><a style="color:#a6f5ec" href="https://meetthemusic.live">Back to Meet the Music</a></p>"""
SAFE = {"x-frame-options": "DENY", "referrer-policy": "no-referrer", "x-content-type-options": "nosniff"}


def mine(request: Request) -> Copy | None:
    return copy_of(request.cookies.get(COOKIE))


def gone(request: Request) -> Response:
    page = request.headers.get("sec-fetch-dest") == "document" or "text/html" in request.headers.get("accept", "")
    made = HTMLResponse(EXPIRED, 410, {**SAFE, "cache-control": "no-store"}) if page else JSONResponse({"error": "expired"}, 410)
    made.delete_cookie(COOKIE, secure=True, httponly=True)
    return made


async def open_copy(request: Request) -> Response:
    if request.headers.get("origin") not in FROM:
        return JSONResponse({"error": "no"}, 403)
    body = await body_of(request, 1000)
    key = (body or b"").decode("latin-1").removeprefix("key=")
    if not copy_of(key):
        return gone(request)
    made = RedirectResponse("/", 303, SAFE)
    made.set_cookie(COOKIE, key, secure=True, httponly=True, samesite="lax", path="/")
    return made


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
        for copy in list(copies.values()):
            await end(copy, "the server stops")


app = Starlette(lifespan=life, routes=[
    Route("/healthz", healthz), Route("/keeper/start", start, methods=["POST"]), Route("/keeper/status", status, methods=["POST"]), Route("/v1/traces", traces, methods=["POST"]),
    Route("/open", open_copy, methods=["POST"]), Route("/keeper/used", used, methods=["POST"]), Route("/keeper/left", left), Route("/{path:path}", page, methods=["GET", "HEAD", "POST"])])
