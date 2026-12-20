# syntax=docker/dockerfile:1

FROM python:3.15.2-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app
RUN python -m venv /opt/venv

COPY requirements.lock .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --require-hashes -r requirements.lock

FROM python:3.15.2-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS runtime
RUN apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="staffeta-push-relay" \
      org.opencontainers.image.description="Zustandsloses Push-Relay (APNs & FCM) für Staffeta" \
      org.opencontainers.image.source="https://github.com/Katschko-IT/staffeta-push-relay" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.version="${APP_VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app
RUN groupadd --gid 10001 relay && useradd --uid 10001 --gid relay --create-home relay

COPY --from=builder /opt/venv /opt/venv
# pip wird zur Laufzeit nicht benötigt.
RUN rm -rf /opt/venv/bin/pip* /opt/venv/lib/python3.*/site-packages/pip \
        /opt/venv/lib/python3.*/site-packages/pip-*.dist-info \
        /usr/local/bin/pip* /usr/local/lib/python3.*/site-packages/pip \
        /usr/local/lib/python3.*/site-packages/pip-*.dist-info \
        /usr/local/lib/python3.*/ensurepip
COPY --chown=relay:relay relay relay

USER relay
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "relay.app:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
