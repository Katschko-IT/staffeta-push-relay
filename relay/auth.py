"""Constant-time Bearer token authentication for stations."""

from __future__ import annotations

import hmac

from relay.config import hash_token


def extract_bearer_token(header: str) -> str | None:
    if not header:
        return None
    parts = header.split(None, 1)
    if len(parts) != 2:
        return None
    scheme, token = parts[0].lower(), parts[1].strip()
    if scheme != "bearer" or not token or len(token) > 512:
        return None
    return token


def authenticate_station(header: str, station_tokens: dict[str, str]) -> str | None:
    """Return ``station_id`` matching the Bearer token, or ``None``."""
    raw = extract_bearer_token(header)
    if raw is None or not station_tokens:
        hmac.compare_digest("0" * 64, "1" * 64)
        return None
    candidate = hash_token(raw)
    matched: str | None = None
    for digest, station_id in station_tokens.items():
        if hmac.compare_digest(candidate, digest):
            matched = station_id
    return matched
