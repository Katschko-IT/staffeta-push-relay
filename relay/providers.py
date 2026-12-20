"""APNs (HTTP/2 ES256) and FCM (HTTP v1 RS256) push providers."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

_FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
_APNS_PROD_BASE = "https://api.push.apple.com"
_APNS_SANDBOX_BASE = "https://api.sandbox.push.apple.com"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _encode_jwt(header: dict[str, Any], payload: dict[str, Any], signer: Callable[[bytes], bytes]) -> str:
    signing_input = f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}.{_b64url(json.dumps(payload, separators=(',', ':')).encode())}"
    signature = signer(signing_input.encode("ascii"))
    return f"{signing_input}.{_b64url(signature)}"


@dataclass(frozen=True)
class PushMessage:
    platform: str
    token: str
    title: str
    body: str
    url: str


@dataclass(frozen=True)
class DeliveryResult:
    status_code: int
    permanent_token_error: bool = False


class PushProvider(Protocol):
    async def send(self, message: PushMessage) -> DeliveryResult: ...


class DryRunProvider:
    """No-op provider for local tests when ``RELAY_DRY_RUN=true``."""

    async def send(self, message: PushMessage) -> DeliveryResult:
        return DeliveryResult(status_code=202)


class FcmProvider:
    """Firebase Cloud Messaging HTTP v1 provider using a service account JSON."""

    def __init__(
        self,
        *,
        project_id: str,
        service_account_json: str,
        token_uri: str = "https://oauth2.googleapis.com/token",  # noqa: S107 - public OAuth endpoint URL, no secret
        endpoint_base: str = "https://fcm.googleapis.com",
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        info = json.loads(service_account_json)
        self._project_id = project_id
        self._client_email = str(info["client_email"])
        private_key = serialization.load_pem_private_key(str(info["private_key"]).encode("utf-8"), password=None)
        if not isinstance(private_key, rsa.RSAPrivateKey):
            raise ValueError("FCM service account private_key must be an RSA key.")
        self._private_key = private_key
        self._token_uri = str(info.get("token_uri") or token_uri)
        self._endpoint = f"{endpoint_base.rstrip('/')}/v1/projects/{project_id}/messages:send"
        self._client = client
        self._clock = clock
        self._access_token: str | None = None
        self._access_expires_at: float = 0.0

    def _build_assertion(self) -> str:
        now = int(self._clock())
        header = {"alg": "RS256", "typ": "JWT"}
        claims = {
            "iss": self._client_email,
            "scope": _FCM_SCOPE,
            "aud": self._token_uri,
            "iat": now,
            "exp": now + 3600,
        }

        def sign(data: bytes) -> bytes:
            return self._private_key.sign(data, asym_padding.PKCS1v15(), hashes.SHA256())

        return _encode_jwt(header, claims, sign)

    async def _get_access_token(self, client: httpx.AsyncClient) -> str:
        now = self._clock()
        if self._access_token and self._access_expires_at - 60 > now:
            return self._access_token
        assertion = self._build_assertion()
        response = await client.post(
            self._token_uri,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        if response.status_code != 200:
            raise RuntimeError(f"FCM OAuth token exchange failed with HTTP {response.status_code}")
        payload = response.json()
        token = str(payload["access_token"])
        expires_in = int(payload.get("expires_in", 3600))
        self._access_token = token
        self._access_expires_at = now + expires_in
        return token

    async def send(self, message: PushMessage) -> DeliveryResult:
        own_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=10.0, follow_redirects=False)
        try:
            access_token = await self._get_access_token(client)
            payload = {
                "message": {
                    "token": message.token,
                    "notification": {"title": message.title, "body": message.body},
                    "data": {"url": message.url},
                }
            }
            response = await client.post(
                self._endpoint,
                headers={"Authorization": f"Bearer {access_token}"},
                json=payload,
            )
        except httpx.HTTPError, RuntimeError, ValueError, KeyError:
            return DeliveryResult(status_code=502)
        finally:
            if own_client:
                await client.aclose()

        if 200 <= response.status_code < 300:
            return DeliveryResult(status_code=202)
        if response.status_code == 404 or _is_fcm_unregistered(response):
            return DeliveryResult(status_code=410, permanent_token_error=True)
        return DeliveryResult(status_code=502)


def _is_fcm_unregistered(response: httpx.Response) -> bool:
    if response.status_code not in {400, 404, 410}:
        return False
    try:
        error = response.json().get("error", {})
    except ValueError:
        return False
    details = error.get("details", [])
    if isinstance(details, list):
        for detail in details:
            if isinstance(detail, dict) and detail.get("errorCode") == "UNREGISTERED":
                return True
    message = str(error.get("message", "")).lower()
    return "registration token" in message or "unregistered" in message


class ApnsProvider:
    """Apple Push Notification service HTTP/2 provider with ES256 JWT auth."""

    def __init__(
        self,
        *,
        key_id: str,
        team_id: str,
        bundle_id: str,
        private_key_pem: str,
        use_sandbox: bool = False,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._key_id = key_id
        self._team_id = team_id
        self._bundle_id = bundle_id
        private_key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
        if not isinstance(private_key, ec.EllipticCurvePrivateKey):
            raise ValueError("APNs private key must be an EC (P-256) key.")
        self._private_key = private_key
        self._base_url = _APNS_SANDBOX_BASE if use_sandbox else _APNS_PROD_BASE
        self._client = client
        self._clock = clock
        self._jwt: str | None = None
        self._jwt_issued_at: float = 0.0

    def _get_jwt(self) -> str:
        now = self._clock()
        if self._jwt and now - self._jwt_issued_at < 45 * 60:
            return self._jwt
        header = {"alg": "ES256", "kid": self._key_id}
        claims = {"iss": self._team_id, "iat": int(now)}

        def sign(data: bytes) -> bytes:
            der_sig = self._private_key.sign(data, ec.ECDSA(hashes.SHA256()))
            r, s = decode_dss_signature(der_sig)
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")

        self._jwt = _encode_jwt(header, claims, sign)
        self._jwt_issued_at = now
        return self._jwt

    async def send(self, message: PushMessage) -> DeliveryResult:
        own_client = self._client is None
        client = self._client or httpx.AsyncClient(http2=True, timeout=10.0, follow_redirects=False)
        try:
            response = await client.post(
                f"{self._base_url}/3/device/{message.token}",
                headers={
                    "authorization": f"bearer {self._get_jwt()}",
                    "apns-topic": self._bundle_id,
                    "apns-push-type": "alert",
                    "apns-priority": "10",
                },
                json={
                    "aps": {
                        "alert": {"title": message.title, "body": message.body},
                        "sound": "default",
                    },
                    "url": message.url,
                },
            )
        except httpx.HTTPError:
            return DeliveryResult(status_code=502)
        finally:
            if own_client:
                await client.aclose()

        if response.status_code == 200:
            return DeliveryResult(status_code=202)
        if response.status_code == 410 or _is_apns_bad_token(response):
            return DeliveryResult(status_code=410, permanent_token_error=True)
        return DeliveryResult(status_code=502)


def _is_apns_bad_token(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    try:
        reason = str(response.json().get("reason", ""))
    except ValueError:
        return False
    return reason in {"BadDeviceToken", "Unregistered"}
