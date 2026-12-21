"""A monthly spending cap on the paid model.

Every model call reports its tokens; they are turned into dollars with the prices in the settings and added to this
month's total. Once the total is within `budget_reserve_usd` of the cap, new questions are refused with a clear message
until the 1st of the next month. The total lives in a file when developing and in a DynamoDB table in production, so
every Lambda copy sees the same number.

This is the app's own guard. For a hard stop, also set a spend limit on the workspace in the Anthropic Console.
Costs are counted in millionths of a dollar (a token at $1 per million tokens costs exactly 1).
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import Settings
from .errors import AppError, ErrorCode
from .logging_setup import log_event


def _this_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


class FileStore:
    """One small JSON file: {"2026-12": 1234567}. Good for one machine."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.lock = threading.Lock()

    def _read(self) -> dict[str, int]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def get(self, month: str) -> int:
        with self.lock:
            return int(self._read().get(month, 0))

    def add(self, month: str, micro: int) -> int:
        with self.lock:
            data = self._read()
            data[month] = int(data.get(month, 0)) + micro
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, self.path)
            return data[month]


class DynamoStore:
    """One item per month in a DynamoDB table (key `pk`), added to atomically so concurrent Lambdas don't lose counts."""

    def __init__(self, table: str, region: str, client: Any = None):
        self.table = table
        if client is None:
            import boto3  # only in production

            client = boto3.client("dynamodb", region_name=region)
        self.client = client

    def get(self, month: str) -> int:
        item = self.client.get_item(TableName=self.table, Key={"pk": {"S": month}}, ConsistentRead=True).get("Item")
        return int(item["micro"]["N"]) if item else 0

    def add(self, month: str, micro: int) -> int:
        out = self.client.update_item(
            TableName=self.table, Key={"pk": {"S": month}}, UpdateExpression="ADD micro :n",
            ExpressionAttributeValues={":n": {"N": str(micro)}}, ReturnValues="UPDATED_NEW")
        return int(out["Attributes"]["micro"]["N"])


class Budget:
    def __init__(self, settings: Settings, store: Any = None, month: Callable[[], str] = _this_month):
        self.s = settings
        self.month = month
        self.cap = round(settings.monthly_budget_usd * 1_000_000)
        self.reserve = round(settings.budget_reserve_usd * 1_000_000)
        if store is None and self.cap > 0:
            store = DynamoStore(settings.budget_table, settings.budget_region) if settings.budget_table else FileStore(settings.budget_file)
        self.store = store

    @property
    def enabled(self) -> bool:
        return self.cap > 0 and self.store is not None

    def cost_micro(self, usage: Any) -> int:
        """Dollars (in millionths) for one call's usage. Cached reads and writes have their own prices."""
        def n(name: str) -> int:
            return int(getattr(usage, name, 0) or 0)
        total = (n("input_tokens") * self.s.price_input_per_mtok + n("output_tokens") * self.s.price_output_per_mtok
                 + n("cache_read_input_tokens") * self.s.price_cache_read_per_mtok
                 + n("cache_creation_input_tokens") * self.s.price_cache_write_per_mtok)
        return math.ceil(total)

    def spent_usd(self) -> float:
        return self.store.get(self.month()) / 1_000_000 if self.store else 0.0

    def check(self) -> None:
        """Raise BUDGET_REACHED when this month's spend is within the reserve of the cap. Fails closed if the total can't be read."""
        if not self.enabled:
            return
        try:
            spent = self.store.get(self.month())
        except Exception:  # noqa: BLE001  not knowing the total must not mean spending without a cap
            logging.getLogger("meetthemusic").exception("budget_unreadable", extra={"event": "budget_unreadable"})
            raise AppError(ErrorCode.BUDGET_REACHED, "Usage can't be checked right now, so replies are paused. Please try again later.")
        if spent >= self.cap - self.reserve:
            log_event("budget_reached", logging.WARNING, spent_usd=round(spent / 1e6, 4), cap_usd=self.s.monthly_budget_usd)
            raise AppError(ErrorCode.BUDGET_REACHED,
                           "This month's usage limit has been reached, so replies are paused until the 1st. Everything else still works.")

    def record(self, usage: Any) -> None:
        if not self.enabled:
            return
        micro = self.cost_micro(usage)
        try:
            total = self.store.add(self.month(), micro)
        except Exception:  # noqa: BLE001
            logging.getLogger("meetthemusic").exception("budget_record_failed", extra={"event": "budget_record_failed"})
            return
        log_event("budget", call_usd=round(micro / 1e6, 6), month_usd=round(total / 1e6, 4), cap_usd=self.s.monthly_budget_usd)
