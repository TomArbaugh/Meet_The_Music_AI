"""The live site signs in to Claude as its AWS role, with no API key."""
import asyncio
import json
from pathlib import Path

import anthropic
import httpx2
import pytest

from meetthemusic import identity
from meetthemusic.config import Settings
from meetthemusic.errors import ErrorCode
from meetthemusic.llm import LLM, map_llm_error

IDS = dict(anthropic_federation_rule_id="fdrl_1", anthropic_organization_id="org-uuid", anthropic_service_account_id="svac_1", anthropic_workspace_id="wrkspc_1")
REPLY = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "content": [{"type": "text", "text": "hi"}],
         "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}


class FakeSts:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def get_web_identity_token(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return {"WebIdentityToken": "aws.signed.token"}


def call(monkeypatch, tmp_path, exchange_status=200, sts=None):
    """One real request through the real library; only the network and AWS are stand-ins."""
    sent = []

    def answer(request):
        sent.append(request)
        if request.url.path == "/v1/oauth/token":
            ok = {"access_token": "short-lived", "expires_in": 600, "token_type": "Bearer"}
            return httpx2.Response(exchange_status, json=ok if exchange_status == 200 else {"error": {"type": "authentication_error", "message": "Authentication failed"}})
        return httpx2.Response(200, json=REPLY)

    sts = sts or FakeSts()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-stray-key")
    monkeypatch.setattr(identity, "aws_identity_token", lambda real=identity.aws_identity_token: real(client=sts))
    transport = httpx2.MockTransport(answer)
    real = anthropic.AsyncAnthropic
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: real(**kw, max_retries=0, http_client=httpx2.AsyncClient(transport=transport)))
    real_client = httpx2.Client
    monkeypatch.setattr(httpx2, "Client", lambda **kw: real_client(transport=transport))
    llm = LLM(Settings(_env_file=None, llm_provider="anthropic", budget_file=str(tmp_path / "s.json"), **IDS))

    async def go():
        for _ in range(2):
            await llm.client.messages.create(model="claude-haiku-5-5", max_tokens=5, messages=[{"role": "user", "content": "hi"}])

    try:
        asyncio.run(go())
        return sent, sts, None
    except Exception as exc:  # noqa: BLE001
        return sent, sts, exc


def test_the_aws_role_is_traded_for_a_short_lived_token_and_no_key_is_sent(monkeypatch, tmp_path):
    sent, sts, error = call(monkeypatch, tmp_path)
    assert error is None
    assert [r.url.path for r in sent] == ["/v1/oauth/token", "/v1/messages", "/v1/messages"]  # one sign-in serves both calls
    body = json.loads(sent[0].content)
    assert body["assertion"] == "aws.signed.token" and body["federation_rule_id"] == "fdrl_1" and body["organization_id"] == "org-uuid"
    assert body["service_account_id"] == "svac_1" and body["workspace_id"] == "wrkspc_1"
    assert sts.calls == [{"Audience": ["https://api.anthropic.com"], "SigningAlgorithm": "RS256", "DurationSeconds": 300}]
    for r in sent[1:]:
        assert r.headers["authorization"] == "Bearer short-lived" and "x-api-key" not in r.headers
    assert "a-stray-key" not in str([(dict(r.headers), r.content) for r in sent])


def test_a_refused_sign_in_is_reported_as_such(monkeypatch, tmp_path):
    sent, _, error = call(monkeypatch, tmp_path, exchange_status=401)
    assert {r.url.path for r in sent} == {"/v1/oauth/token"}  # the library may ask again, but never goes on to the model
    assert map_llm_error(error).code == ErrorCode.LLM_AUTH and "aws.signed.token" not in str(error)


def test_aws_refusing_a_token_is_reported_without_its_text(monkeypatch, tmp_path):
    class Refused(Exception):
        response = {"Error": {"Code": "AccessDenied", "Message": "account 123456789012"}}

    sent, _, error = call(monkeypatch, tmp_path, sts=FakeSts(Refused("account 123456789012")))
    assert sent == [] and "AccessDenied" in str(error) and "123456789012" not in str(error)
    assert map_llm_error(error).code == ErrorCode.LLM_AUTH


def test_the_role_may_vouch_for_itself_to_anthropic_only():
    template = (Path(__file__).resolve().parent.parent / "deploy" / "template.yaml").read_text()
    assert template.count("sts:GetWebIdentityToken") == 1
    assert '"ForAllValues:StringEquals": {"sts:IdentityTokenAudience": "%s"}' % identity.AUDIENCE in template
    assert '{"sts:DurationSeconds": %d}' % identity.TOKEN_SECONDS in template
    assert "RoleName: meetthemusic-app" in template and "role/meetthemusic-app" in (Path(__file__).resolve().parent.parent / "deploy" / "deploy.sh").read_text()
