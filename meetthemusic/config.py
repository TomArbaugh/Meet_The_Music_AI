"""Settings, read from environment variables prefixed MT_ (or a .env file)."""
from __future__ import annotations

import os
import secrets
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_homr_bin() -> str:
    # The homr CLI installed next to the running interpreter (the project venv).
    return str(Path(sys.executable).parent / "homr")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MT_", env_file=".env", extra="ignore")

    # --- Environment --------------------------------------------------------
    # MT_ENV=development (default): anything goes; local models and a random signing secret are fine.
    # MT_ENV=production: Bedrock only (Nova Lite + Titan embeddings unless you set others), a fixed
    #   signing secret is required, the topic guard stays on, API docs are off, and security headers are sent.
    #   A setting that breaks one of these rules stops the app at startup instead of running half-safe.
    env: Literal["development", "production"] = "development"

    # --- Claude -------------------------------------------------------------
    # "none": run without Claude (no chord symbols, chat disabled).
    # "anthropic": Claude API (local: credentials from `ant auth login` or ANTHROPIC_API_KEY; production: the function's AWS role, see identity.py).
    # "bedrock": Claude on Amazon Bedrock (credentials from the standard AWS chain).
    # "ollama": a model running on this computer (nothing leaves your machine).
    # "converse": any other Bedrock model through the Converse API (default GLM 5.4).
    llm_provider: Literal["none", "anthropic", "bedrock", "converse", "ollama"] = "none"
    # Production signs in to the Claude API as its AWS role, with no key (identity.py). The IDs come from the Claude Console and are not secret.
    anthropic_federation_rule_id: str = ""  # fdrl_...
    anthropic_organization_id: str = ""  # a UUID
    anthropic_service_account_id: str = ""  # svac_...
    anthropic_workspace_id: str = ""  # wrkspc_..., needed when the rule covers more than one workspace
    aws_region: str = "us-east-1"  # where Bedrock (chat models and Titan) is called; the app itself may run in another region
    chat_model: str = "claude-haiku-5-5"
    vision_model: str = "claude-haiku-5-5"
    guard_model: str = "claude-haiku-5-5"
    # Bedrock only: model the client-side refusal middleware retries on.
    bedrock_fallback_model: str = "claude-opus-4-8"
    chat_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    vision_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    # A chat reply runs to this many tokens (about 4 characters each), then finishes its sentence; no sentence may be longer than
    # max_sentence_tokens. The same on every provider, and only the visible words count (meetthemusic/reply_limit.py).
    max_reply_tokens: int = 2000
    max_sentence_tokens: int = 1000
    chat_max_tokens: int = 8000  # safety net per call: hidden thinking counts here too, so it must be well above the two together
    llm_timeout_s: float = 120.0
    # Monthly spending cap on the paid model, in dollars (0 = no cap). Counted from each call's tokens at the prices below
    # (Claude Haiku 5.5, per million tokens; check them against the pricing page). Cached reads are priced at the full
    # input rate on purpose, so the count can only run high.
    monthly_budget_usd: float = 0.0
    budget_reserve_usd: float = 0.25  # stop this far below the cap: a few questions can be in flight at once
    budget_file: str = ".data/spend.json"  # development: where the month's total is kept
    budget_table: str = ""  # production: DynamoDB table (key "pk") that holds it
    budget_region: str = "us-east-2"
    # Each visitor's share per UTC day: this many photos read, and this much model use in dollars, whichever runs out
    # first (0 = no limit). Keyed by the visitor's hashed address.
    visitor_max_songs: int = 0
    visitor_max_usd: float = 0.0
    price_input_per_mtok: float = 0.10
    price_output_per_mtok: float = 0.50
    price_cache_read_per_mtok: float = 0.10
    price_cache_write_per_mtok: float = 0.125
    # Converse provider: Bedrock model or inference-profile IDs.
    converse_chat_model: str = "us.amazon.nova-lite-v1:0"
    converse_vision_model: str = "us.amazon.nova-lite-v1:0"
    converse_guard_model: str = "us.amazon.nova-lite-v1:0"
    converse_max_tokens: int = 4000
    # Ollama provider (runs on this computer).
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_chat_model: str = "qwen2.5:7b"
    ollama_vision_model: str = ""  # an image-capable model, e.g. one pulled with `ollama pull`; empty = skip chord reading
    ollama_guard_model: str = ""  # empty = use the chat model
    # Meaning search: "off" (keywords only), "local" (a model on this computer; development only),
    # "onnx" (the same model without PyTorch, baked into the image: what the live site uses),
    # "bedrock" (Amazon Titan Text Embeddings V2; needs kb/omt2.titan.vectors.* from scripts/build_embeddings.py --titan).
    embeddings: Literal["off", "local", "onnx", "bedrock"] = "off"
    titan_embed_model: str = "amazon.titan-embed-text-v2:0"
    ollama_num_ctx: int = 12288  # Ollama's default (4096) would cut off the analysis
    ollama_max_tokens: int = 4000
    guard_enabled: bool = True

    # --- Uploads ------------------------------------------------------------
    max_upload_mb: float = 15.0  # also the most a request to /api/analyze may carry, before it is read at all
    max_request_kb: int = 1024  # the most any other request may carry
    min_short_side_px: int = 800
    max_pixels: int = 60_000_000  # decompression-bomb guard
    work_long_side_px: int = 2400  # images are downscaled to this before OMR

    # --- OMR ----------------------------------------------------------------
    homr_bin: str = Field(default_factory=_default_homr_bin)
    homr_timeout_s: float = 180.0
    # The most note readers running at once in this process; the others wait their turn (progress.run). 0 = no cap beyond the four each step starts.
    # Each takes about 1 GB, and four of them ran out of memory in 3,008 MB, so the Lambda runs one (deploy/template.yaml).
    readers_at_once: int = Field(default=0, ge=0)
    # A server that takes longer than this over a short piece of work is slow, and the page sends its photo to another (meetthemusic/speed.py). 0 = never.
    slow_server_ms: float = Field(default=0, ge=0)
    check_photos: bool = True  # look the photo over first: put right what can be, ask for a new one if it can't be read (meetthemusic/pagecheck.py)
    prepare_pages: bool = True  # erase words (not music terms) before reading; never crops or resizes (meetthemusic/prepare.py)
    # If more than this share of measures have the wrong length, retry upside down.
    flip_retry_threshold: float = 0.5
    # Most re-reads for each part of a song (the piano, the solo, or a page's single line): a row whose bars don't add up is read again (meetthemusic/retries.py).
    # The first readings of every line are never limited, only the re-reads. Once used up, the reading keeps what it has.
    max_retries: int = 10
    max_retries_total: int = 30  # and for all parts of a photo together
    # The least every category of a reading must score, 0 to 100, or the picture is turned down. The app can't grade a new photo, so these are its own
    # estimates (confidence.py). Chords and notes on the right staff never turn a picture down. 0 turns nothing down.
    min_score: float = 90.0
    # Look at the photo before the full reading: if it holds more than one song, read only the first (meetthemusic/songs.py).
    # Claude answers where the second song starts, and the photo is cut there. Off reads the whole page, as before.
    first_song_only: bool = True

    # --- Chat limits --------------------------------------------------------
    max_message_chars: int = 2000
    max_history_turns: int = 30
    max_history_chars: int = 20000

    # --- Security -----------------------------------------------------------
    # Signs analysis results so the client can't feed altered "facts" back into chat.
    # Random per process by default: set it in .env to keep sessions valid across restarts.
    signing_secret: str = Field(default_factory=lambda: secrets.token_hex(32))
    rate_limit_per_minute: int = 30
    # Behind CloudFront the caller's address is in a header our own CloudFront function sets (deploy/template.yaml), over anything the visitor
    # sent under that name. Name it here to use it for the limits (production does). It can be trusted because nobody but CloudFront can reach
    # the app: Lambda refuses every request that CloudFront didn't sign.
    client_ip_header: str = ""

    # --- Soggy Notes ------------------------------------------
    # The tutor can open this page in a pop-up to play an interval or a mode. It must list this site's address
    # in its VITE_ALLOWED_PARENT_ORIGINS or it ignores the settings it is sent.
    soggy_notes_url: str = "https://www.soggynotes.com"

    # --- Phoenix (traces) ---------------------------------------------------
    # Development only: where every Claude call is sent to be looked at (tracing.py, deploy/phoenix/record.sh). Empty = off. Photos are never sent.
    phoenix_url: str = ""
    phoenix_project: str = "meetthemusic"
    # The public demo: a read-only Phoenix with chats we picked. The page links to it; nothing is sent there. Empty = no link.
    observability_url: str = ""

    # Private copies (deploy/phoenix/private/keeper.py): visitors' chats are held there, each under its own visitor's key, for that visitor to look at, and
    # deleted after 31 minutes without use. The key below lets this app send them.
    private_phoenix_url: str = ""
    private_phoenix_key: str = ""

    log_level: str = "INFO"
    # Development: a copy of the log is kept in this folder, and the files behind each reading next to it (.data/readings/). Empty turns
    # both off. Production keeps no files: its log goes to CloudWatch.
    log_dir: str = ".data/logs"

    @model_validator(mode="after")
    def _apply_environment(self) -> "Settings":
        if self.env != "production":
            return self
        given = self.model_fields_set
        if "llm_provider" not in given:
            self.llm_provider = "converse"
        if "embeddings" not in given:
            self.embeddings = "bedrock"
        if "client_ip_header" not in given:
            self.client_ip_header = "x-viewer-ip"
        if "log_dir" not in given:
            self.log_dir = ""
        problems = []
        if self.llm_provider not in ("converse", "bedrock", "anthropic"):
            problems.append(f"MT_LLM_PROVIDER={self.llm_provider!r} is not allowed in production (use anthropic, converse or bedrock)")
        if self.embeddings == "local":
            problems.append("MT_EMBEDDINGS=local needs PyTorch and is development only (use onnx, bedrock or off)")
        if self.llm_provider == "anthropic" and self.monthly_budget_usd <= 0:
            problems.append("MT_MONTHLY_BUDGET_USD must be set above 0 in production when the paid Anthropic API is used")
        if self.llm_provider == "anthropic" and not (self.anthropic_federation_rule_id and self.anthropic_organization_id and self.anthropic_service_account_id):
            problems.append("MT_ANTHROPIC_FEDERATION_RULE_ID, MT_ANTHROPIC_ORGANIZATION_ID and MT_ANTHROPIC_SERVICE_ACCOUNT_ID must be set in production (the site signs in to Claude without a key)")
        if self.visitor_max_songs <= 0 or self.visitor_max_usd <= 0:
            problems.append("MT_VISITOR_MAX_SONGS and MT_VISITOR_MAX_USD must be set above 0 in production")
        if self.visitor_max_songs > 0 and not self.budget_table:
            problems.append("MT_BUDGET_TABLE must name a DynamoDB table in production, so every Lambda copy shares one set of visitor counts")
        if self.monthly_budget_usd > 0 and not self.budget_table:
            problems.append("MT_BUDGET_TABLE must name a DynamoDB table in production, so every Lambda copy shares one spend total")
        if not self.guard_enabled:
            problems.append("MT_GUARD_ENABLED must stay on in production")
        if "signing_secret" not in given or len(self.signing_secret) < 32:
            problems.append("MT_SIGNING_SECRET must be set to at least 32 random characters in production")
        if not self.soggy_notes_url.startswith("https://"):
            problems.append("MT_SOGGY_NOTES_URL must be an https:// address in production")
        if self.phoenix_url:
            problems.append("MT_PHOENIX_URL is development only: visitors' chats go only to their own private copy (MT_PRIVATE_PHOENIX_URL)")
        if self.private_phoenix_url and not (self.private_phoenix_url.startswith("https://") and len(self.private_phoenix_key) >= 32):
            problems.append("MT_PRIVATE_PHOENIX_URL must be an https:// address, with MT_PRIVATE_PHOENIX_KEY of at least 32 characters")
        if self.observability_url and not self.observability_url.startswith("https://"):
            problems.append("MT_OBSERVABILITY_URL must be an https:// address in production")
        if problems:
            raise ValueError("Production settings rejected: " + "; ".join(problems))
        return self


