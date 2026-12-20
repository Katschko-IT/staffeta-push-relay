"""Tests for config loading, Bearer auth, rate limiter, and idempotency cache."""

from __future__ import annotations

import json

import pytest

from relay.auth import authenticate_station
from relay.config import _parse_tokens_text, hash_token, load_settings
from relay.limits import IdempotencyCache, RateLimiter


def test_parse_tokens_json_and_lines():
    parsed_json = _parse_tokens_text(json.dumps({"rw-1": "tok-a", "rw-2": "tok-b"}))
    assert parsed_json[hash_token("tok-a")] == "rw-1"
    assert parsed_json[hash_token("tok-b")] == "rw-2"

    parsed_lines = _parse_tokens_text("# comment\nrw-1:tok-a,rw-2:tok-b\n")
    assert parsed_lines == parsed_json

    with pytest.raises(ValueError):
        _parse_tokens_text("invalid-entry-without-colon")
    with pytest.raises(ValueError):
        _parse_tokens_text(json.dumps(["not-a-dict"]))


def test_load_settings_from_env_and_files(tmp_path, monkeypatch):
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(json.dumps({"rw-file": "file-secret"}), encoding="utf-8")
    monkeypatch.setenv("RELAY_TOKENS_FILE", str(tokens_file))
    monkeypatch.setenv("RELAY_TOKENS", "rw-env:env-secret")
    monkeypatch.setenv("RELAY_DRY_RUN", "true")
    monkeypatch.setenv("RELAY_RATE_LIMIT_PER_MIN", "30")
    cfg = load_settings()
    assert cfg.dry_run is True
    assert cfg.rate_limit_per_min == 30
    assert cfg.station_tokens[hash_token("file-secret")] == "rw-file"
    assert cfg.station_tokens[hash_token("env-secret")] == "rw-env"


def test_authenticate_station_rejects_bad_headers():
    tokens = {hash_token("good-secret"): "rw-1"}
    assert authenticate_station("Bearer good-secret", tokens) == "rw-1"
    assert authenticate_station("bearer good-secret", tokens) == "rw-1"
    assert authenticate_station("Token good-secret", tokens) is None
    assert authenticate_station("Bearer wrong", tokens) is None
    assert authenticate_station("", tokens) is None
    assert authenticate_station("Bearer " + "a" * 600, tokens) is None


def test_rate_limiter_resets_on_new_window():
    now = [100.0]
    limiter = RateLimiter(limit=2, window_seconds=60, clock=lambda: now[0])
    assert limiter.allow("s1")[0] is True
    assert limiter.allow("s1")[0] is True
    allowed, retry_after = limiter.allow("s1")
    assert allowed is False
    assert retry_after >= 1
    now[0] += 60.0
    assert limiter.allow("s1")[0] is True


def test_idempotency_cache_ttl_and_bound():
    now = [10.0]
    cache = IdempotencyCache(ttl_seconds=30, max_keys=2, clock=lambda: now[0])
    cache.set("s1", "k1", 202)
    cache.set("s1", "k2", 410)
    assert cache.get("s1", "k1") == 202
    cache.set("s1", "k3", 202)  # evicts oldest (k2 since k1 was touched)
    assert cache.get("s1", "k2") is None
    assert cache.get("s1", "k3") == 202
    now[0] += 31.0
    assert cache.get("s1", "k3") is None


def test_load_settings_extracts_fcm_project_id_and_rejects_bad_int(monkeypatch):
    import pytest

    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_JSON", json.dumps({"project_id": "auto-proj"}))
    monkeypatch.setenv("FCM_PROJECT_ID", "")
    monkeypatch.setenv("RELAY_RATE_LIMIT_PER_MIN", "0")
    with pytest.raises(ValueError):
        load_settings()
    monkeypatch.setenv("RELAY_RATE_LIMIT_PER_MIN", "10")
    assert load_settings().fcm_project_id == "auto-proj"
