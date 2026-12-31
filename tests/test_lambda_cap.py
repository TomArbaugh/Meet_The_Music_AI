"""The monthly cap on Lambda and the ping that keeps the site awake (deploy/template.yaml)."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
RESOURCES = yaml.load((Path(__file__).parent.parent / "deploy" / "template.yaml").read_text(), Loader)["Resources"]  # noqa: S506 - our own file, a safe loader
CAP = RESOURCES["LambdaCap"]["Properties"]
NOW = datetime(2027, 1, 20, 12, tzinfo=timezone.utc)
MS_PER_DOLLAR = 1 / 0.0000133334 / (3008 / 1024) * 1000
FREE_MS = 400_000 / (3008 / 1024) * 1000


class Aws:
    """Stands in for every AWS client the check uses."""

    def __init__(self, billed=0.0, duration=0.0, requests=0.0, stopped=False):
        self.sums = {"BilledMs": billed, "Duration": duration, "Invocations": requests}
        self.stopped, self.concurrency, self.mail, self.starts = stopped, "unchanged", [], []

    def __call__(self, name):
        return self

    def get_metric_statistics(self, MetricName, StartTime, **_):
        self.starts.append(StartTime)
        return {"Datapoints": [{"Sum": self.sums[MetricName] / 2}] * 2}

    def get_item(self, **_):
        return {"Item": {}} if self.stopped else {}

    def put_item(self, **_):
        self.stopped = True

    def delete_item(self, **_):
        self.stopped = False

    def put_function_concurrency(self, FunctionName, ReservedConcurrentExecutions):
        assert FunctionName == "meetthemusic"
        self.concurrency = ReservedConcurrentExecutions

    def delete_function_concurrency(self, FunctionName):
        self.concurrency = None

    def publish(self, Subject, **_):
        self.mail.append(Subject)


@pytest.fixture
def check(monkeypatch):
    for key, value in {"APP": "meetthemusic", "APP_MB": CAP["Environment"]["Variables"]["APP_MB"], "CAP_USD": "15", "RESERVED": "-1", "TABLE": "t", "TOPIC": "n"}.items():
        monkeypatch.setenv(key, value)
    code: dict = {}
    exec(CAP["InlineCode"], code)  # noqa: S102 - our own code, as AWS will run it
    return lambda aws: code["handler"]({}, None, aws, NOW)


def test_an_ordinary_month_changes_nothing(check):
    aws = Aws(billed=1_300_000, duration=1_200_000, requests=600)
    assert check(aws)["spent_usd"] == 0 and aws.concurrency == "unchanged" and aws.mail == []
    assert set(aws.starts) == {datetime(2027, 1, 1, tzinfo=timezone.utc)}


def test_it_stops_the_site_a_dollar_short_of_the_cap_and_says_so_once(check):
    under, over = Aws(billed=FREE_MS + 13.9 * MS_PER_DOLLAR), Aws(billed=FREE_MS + 14.1 * MS_PER_DOLLAR)
    assert not check(under)["over"] and under.concurrency == "unchanged"
    assert check(over)["over"] and over.concurrency == 0 and over.stopped
    check(over)
    assert over.concurrency == 0 and over.mail == ["Meet the Music is switched off"]


def test_a_flood_of_short_requests_counts_too(check):
    assert check(Aws(requests=1_000_000 + 14.1 / 0.0000002))["over"]


def test_time_from_before_the_billed_figure_existed_still_counts(check):
    assert check(Aws(billed=10, duration=FREE_MS + 14.1 * MS_PER_DOLLAR))["over"]


def test_a_new_month_brings_it_back(check):
    aws = Aws(stopped=True)
    check(aws)
    assert aws.concurrency is None and not aws.stopped and aws.mail == ["Meet the Music is back on"]


def test_it_puts_back_a_reserved_number_and_leaves_a_stop_made_by_hand(check, monkeypatch):
    monkeypatch.setenv("RESERVED", "5")
    aws, by_hand = Aws(stopped=True), Aws()
    check(aws), check(by_hand)
    assert aws.concurrency == 5 and by_hand.concurrency == "unchanged"


def test_the_figures_match_the_app():
    app = RESOURCES["App"]["Properties"]
    assert int(CAP["Environment"]["Variables"]["APP_MB"]) == app["MemorySize"] and app["Architectures"] == ["arm64"]
    assert len(CAP["InlineCode"]) <= 4096  # the most AWS takes inline
    ping = json.loads(app["Events"]["KeepAwake"]["Properties"]["Input"])
    assert ping["rawPath"] == ping["requestContext"]["http"]["path"] == "/api/health"
