"""Environment-based configuration for staffeta-push-relay."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    value = int(raw)
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _parse_tokens_text(text: str) -> dict[str, str]:
    """Parse ``station_id:token`` lines or JSON ``{station_id: token}`` into ``{token_sha256: station_id}``."""
    stripped = text.strip()
    if not stripped:
        return {}
    result: dict[str, str] = {}
    if stripped.startswith("{"):
        data = json.loads(stripped)
        if not isinstance(data, dict):
            raise ValueError("RELAY_TOKENS_FILE JSON must be an object mapping station_id to token.")
        for station_id, token in data.items():
            sid = str(station_id).strip()
            tok = str(token).strip()
            if not sid or not tok:
                raise ValueError("Station id and token must be non-empty.")
            result[hash_token(tok)] = sid
        return result
    for entry in stripped.replace(",", "\n").splitlines():
        item = entry.strip()
        if not item or item.startswith("#"):
            continue
        if ":" not in item:
            raise ValueError("Each RELAY_TOKENS entry must use the format 'station_id:token'.")
        station_id, token = item.split(":", 1)
        sid = station_id.strip()
        tok = token.strip()
        if not sid or not tok:
            raise ValueError("Station id and token must be non-empty.")
        result[hash_token(tok)] = sid
    return result


@dataclass(frozen=True)
class Settings:
    # Maps SHA-256 hex digest of Bearer token -> station identifier (no raw tokens kept in memory).
    station_tokens: dict[str, str] = field(default_factory=dict)
    rate_limit_per_min: int = 120
    idempotency_ttl_seconds: int = 600
    idempotency_max_keys: int = 10_000
    max_body_bytes: int = 8192
    dry_run: bool = False

    # FCM HTTP v1 (Android)
    fcm_project_id: str = ""
    fcm_service_account_json: str = ""
    fcm_token_uri: str = "https://oauth2.googleapis.com/token"  # noqa: S105 - public OAuth endpoint URL, no secret
    fcm_endpoint_base: str = "https://fcm.googleapis.com"

    # APNs HTTP/2 (iOS)
    apns_key_id: str = ""
    apns_team_id: str = ""
    apns_bundle_id: str = ""
    apns_private_key_pem: str = ""
    apns_use_sandbox: bool = False

    @property
    def fcm_configured(self) -> bool:
        return bool(self.fcm_project_id and self.fcm_service_account_json)

    @property
    def apns_configured(self) -> bool:
        return bool(self.apns_key_id and self.apns_team_id and self.apns_bundle_id and self.apns_private_key_pem)


def _read_optional_file(env_file: str, env_inline: str) -> str:
    file_path = os.getenv(env_file, "").strip()
    if file_path:
        return Path(file_path).read_text(encoding="utf-8")
    return os.getenv(env_inline, "").strip()


def load_settings() -> Settings:
    tokens: dict[str, str] = {}
    tokens_file = os.getenv("RELAY_TOKENS_FILE", "").strip()
    if tokens_file:
        tokens.update(_parse_tokens_text(Path(tokens_file).read_text(encoding="utf-8")))
    tokens_inline = os.getenv("RELAY_TOKENS", "").strip()
    if tokens_inline:
        tokens.update(_parse_tokens_text(tokens_inline))

    fcm_sa_json = _read_optional_file("FCM_SERVICE_ACCOUNT_FILE", "FCM_SERVICE_ACCOUNT_JSON")
    fcm_project_id = os.getenv("FCM_PROJECT_ID", "").strip()
    if not fcm_project_id and fcm_sa_json:
        try:
            fcm_project_id = str(json.loads(fcm_sa_json).get("project_id") or "").strip()
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid JSON in FCM service account.") from exc

    return Settings(
        station_tokens=tokens,
        rate_limit_per_min=_env_int("RELAY_RATE_LIMIT_PER_MIN", 120),
        idempotency_ttl_seconds=_env_int("RELAY_IDEMPOTENCY_TTL_SECONDS", 600),
        idempotency_max_keys=_env_int("RELAY_IDEMPOTENCY_MAX_KEYS", 10_000),
        max_body_bytes=_env_int("RELAY_MAX_BODY_BYTES", 8192, minimum=256),
        dry_run=_env_bool("RELAY_DRY_RUN", False),
        fcm_project_id=fcm_project_id,
        fcm_service_account_json=fcm_sa_json,
        fcm_token_uri=os.getenv("FCM_TOKEN_URI", "https://oauth2.googleapis.com/token").strip(),
        fcm_endpoint_base=os.getenv("FCM_ENDPOINT_BASE", "https://fcm.googleapis.com").strip().rstrip("/"),
        apns_key_id=os.getenv("APNS_KEY_ID", "").strip(),
        apns_team_id=os.getenv("APNS_TEAM_ID", "").strip(),
        apns_bundle_id=os.getenv("APNS_BUNDLE_ID", "").strip(),
        apns_private_key_pem=_read_optional_file("APNS_PRIVATE_KEY_FILE", "APNS_PRIVATE_KEY_PEM"),
        apns_use_sandbox=_env_bool("APNS_USE_SANDBOX", False),
    )
