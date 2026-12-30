"""How the live site signs in to the Claude API without a key (workload identity federation).

AWS gives the function a short-lived token that says which role it runs as. Anthropic checks AWS's signature, matches the role against the federation rule
set up in the Claude Console, and gives back an access token that lasts minutes. Nothing secret is stored; the IDs below are not secret.
"""
from __future__ import annotations

import os
from typing import Any

from anthropic import AnthropicError, WorkloadIdentityCredentials

from .config import Settings

AUDIENCE = "https://api.anthropic.com"
TOKEN_SECONDS = 300  # the role in deploy/template.yaml may not ask for longer


class IdentityError(AnthropicError):
    """AWS didn't give the function its identity token."""


def aws_identity_token(client: Any = None) -> str:
    """This function's identity, signed by AWS. Asked for again each time the access token runs out."""
    try:
        if client is None:
            import boto3

            client = boto3.client("sts", region_name=os.environ.get("AWS_REGION", "us-east-2"))  # only regional endpoints have this call
        return client.get_web_identity_token(Audience=[AUDIENCE], SigningAlgorithm="RS256", DurationSeconds=TOKEN_SECONDS)["WebIdentityToken"]
    except Exception as exc:  # noqa: BLE001 - the name of the error says what is wrong; its text can name the account
        code = getattr(exc, "response", {}).get("Error", {}).get("Code") or type(exc).__name__
        raise IdentityError(f"AWS gave no identity token ({code}).") from exc


def credentials(settings: Settings) -> WorkloadIdentityCredentials:
    return WorkloadIdentityCredentials(
        identity_token_provider=aws_identity_token,
        federation_rule_id=settings.anthropic_federation_rule_id,
        organization_id=settings.anthropic_organization_id,
        service_account_id=settings.anthropic_service_account_id,
        workspace_id=settings.anthropic_workspace_id or None,
    )
