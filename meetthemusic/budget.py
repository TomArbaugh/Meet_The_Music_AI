"""Spending and usage caps: one for the whole month, one for each visitor each day.

Every model call reports its tokens; they are turned into dollars with the prices in the settings.
- Month: once the total is within `budget_reserve_usd` of `monthly_budget_usd`, new questions are refused until the 1st.
- Visitor: each person (the hashed address of their connection) gets `visitor_max_songs` photos and `visitor_max_usd` of
  model use per UTC day, whichever runs out first. Songs they already added stay in their browser and keep working.
The totals live in a file when developing and in a DynamoDB table in production, so every Lambda copy sees the same
numbers. This is the app's own guard; for a hard stop also set a spend limit on the workspace in the Anthropic Console.
Costs are counted in millionths of a dollar (a token at $1 per million tokens costs exactly 1).
"""
from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .config import Settings
from .errors import AppError, ErrorCode
from .logging_setup import log_event

# Who the current request is from (a short hash, never an address). Set by the middleware.
visitor_var: ContextVar[str] = ContextVar("visitor", default="")
VISITOR_TTL_SECONDS = 3 * 24 * 3600  # per-visitor counters expire on their own


def _this_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class FileStore:
    """One small JSON file: {"2026-12": 1234567, "v:2026-12-21:ab12:songs": 3}. Good for one machine: a lock file next to it keeps
    two copies of the app from writing over each other's counts."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.lock = threading.Lock()

    @contextmanager
    def _alone(self) -> Iterator[None]:
        """Nobody else, in this program or another, touches the file meanwhile. (The lock is on a file of its own, because the counts are replaced whole.)"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock, open(self.path.with_suffix(".lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # let go when the file is closed, also if the app dies
            yield

    def _read(self) -> dict[str, int]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def get(self, key: str) -> int:
        with self.lock:
            return int(self._read().get(key, 0))

    def add(self, key: str, amount: int, ttl_seconds: int | None = None) -> int:
        with self._alone():
            data = self._read()
            if ttl_seconds and key.startswith("v:"):  # drop per-visitor counters that are old by the day being counted (their key holds the date)
                oldest = (datetime.strptime(key.split(":")[1], "%Y-%m-%d") - timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%d")
                data = {k: v for k, v in data.items() if not (k.startswith("v:") and k.split(":")[1] < oldest)}
            data[key] = int(data.get(key, 0)) + amount
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, self.path)
            return data[key]


class DynamoStore:
    """One item per key in a DynamoDB table (key `pk`), added to atomically so concurrent Lambdas don't lose counts.
    Items with a ttl carry an `expires` time, which the table's TTL setting uses to delete them."""

    def __init__(self, table: str, region: str, client: Any = None):
        self.table = table
        if client is None:
            import boto3  # only in production

            client = boto3.client("dynamodb", region_name=region)
        self.client = client

    def get(self, key: str) -> int:
        item = self.client.get_item(TableName=self.table, Key={"pk": {"S": key}}, ConsistentRead=True).get("Item")
        return int(item["micro"]["N"]) if item else 0

    def add(self, key: str, amount: int, ttl_seconds: int | None = None) -> int:
        expression, values = "ADD micro :n", {":n": {"N": str(amount)}}
        if ttl_seconds:
            expression += " SET expires = :e"
            values[":e"] = {"N": str(int(time.time()) + ttl_seconds)}
        out = self.client.update_item(TableName=self.table, Key={"pk": {"S": key}}, UpdateExpression=expression,
                                      ExpressionAttributeValues=values, ReturnValues="UPDATED_NEW")
        return int(out["Attributes"]["micro"]["N"])


