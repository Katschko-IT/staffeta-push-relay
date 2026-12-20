"""Tests for the HTTP API contract and validation."""

from __future__ import annotations

import json

from starlette.testclient import TestClient

from relay.app import create_app
from relay.config import Settings, hash_token
from relay.providers import DeliveryResult, PushMessage


class FakeProvider:
    def __init__(self, result: DeliveryResult) -> None:
        self.result = result
        self.sent: list[PushMessage] = []

    async def send(self, message: PushMessage) -> DeliveryResult:
        self.sent.append(message)
        return self.result


def _settings(
    *,
    rate_limit_per_min: int = 60,
    max_body_bytes: int = 8192,
) -> Settings:
    return Settings(
        station_tokens={hash_token("secret-token"): "rw-nord"},
        rate_limit_per_min=rate_limit_per_min,
        max_body_bytes=max_body_bytes,
    )


def _payload(**overrides):
    data = {
        "platform": "android",
        "token": "device-token-123",
        "title": "RTW 2: Einwirkzeit abgelaufen",
        "body": "Bitte Fahrzeug prüfen.",
        "url": "/fuhrpark/v/rtw-2/",
    }
    data.update(overrides)
    return data


def _headers(**overrides):
    data = {
        "Authorization": "Bearer secret-token",
        "Content-Type": "application/json",
    }
    data.update(overrides)
    return data


def test_healthz_reports_provider_status():
    ios = FakeProvider(DeliveryResult(202))
    client = TestClient(create_app(_settings(), providers={"ios": ios}))
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["providers"] == {"ios": True, "android": False}


def test_push_delivers_and_caches_idempotency():
    android = FakeProvider(DeliveryResult(202))
    client = TestClient(create_app(_settings(), providers={"android": android}))
    headers = _headers(**{"X-Idempotency-Key": "outbox-uuid-1"})

    r1 = client.post("/v1/push", headers=headers, json=_payload())
    r2 = client.post("/v1/push", headers=headers, json=_payload())
    assert r1.status_code == 202
    assert r2.status_code == 202
    assert len(android.sent) == 1


def test_push_maps_dead_token_to_410_and_caches():
    ios = FakeProvider(DeliveryResult(410, permanent_token_error=True))
    client = TestClient(create_app(_settings(), providers={"ios": ios}))
    headers = _headers(**{"X-Idempotency-Key": "outbox-uuid-dead"})

    r1 = client.post("/v1/push", headers=headers, json=_payload(platform="ios"))
    r2 = client.post("/v1/push", headers=headers, json=_payload(platform="ios"))
    assert r1.status_code == 410
    assert r1.json() == {"ok": False, "error": "token_gone"}
    assert r2.status_code == 410
    assert len(ios.sent) == 1


def test_push_unconfigured_provider_returns_503():
    client = TestClient(create_app(_settings(), providers={}))
    resp = client.post("/v1/push", headers=_headers(), json=_payload(platform="ios"))
    assert resp.status_code == 503
    assert resp.json()["error"] == "provider_unconfigured"


def test_push_rejects_bad_auth_content_type_size_and_payload():
    android = FakeProvider(DeliveryResult(202))
    client = TestClient(create_app(_settings(max_body_bytes=512), providers={"android": android}))

    assert client.post("/v1/push", json=_payload()).status_code == 401
    assert client.post("/v1/push", headers=_headers(Authorization="Bearer wrong"), json=_payload()).status_code == 401
    assert client.post("/v1/push", headers=_headers(**{"Content-Type": "text/plain"}), content="hi").status_code == 415
    assert client.post("/v1/push", headers=_headers(), content="{" + "a" * 600 + "}").status_code == 413
    assert client.post("/v1/push", headers=_headers(), content="{bad-json").status_code == 400
    assert client.post("/v1/push", headers=_headers(), content=json.dumps(["list"])).status_code == 400
    assert client.post("/v1/push", headers=_headers(), json=_payload(platform="windows")).status_code == 400
    assert client.post("/v1/push", headers=_headers(), json=_payload(token="")).status_code == 400
    assert client.post("/v1/push", headers=_headers(), json=_payload(title="x" * 121)).status_code == 400
    assert client.post("/v1/push", headers=_headers(), json=_payload(body="x" * 301)).status_code == 400
    assert client.post("/v1/push", headers=_headers(), json=_payload(url="https://evil.test/x")).status_code == 400
    assert client.post("/v1/push", headers=_headers(), json=_payload(url="//evil.test/x")).status_code == 400
    assert not android.sent


def test_push_rate_limit_returns_429_with_retry_after():
    android = FakeProvider(DeliveryResult(202))
    client = TestClient(create_app(_settings(rate_limit_per_min=2), providers={"android": android}))
    assert client.post("/v1/push", headers=_headers(), json=_payload()).status_code == 202
    assert client.post("/v1/push", headers=_headers(), json=_payload()).status_code == 202
    limited = client.post("/v1/push", headers=_headers(), json=_payload())
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
