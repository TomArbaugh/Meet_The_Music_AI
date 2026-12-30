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
    good = dict(_env_file=None, env="production", signing_secret="s" * 40, llm_provider="anthropic", embeddings="off", visitor_max_songs=30, visitor_max_usd=0.5,
                anthropic_federation_rule_id="fdrl_1", anthropic_organization_id="o", anthropic_service_account_id="svac_1")
    ok = Settings(**good, monthly_budget_usd=9.0, budget_table="t")
    assert ok.llm_provider == "anthropic"
    with pytest.raises(Exception):
        Settings(**good, budget_table="t")  # no cap
    with pytest.raises(Exception):
        Settings(**good, monthly_budget_usd=9.0)  # no shared table
    with pytest.raises(Exception, match="FEDERATION_RULE_ID"):
        Settings(**{**good, "anthropic_federation_rule_id": ""}, monthly_budget_usd=9.0, budget_table="t")  # no way to sign in to Claude


# ---- per-visitor limits ----

from meetthemusic.budget import visitor_var


def visitor_budget(tmp_path, today=lambda: "2026-12-21", **kw):
    return Budget(Settings(_env_file=None, visitor_max_songs=30, visitor_max_usd=0.5, budget_file=str(tmp_path / "s.json"), **kw),
                  today=today, month=lambda: "2026-12")


def test_a_visitor_gets_30_songs_a_day(tmp_path):
    b = visitor_budget(tmp_path)
    token = visitor_var.set("alice")
    try:
        for _ in range(30):
            b.check_song()
            b.count_song()
        with pytest.raises(AppError) as err:
            b.check_song()
        assert err.value.code == ErrorCode.VISITOR_LIMIT and "30 songs" in err.value.message
        visitor_var.set("bob")  # someone else is unaffected
        b.check_song()
    finally:
        visitor_var.reset(token)


def test_a_visitor_gets_fifty_cents_of_model_use_a_day(tmp_path):
    b = visitor_budget(tmp_path)
    token = visitor_var.set("alice")
    try:
        b.check()
        b.record(usage(output_tokens=900_000))  # $0.45
        b.check()
        b.record(usage(output_tokens=200_000))  # +$0.10 -> $0.55
        with pytest.raises(AppError) as err:
            b.check()
        assert err.value.code == ErrorCode.VISITOR_LIMIT and "$0.50" in err.value.message
        visitor_var.set("bob")
        b.check()
    finally:
        visitor_var.reset(token)


def test_a_visitors_day_starts_over_at_midnight_utc(tmp_path):
    day = {"d": "2026-12-21"}
    b = visitor_budget(tmp_path, today=lambda: day["d"])
    token = visitor_var.set("alice")
    try:
        for _ in range(30):
            b.count_song()
        with pytest.raises(AppError):
            b.check_song()
        day["d"] = "2026-12-22"
        b.check_song()
    finally:
        visitor_var.reset(token)


def test_old_visitor_counters_are_dropped_from_the_file(tmp_path):
    b = visitor_budget(tmp_path)
    b.store.add("v:2020-01-01:old:songs", 5)
    token = visitor_var.set("alice")
    try:
        b.count_song()
    finally:
        visitor_var.reset(token)
    assert b.store.get("v:2020-01-01:old:songs") == 0


def test_dynamo_counters_expire_on_their_own():
    seen = {}

    class Fake:
        def update_item(self, **kw):
            seen.update(kw)
            return {"Attributes": {"micro": {"N": "1"}}}
    DynamoStore("t", "r", client=Fake()).add("v:2026-12-21:a:songs", 1, 3600)
    assert "SET expires = :e" in seen["UpdateExpression"] and ":e" in seen["ExpressionAttributeValues"]


def test_the_visitor_limits_count_the_bedrock_path_too(tmp_path):
    b = visitor_budget(tmp_path)
    token = visitor_var.set("alice")
    try:
        b.record_counts(0, 1_100_000)  # $0.55 at the output price
        with pytest.raises(AppError):
            b.check()
    finally:
        visitor_var.reset(token)


def test_two_copies_of_the_app_dont_miss_each_others_calls(tmp_path):
    import subprocess
    import sys
    path = tmp_path / "s.json"
    code = f"from meetthemusic.budget import FileStore\ns = FileStore({str(path)!r})\nfor _ in range(60): s.add('2026-12', 1)"
    copies = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(3)]
    assert [c.wait(60) for c in copies] == [0, 0, 0]
    assert FileStore(str(path)).get("2026-12") == 180
