"""Starlette ASGI app implementing the Staffeta Push-Relay contract."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from relay.auth import authenticate_station
from relay.config import Settings, load_settings
from relay.limits import IdempotencyCache, RateLimiter
from relay.providers import ApnsProvider, DryRunProvider, FcmProvider, PushMessage, PushProvider
from relay.version import APP_VERSION

logger = logging.getLogger("staffeta_push_relay")

ALLOWED_PLATFORMS = frozenset({"ios", "android"})
MAX_TOKEN_LEN = 512
MAX_TITLE_LEN = 120
MAX_BODY_LEN = 300
MAX_URL_LEN = 200
MAX_IDEMPOTENCY_KEY_LEN = 128


def _validate_message(raw: Any) -> PushMessage | str:
    if not isinstance(raw, dict):
        return "JSON body must be an object."
    platform = raw.get("platform")
    if not isinstance(platform, str) or platform not in ALLOWED_PLATFORMS:
        return "platform must be 'ios' or 'android'."
    token = raw.get("token")
    if not isinstance(token, str) or not token.strip() or len(token) > MAX_TOKEN_LEN:
        return "token must be a non-empty string up to 512 characters."
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE_LEN:
        return "title must be a non-empty string up to 120 characters."
    body = raw.get("body", "")
    if not isinstance(body, str) or len(body) > MAX_BODY_LEN:
        return "body must be a string up to 300 characters."
    url = raw.get("url", "/")
    if not isinstance(url, str) or len(url) > MAX_URL_LEN or not url.startswith("/") or url.startswith("//"):
        return "url must be a relative path starting with a single '/'."
    return PushMessage(platform=platform, token=token.strip(), title=title, body=body, url=url)


def _build_providers(settings: Settings) -> dict[str, PushProvider]:
    providers: dict[str, PushProvider] = {}
    if settings.dry_run:
        dry = DryRunProvider()
        providers["ios"] = dry
        providers["android"] = dry
        return providers
    if settings.fcm_configured:
        providers["android"] = FcmProvider(
            project_id=settings.fcm_project_id,
            service_account_json=settings.fcm_service_account_json,
            token_uri=settings.fcm_token_uri,
            endpoint_base=settings.fcm_endpoint_base,
        )
    if settings.apns_configured:
        providers["ios"] = ApnsProvider(
            key_id=settings.apns_key_id,
            team_id=settings.apns_team_id,
            bundle_id=settings.apns_bundle_id,
            private_key_pem=settings.apns_private_key_pem,
            use_sandbox=settings.apns_use_sandbox,
        )
    return providers


def create_app(
    settings: Settings | None = None,
    providers: dict[str, PushProvider] | None = None,
) -> Starlette:
    cfg = settings if settings is not None else load_settings()
    active_providers = providers if providers is not None else _build_providers(cfg)
    limiter = RateLimiter(limit=cfg.rate_limit_per_min)
    idempotency = IdempotencyCache(
        ttl_seconds=cfg.idempotency_ttl_seconds,
        max_keys=cfg.idempotency_max_keys,
    )

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "version": APP_VERSION,
                "dry_run": cfg.dry_run,
                "providers": {
                    "ios": "ios" in active_providers,
                    "android": "android" in active_providers,
                },
            }
        )

    async def push(request: Request) -> JSONResponse:
        started = time.monotonic()
        station_id = authenticate_station(request.headers.get("authorization", ""), cfg.station_tokens)
        if station_id is None:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)

        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return JSONResponse({"ok": False, "error": "unsupported_media_type"}, status_code=415)

        raw_body = await request.body()
        if len(raw_body) > cfg.max_body_bytes:
            return JSONResponse({"ok": False, "error": "payload_too_large"}, status_code=413)

        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except UnicodeDecodeError, json.JSONDecodeError:
            return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)

        validated = _validate_message(parsed)
        if isinstance(validated, str):
            return JSONResponse({"ok": False, "error": validated}, status_code=400)

        idem_key = request.headers.get("x-idempotency-key", "").strip()
        if idem_key and len(idem_key) <= MAX_IDEMPOTENCY_KEY_LEN:
            cached = idempotency.get(station_id, idem_key)
            if cached is not None:
                latency_ms = int((time.monotonic() - started) * 1000)
                logger.info(
                    "push_delivery station=%s platform=%s status=%d latency_ms=%d cached=true",
                    station_id,
                    validated.platform,
                    cached,
                    latency_ms,
                )
                return _response_for_status(cached)

        allowed, retry_after = limiter.allow(station_id)
        if not allowed:
            return JSONResponse(
                {"ok": False, "error": "rate_limit"},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )

        provider = active_providers.get(validated.platform)
        if provider is None:
            return JSONResponse({"ok": False, "error": "provider_unconfigured"}, status_code=503)

        result = await provider.send(validated)
        if idem_key and len(idem_key) <= MAX_IDEMPOTENCY_KEY_LEN and result.status_code in {202, 410}:
            idempotency.set(station_id, idem_key, result.status_code)

        latency_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "push_delivery station=%s platform=%s status=%d latency_ms=%d cached=false",
            station_id,
            validated.platform,
            result.status_code,
            latency_ms,
        )
        return _response_for_status(result.status_code)

    return Starlette(
        debug=False,
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/v1/push", push, methods=["POST"]),
        ],
    )


def _response_for_status(status_code: int) -> JSONResponse:
    if status_code == 202:
        return JSONResponse({"ok": True}, status_code=202)
    if status_code == 410:
        return JSONResponse({"ok": False, "error": "token_gone"}, status_code=410)
    return JSONResponse({"ok": False, "error": "upstream_error"}, status_code=status_code)


def app_factory() -> Starlette:
    return create_app()
