# Staffeta Push-Relay

Zustandsloses HTTP-Relay für native Push-Benachrichtigungen (**APNs** für iOS und **FCM HTTP v1** für Android) der Begleit-App von [Staffeta (Rettungswache-Wachbuch)](https://github.com/Katschko-IT/Rettungswache-Wachbuch).

## Warum ein Relay?

Die Schlüssel für Apple (APNs) und Google (FCM) gehören zum Herausgeber der App, nicht zu jeder einzelnen selbst gehosteten Wache. Der Wachenserver sendet Push-Anfragen über `PUSH_RELAY_URL` + `PUSH_RELAY_TOKEN` (Bearer) an dieses Relay.

## Datenschutz & Sicherheitsprinzipien

- **Zustandslos:** Keine Datenbank; es werden keine Nachrichten, Titel, Texte, URLs oder Gerätetokens gespeichert.
- **Inhaltsfreie Logs:** Es werden ausschließlich `station`, `platform`, `status`, `latency_ms` und `cached` protokolliert (`uvicorn --no-access-log`).
- **Token-Hashing:** Stations-Geheimnisse werden beim Start per SHA-256 gehasht und mit `hmac.compare_digest` geprüft.
- **Idempotenz ohne Payload:** `X-Idempotency-Key` wird nur als `sha256(station:key) -> status_code` im begrenzten TTL-Speicher gehalten.
- **Rate-Limit je Wache:** Schützt APNs/FCM-Kontingente (`RELAY_RATE_LIMIT_PER_MIN`, Standard 120/min).
- **Fail-closed:** Ohne konfigurierten Provider (und ohne explizites `RELAY_DRY_RUN=true`) antwortet das Relay mit `503`.

## API-Vertrag

- `GET /healthz` → `200 {"ok": true, "version": "...", "dry_run": false, "providers": {"ios": true, "android": true}}`
- `POST /v1/push` (`Authorization: Bearer <token>`, `Content-Type: application/json`, optional `X-Idempotency-Key`):

```json
{
  "platform": "ios",
  "token": "<APNs- oder FCM-Gerätetoken>",
  "title": "RTW 2: Einwirkzeit abgelaufen",
  "body": "Desinfektion abgeschlossen. Bitte Fahrzeug prüfen.",
  "url": "/fuhrpark/v/rtw-2/"
}
```

| Status | Bedeutung |
| --- | --- |
| `202` | An APNs/FCM übergeben |
| `400` | Ungültige Anfrage / ungültige relative URL |
| `401` | Ungültiges oder fehlendes Bearer-Token |
| `410` | Gerätetoken dauerhaft ungültig (Wachenserver entfernt das Gerät) |
| `413` | Request-Körper zu groß (`> RELAY_MAX_BODY_BYTES`) |
| `415` | Nicht `application/json` |
| `429` | Rate-Limit überschritten (`Retry-After`) |
| `502` | Upstream-Fehler (APNs/FCM) |
| `503` | Plattform-Provider nicht konfiguriert |

## Konfiguration

Siehe [`.env.example`](.env.example). Mindestens `RELAY_TOKENS` (oder `RELAY_TOKENS_FILE`) sowie die Zugangsdaten für FCM (`FCM_PROJECT_ID`, `FCM_SERVICE_ACCOUNT_FILE`) und/oder APNs (`APNS_KEY_ID`, `APNS_TEAM_ID`, `APNS_BUNDLE_ID`, `APNS_PRIVATE_KEY_FILE`) setzen.

## Lokale Entwicklung & Tests

```bash
pip install --require-hashes -r requirements.lock -r requirements-ci.lock
ruff check relay tests
ruff format --check relay tests
mypy relay tests
pytest --cov=relay --cov-fail-under=90
```

## Lizenz

Veröffentlicht unter der GNU Affero General Public License v3.0 oder später ([LICENSE](LICENSE)).
