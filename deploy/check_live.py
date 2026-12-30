#!/usr/bin/env python3
"""Checks the security of the live site after a deploy. It changes nothing and asks no model, so it costs nothing.

    python3 deploy/check_live.py https://the-site-address

Needs the AWS sign-in used to deploy (it reads the function's address and its log).
  1. The site answers, with its security headers, /docs is closed, and the Soggy Notes pop-up is allowed to load.
  2. The function's own address refuses everyone but CloudFront.
  3. A request whose body doesn't match its fingerprint is refused.
  4. A visitor can't fake their address, which the daily limits are counted by (audit finding 8).
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

REGION, FUNCTION, LOGS = "us-east-2", "meetthemusic", "/aws/lambda/meetthemusic"
FAKE = "192.0.2.77"  # an address kept for documentation, so it is nobody's


def ask(url: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str]]:
    request = urllib.request.Request(url, data=body, headers={"User-Agent": "site-check", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=60) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}


def where(url: str) -> str:
    """The address a visitor ends up at."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "site-check"}), timeout=60) as r:
            return r.geturl()
    except urllib.error.URLError as err:
        return f"no answer: {err}"


def aws(*args: str) -> dict:
    return json.loads(subprocess.run(["aws", *args, "--region", REGION, "--output", "json"], check=True, capture_output=True, text=True).stdout)


def seen_as(request_id: str, wait: float = 5.0) -> str | None:
    """The hashed address the app counted this request under, from its log. (The log takes a few seconds to arrive.)"""
    for _ in range(12):
        found = aws("logs", "filter-log-events", "--log-group-name", LOGS, "--start-time", str(int((time.time() - 900) * 1000)), "--filter-pattern", f'"{request_id}" "http_request"')
        for event in found.get("events", []):
            line = json.loads(event["message"])
            if line.get("request_id") == request_id and line.get("event") == "http_request":
                return line["client"]
        time.sleep(wait)
    return None


def main(site: str) -> int:
    site, results = site.rstrip("/"), []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append(ok)
        print(("ok    " if ok else "FAIL  ") + name + (f" ({detail})" if detail else ""))

    status, headers = ask(site + "/")
    check("the site answers", status == 200, str(status))
    check("security headers are sent", "content-security-policy" in headers and "strict-transport-security" in headers)
    check("/docs is closed", ask(site + "/docs")[0] == 404)
    # The pop-up may show this one address. If it sends visitors on to another (as soggynotes.com does to www), the browser blocks the pop-up.
    soggy = re.search(r"frame-src (https://[^\s;]+)", headers.get("content-security-policy", ""))
    lands = where(soggy[1] + "/") if soggy else ""
    check("Soggy Notes opens at the address the site allows", bool(soggy) and lands.startswith(soggy[1] + "/"), lands or "no address")

    direct = aws("lambda", "get-function-url-config", "--function-name", FUNCTION)
    check("the function's address asks for a signature", direct["AuthType"] == "AWS_IAM", direct["AuthType"])
    status = ask(direct["FunctionUrl"])[0]
    check("the function's address refuses a direct visit", status == 403, str(status))

    body = b"{}"  # not a valid question: the app refuses it before any model is asked
    signed = {"Content-Type": "application/json", "x-amz-content-sha256": hashlib.sha256(body).hexdigest()}
    status, plain = ask(site + "/api/chat", body, signed)
    check("a normal request reaches the app", status == 400, str(status))
    status = ask(site + "/api/chat", body, {**signed, "x-amz-content-sha256": hashlib.sha256(b"something else").hexdigest()})[0]
    check("a request with the wrong fingerprint is refused", status == 403, str(status))

    _, forged = ask(site + "/api/chat", body, {**signed, "x-viewer-ip": FAKE, "CloudFront-Viewer-Address": f"{FAKE}:4711", "X-Forwarded-For": FAKE})
    real, faked = (seen_as(h.get("x-request-id", "")) for h in (plain, forged))
    check("a visitor can't fake their address", bool(real) and real == faked != hashlib.sha256(FAKE.encode()).hexdigest()[:12], f"counted as {real} and {faked}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