# Parameter name (under the prefix) -> the environment variable the app reads it from.
ENCRYPTED_SECRETS = {"signing-secret": "MT_SIGNING_SECRET"}
PHOENIX_SECRET = {"phoenix-key": "MT_PRIVATE_PHOENIX_KEY"}  # only needed when MT_PRIVATE_PHOENIX_URL is set


def load_encrypted_secrets(prefix: str, client: Any = None, environ: Any = None) -> list[str]:
    """Fetch the secrets from AWS Systems Manager Parameter Store, where they are kept encrypted (SecureString), and put
    them in the environment for this process only. Returns the names loaded, never the values. A variable that is already
    set wins, so a developer can override one. Run once, when the server starts."""
    environ = os.environ if environ is None else environ
    wanted = {f"{prefix.rstrip('/')}/{name}": var for name, var in {**ENCRYPTED_SECRETS, **(PHOENIX_SECRET if environ.get("MT_PRIVATE_PHOENIX_URL") else {})}.items() if var not in environ}
    if not wanted:
        return []
    if client is None:
        import boto3

        client = boto3.client("ssm")
    out = client.get_parameters(Names=list(wanted), WithDecryption=True)
    missing = list(out.get("InvalidParameters", []))
    if missing:
        raise RuntimeError("Encrypted secrets missing from Parameter Store: " + ", ".join(missing))
    for item in out["Parameters"]:
        environ[wanted[item["Name"]]] = item["Value"]
    return [item["Name"] for item in out["Parameters"]]


@lru_cache
def get_settings() -> Settings:
    prefix = os.environ.get("MT_SECRETS_PREFIX", "")
    if prefix:  # production: the signing key comes from encrypted storage, not from settings files
        load_encrypted_secrets(prefix)
    return Settings()
