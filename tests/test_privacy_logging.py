"""Privacy and Push-Worker contract compatibility tests."""

from __future__ import annotations

import logging

from starlette.testclient import TestClient

from relay.app import create_app
from relay.config import Settings, hash_token
from relay.providers import DeliveryResult, PushMessage


class _OkProvider:
    async def send(self, _message: PushMessage) -> DeliveryResult:
        return DeliveryResult(202)


def test_logs_never_contain_payload_url_device_token_or_bearer_secret(caplog):
    bearer = "super-secret-station-bearer-999"
    device_token = "device-tok-sensitive-888"
    title = "SENSITIVE_TITLE_RTW_2"
    body = "SENSITIVE_BODY_TEXT"
    url = "/fuhrpark/v/secret-vehicle/"

    app = create_app(
        Settings(station_tokens={hash_token(bearer): "rw-privacy"}),
        providers={"android": _OkProvider()},
    )
    client = TestClient(app)
    with caplog.at_level(logging.INFO, logger="staffeta_push_relay"):
        resp = client.post(
            "/v1/push",
            headers={
                "Authorization": f"Bearer {bearer}",
                "Content-Type": "application/json",
                "X-Idempotency-Key": "idem-privacy-1",
            },
            json={
                "platform": "android",
                "token": device_token,
                "title": title,
                "body": body,
                "url": url,
            },
        )
    assert resp.status_code == 202
    joined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "rw-privacy" in joined
    for forbidden in (bearer, device_token, title, body, url):
        assert forbidden not in joined


def test_push_worker_payload_shape_accepted():
    """Matches core/management/commands/push_worker.py _deliver_relay 1:1."""
    app = create_app(
        Settings(station_tokens={hash_token("worker-token"): "rw-test"}, dry_run=True),
    )
    client = TestClient(app)
    resp = client.post(
        "/v1/push",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer worker-token",
            "X-Idempotency-Key": "42",
        },
        json={
            "platform": "ios",
            "token": "apns-hex-token",
            "title": "RTW 2: Einwirkzeit abgelaufen",
            "body": "Desinfektion abgeschlossen. Bitte Fahrzeug prüfen und den Status selbst freigeben.",
            "url": "/fuhrpark/v/rtw-2/",
        },
    )
    assert 200 <= resp.status_code < 300
