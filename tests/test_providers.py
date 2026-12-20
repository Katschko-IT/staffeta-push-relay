"""Tests for FCM HTTP v1, APNs HTTP/2, and DryRun providers."""

from __future__ import annotations

import json

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from relay.providers import ApnsProvider, DryRunProvider, FcmProvider, PushMessage


def _rsa_service_account_json() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return json.dumps(
        {
            "project_id": "test-project",
            "client_email": "relay@test-project.iam.gserviceaccount.com",
            "private_key": pem,
            "token_uri": "https://oauth2.test/token",
        }
    )


def _ec_p256_pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


def _msg(platform: str) -> PushMessage:
    return PushMessage(platform=platform, token="tok-123", title="Titel", body="Inhalt", url="/fuhrpark/")


async def test_dry_run_provider_returns_202():
    res = await DryRunProvider().send(_msg("android"))
    assert res.status_code == 202


async def test_fcm_provider_sends_and_caches_token():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if str(request.url) == "https://oauth2.test/token":
            return httpx.Response(200, json={"access_token": "oauth-tok", "expires_in": 3600})
        return httpx.Response(200, json={"name": "projects/test-project/messages/1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = FcmProvider(
            project_id="test-project",
            service_account_json=_rsa_service_account_json(),
            endpoint_base="https://fcm.test",
            client=client,
        )
        r1 = await provider.send(_msg("android"))
        r2 = await provider.send(_msg("android"))
    assert r1.status_code == 202
    assert r2.status_code == 202
    assert calls.count("https://oauth2.test/token") == 1


async def test_fcm_provider_maps_unregistered_to_410():
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.test/token":
            return httpx.Response(200, json={"access_token": "oauth-tok", "expires_in": 3600})
        return httpx.Response(
            404,
            json={"error": {"details": [{"errorCode": "UNREGISTERED"}]}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = FcmProvider(
            project_id="test-project",
            service_account_json=_rsa_service_account_json(),
            endpoint_base="https://fcm.test",
            client=client,
        )
        res = await provider.send(_msg("android"))
    assert res.status_code == 410
    assert res.permanent_token_error is True


async def test_apns_provider_success_and_gone():
    statuses = iter([200, 400, 500])

    def handler(_request: httpx.Request) -> httpx.Response:
        code = next(statuses)
        if code == 400:
            return httpx.Response(400, json={"reason": "BadDeviceToken"})
        return httpx.Response(code)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = ApnsProvider(
            key_id="KEYID12345",
            team_id="TEAMID1234",
            bundle_id="de.katschko.staffeta",
            private_key_pem=_ec_p256_pem(),
            use_sandbox=True,
            client=client,
        )
        r_ok = await provider.send(_msg("ios"))
        r_bad = await provider.send(_msg("ios"))
        r_err = await provider.send(_msg("ios"))
    assert r_ok.status_code == 202
    assert r_bad.status_code == 410
    assert r_bad.permanent_token_error is True
    assert r_err.status_code == 502


async def test_fcm_error_paths_and_network_failure():
    def fail_token(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    def raise_net(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    def unregistered_via_message(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.test/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        return httpx.Response(400, json={"error": {"message": "Requested registration token is invalid"}})

    sa = _rsa_service_account_json()
    for handler, expected in (
        (fail_token, 502),
        (raise_net, 502),
        (unregistered_via_message, 410),
    ):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = FcmProvider(
                project_id="test-project",
                service_account_json=sa,
                endpoint_base="https://fcm.test",
                client=client,
            )
            res = await provider.send(_msg("android"))
            assert res.status_code == expected


async def test_apns_network_failure_and_invalid_json_body():
    def raise_net(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    def bad_json(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, content=b"not-json")

    pem = _ec_p256_pem()
    for handler in (raise_net, bad_json):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ApnsProvider(
                key_id="KEYID12345",
                team_id="TEAMID1234",
                bundle_id="de.katschko.staffeta",
                private_key_pem=pem,
                client=client,
            )
            assert (await provider.send(_msg("ios"))).status_code == 502


def test_build_providers_from_settings():
    from relay.app import _build_providers
    from relay.config import Settings

    cfg = Settings(
        fcm_project_id="proj",
        fcm_service_account_json=_rsa_service_account_json(),
        apns_key_id="KID",
        apns_team_id="TID",
        apns_bundle_id="de.katschko.staffeta",
        apns_private_key_pem=_ec_p256_pem(),
    )
    assert cfg.fcm_configured is True
    assert cfg.apns_configured is True
    built = _build_providers(cfg)
    assert set(built) == {"android", "ios"}
