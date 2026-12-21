"""The monthly spending cap."""
from types import SimpleNamespace

import pytest

from meetthemusic.budget import Budget, DynamoStore, FileStore
from meetthemusic.config import Settings
from meetthemusic.errors import AppError, ErrorCode


def settings(**kw):
    return Settings(_env_file=None, monthly_budget_usd=9.0, **kw)


def usage(**kw):
    return SimpleNamespace(**{"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, **kw})


def test_cost_is_tokens_times_price_per_million():
    b = Budget(settings(), store=FileStore("/nonexistent/x.json"))
    # 1,000,000 input at $0.10 + 1,000,000 output at $0.50 = $0.60
    assert b.cost_micro(usage(input_tokens=1_000_000, output_tokens=1_000_000)) == 600_000
    assert b.cost_micro(usage(cache_read_input_tokens=1000)) == 100  # priced at the input rate
    assert b.cost_micro(None) == 0


def test_spend_adds_up_and_the_cap_stops_new_questions(tmp_path):
    b = Budget(settings(), store=FileStore(str(tmp_path / "s.json")), month=lambda: "2026-12")
    b.check()
    b.store.add("2026-12", 8_000_000)
    b.check()  # $8.00 of $9.00: still fine
    b.record(usage(input_tokens=10_000_000))  # +$1.00 -> $9.00, inside the $0.25 reserve
    with pytest.raises(AppError) as err:
        b.check()
    assert err.value.code == ErrorCode.BUDGET_REACHED and err.value.status == 503


def test_a_new_month_starts_at_zero(tmp_path):
    store = FileStore(str(tmp_path / "s.json"))
    store.add("2026-12", 9_000_000)
    now = {"m": "2026-12"}
    b = Budget(settings(), store=store, month=lambda: now["m"])
    with pytest.raises(AppError):
        b.check()
    now["m"] = "2027-01"
    b.check()
    assert b.spent_usd() == 0


def test_no_cap_means_no_counting(tmp_path):
    b = Budget(Settings(_env_file=None, budget_file=str(tmp_path / "s.json")))
    b.record(usage(output_tokens=10_000_000))
    b.check()
    assert not (tmp_path / "s.json").exists()


def test_a_total_that_cannot_be_read_pauses_replies():
    class Broken:
        def get(self, month): raise RuntimeError("down")
    with pytest.raises(AppError) as err:
        Budget(settings(), store=Broken()).check()
    assert err.value.code == ErrorCode.BUDGET_REACHED


def test_dynamo_store_adds_atomically_and_reads_back():
    class FakeDynamo:
        def __init__(self): self.n = 0
        def get_item(self, **kw): return {"Item": {"micro": {"N": str(self.n)}}} if self.n else {}
        def update_item(self, **kw):
            assert kw["UpdateExpression"] == "ADD micro :n" and kw["Key"] == {"pk": {"S": "2026-12"}}
            self.n += int(kw["ExpressionAttributeValues"][":n"]["N"])
            return {"Attributes": {"micro": {"N": str(self.n)}}}
    store = DynamoStore("t", "us-east-2", client=FakeDynamo())
    assert store.get("2026-12") == 0
    assert store.add("2026-12", 250) == 250 and store.add("2026-12", 50) == 300 and store.get("2026-12") == 300


def test_production_with_the_paid_api_needs_a_cap_and_a_shared_table():
    good = dict(_env_file=None, env="production", signing_secret="s" * 40, origin_secret="o" * 32, llm_provider="anthropic", embeddings="off")
    ok = Settings(**good, monthly_budget_usd=9.0, budget_table="t")
    assert ok.llm_provider == "anthropic"
    with pytest.raises(Exception):
        Settings(**good, budget_table="t")  # no cap
    with pytest.raises(Exception):
        Settings(**good, monthly_budget_usd=9.0)  # no shared table
