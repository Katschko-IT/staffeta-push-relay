# Sicherheitshinweise

Sicherheitslücken bitte **nicht** als öffentliches Issue melden, sondern vertraulich über die GitHub Security Advisories dieses Repositories (`Security` → `Advisories` → `Report a vulnerability`).

## Vertrauensmodell

- Das Relay hält die APNs- und FCM-Schlüssel des App-Herausgebers.
- Betreiben ausschließlich hinter TLS (z. B. Caddy / Reverse-Proxy); `docker-compose.yml` bindet standardmäßig nur an `127.0.0.1:8095`.
- Jede Wache erhält ein eigenes, zufälliges `PUSH_RELAY_TOKEN` (mind. 256 Bit Entropie).