class Budget:
    def __init__(self, settings: Settings, store: Any = None, month: Callable[[], str] = _this_month,
                 today: Callable[[], str] = _today):
        self.s = settings
        self.month = month
        self.today = today
        self.cap = round(settings.monthly_budget_usd * 1_000_000)
        self.reserve = round(settings.budget_reserve_usd * 1_000_000)
        self.visitor_songs = settings.visitor_max_songs
        self.visitor_cap = round(settings.visitor_max_usd * 1_000_000)
        if store is None and (self.cap > 0 or self.visitor_songs > 0 or self.visitor_cap > 0):
            store = DynamoStore(settings.budget_table, settings.budget_region) if settings.budget_table else FileStore(settings.budget_file)
        self.store = store

    @property
    def enabled(self) -> bool:
        return self.cap > 0 and self.store is not None

    def _vkey(self, kind: str) -> str:
        return f"v:{self.today()}:{visitor_var.get() or 'anon'}:{kind}"

    def _read(self, key: str) -> int:
        """A total, or a pause in replies if it can't be read: not knowing a total must not mean spending without a cap."""
        try:
            return self.store.get(key)
        except Exception:  # noqa: BLE001
            logging.getLogger("meetthemusic").exception("budget_unreadable", extra={"event": "budget_unreadable"})
            raise AppError(ErrorCode.BUDGET_REACHED, "Usage can't be checked right now, so replies are paused. Please try again later.")

    def cost_micro(self, usage: Any) -> int:
        """Dollars (in millionths) for one call's usage. Cached reads and writes have their own prices."""
        def n(name: str) -> int:
            return int(getattr(usage, name, 0) or 0)
        return self.cost_of(n("input_tokens"), n("output_tokens"), n("cache_read_input_tokens"), n("cache_creation_input_tokens"))

    def cost_of(self, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> int:
        return math.ceil(input_tokens * self.s.price_input_per_mtok + output_tokens * self.s.price_output_per_mtok
                         + cache_read * self.s.price_cache_read_per_mtok + cache_write * self.s.price_cache_write_per_mtok)

    def spent_usd(self) -> float:
        return self.store.get(self.month()) / 1_000_000 if self.store else 0.0

    # ---- songs (photos read) per visitor ----
    def check_song(self) -> None:
        if self.visitor_songs <= 0 or self.store is None:
            return
        used = self._read(self._vkey("songs"))
        if used >= self.visitor_songs:
            log_event("visitor_song_limit", logging.WARNING, songs=used, limit=self.visitor_songs)
            raise AppError(ErrorCode.VISITOR_LIMIT,
                           f"You've used today's {self.visitor_songs} songs. It resets at midnight UTC. Songs already in this browser "
                           "stay saved, so you can keep switching between them and playing them.", {"limit": "songs"})

    def count_song(self) -> None:
        if self.visitor_songs <= 0 or self.store is None:
            return
        try:
            self.store.add(self._vkey("songs"), 1, VISITOR_TTL_SECONDS)
        except Exception:  # noqa: BLE001
            logging.getLogger("meetthemusic").exception("budget_record_failed", extra={"event": "budget_record_failed"})

    # ---- model spend ----
    def check(self) -> None:
        """Raise when the month's spend is within the reserve of the cap, or this visitor has used up their day."""
        if self.store is None:
            return
        if self.enabled:
            spent = self._read(self.month())
            if spent >= self.cap - self.reserve:
                log_event("budget_reached", logging.WARNING, spent_usd=round(spent / 1e6, 4), cap_usd=self.s.monthly_budget_usd)
                raise AppError(ErrorCode.BUDGET_REACHED,
                               "This month's usage limit has been reached, so replies are paused until the 1st. Everything else still works.")
        if self.visitor_cap > 0:
            used = self._read(self._vkey("micro"))
            if used >= self.visitor_cap:
                log_event("visitor_spend_limit", logging.WARNING, spent_usd=round(used / 1e6, 4), limit_usd=self.s.visitor_max_usd)
                raise AppError(ErrorCode.VISITOR_LIMIT,
                               f"You've used today's share of the tutor (${self.s.visitor_max_usd:.2f}). It resets at midnight UTC. "
                               "Your saved songs and playback still work.", {"limit": "spend"})

    def record(self, usage: Any) -> None:
        self._add_micro(self.cost_micro(usage))

    def record_counts(self, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> None:
        self._add_micro(self.cost_of(input_tokens, output_tokens, cache_read, cache_write))

    def _add_micro(self, micro: int) -> None:
        if self.store is None or (not self.enabled and self.visitor_cap <= 0):
            return
        try:
            total = self.store.add(self.month(), micro) if self.enabled else 0
            if self.visitor_cap > 0:
                self.store.add(self._vkey("micro"), micro, VISITOR_TTL_SECONDS)
        except Exception:  # noqa: BLE001
            logging.getLogger("meetthemusic").exception("budget_record_failed", extra={"event": "budget_record_failed"})
            return
        log_event("budget", call_usd=round(micro / 1e6, 6), month_usd=round(total / 1e6, 4), cap_usd=self.s.monthly_budget_usd)


_shared: dict[int, Budget] = {}


def shared_budget(settings: Settings) -> Budget:
    """One Budget per settings object, so the API handlers and the model clients count into the same totals."""
    return _shared.setdefault(id(settings), Budget(settings))
