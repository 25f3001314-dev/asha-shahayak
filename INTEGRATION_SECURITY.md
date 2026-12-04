# Integration security

The controls that protect the government integration layer, and the limits of each. Where a control is single-process or untested against a real service, it says so.

## Status of each part

| Part | Status |
|---|---|
| Role-based access, state isolation, encrypted credentials, masked beneficiary data, append-only evidence, audit, webhook signatures, request signing, retention of raw payloads | Fully implemented, tested on SQLite and PostgreSQL |
| Rate limiting of the webhook, file import and console endpoints | Fully implemented as an in-process limiter, **single process only** |
| Tested with synthetic callers and a mock server | Working with synthetic data |
| Webhook signatures from a real government system | Waiting for government permission and technical documentation. The scheme is this project's own HMAC design, not any state's |
| TLS termination, reverse-proxy limits, network allow-lists, key management service, backups | Not part of the application. Deployment responsibility (see below) |
| Penetration test, load test, third-party review | Not done |
| Official sandbox / production | None connected |

## Access control

* **Permissions** (`auth/permissions.py`) follow least privilege. Integration permissions are
  `integration:view`, `manage`, `credentials`, `ledger_read`, `ledger_write`, `reconcile_view`,
  `reconcile_run`, `reconcile_resolve`, `payments:import`, `payments:attest` and the tracking views.
  The administrator holds all. The state officer reads. The BAM imports, attests and reconciles.
  District and block roles read. An ASHA sees only her own payments. Anonymous callers get 401.
* **State isolation** (`government_integration/access.py`). Every query goes through `StateScope`. A
  user with a state sees that state only. A user with no state sees nothing. Only an administrator
  with no state spans states. Writing under another state, or attaching another state's claim, worker
  or batch, is refused. Tests: `test_cross_state_reads_and_writes_return_nothing`,
  `test_state_isolation_over_the_api`, `test_state_isolation_for_sync_and_timeline`,
  `test_state_isolation_for_reconciliation_and_review`.
* **Worker data.** A worker reaches only her own timeline, resolved by her registered ASHA id. An id
  held by two workers resolves to nobody.

## Secrets

* Credentials are stored encrypted (Fernet, `ASHA_INTEGRATION_ENCRYPTION_KEYS`, comma separated; the first key encrypts, all decrypt, so rotation works) or as the **name** of an environment variable.
  With no key configured, storing a secret fails. It never falls back to plaintext.
* No API returns a secret. `describe` returns the name, kind, storage type, a 12-character keyed
  fingerprint, expiry and revocation. `use_secret` hands the value to a callback (for example request
  signing) and no further. Configuration values that look like secrets are refused.
* Logs, error messages and `detail` JSON pass through `sanitize.py`, which removes keys that look like
  a secret, token, password or authorisation header, and personal fields.
* Tests: `test_credentials_are_encrypted_and_never_returned`,
  `test_configure_schedule_credentials_certificate_test_and_diagnostics_never_leak_secrets`,
  `test_authentication_failure_is_never_retried_and_no_token_is_leaked`,
  `test_secrets_tokens_and_personal_fields_are_stripped_from_stored_payloads`.

## Personal data

* No Aadhaar, phone number, bank account number, IFSC or PAN is stored. Payload fields that look like
  these are stripped before storage, and the canonical JSON schemas refuse unknown properties.
* Beneficiary and PFMS identifiers are stored as a keyed hash (HMAC-SHA256, `ASHA_INTEGRATION_HASH_KEY`)
  plus a masked form with the last four characters.
* **Nothing personal reaches a language or speech service.** The integration package imports no
  speech or language module (`test_the_integration_package_imports_no_speech_or_language_service`).
  Payment answers are built from ledger facts through `factset.py` and checked by `validator.py`. The
  speech services (Sarvam) only transcribe the worker's audio and read out a reply that passed the
  validator. The platform holds no beneficiary bank information to pass on.

## Immutable records

The ledger, event details, connector status history, error logs, provenance records and the platform
audit trail are append-only through database triggers on SQLite and PostgreSQL. Corrections are new
events. Raw payloads are the one exception: they expire by design, and the ledger keeps their hash.

## Signed requests and webhooks

* Outbound and inbound calls use an HMAC-SHA256 signature over method, path, timestamp, nonce and the
  body hash (`core/request_signing.py`). The timestamp tolerance is 300 seconds.
* The webhook endpoint (`POST /api/v1/integration/webhooks/{state_code}/{connector_code}`, see
  `docs/WEBHOOKS.md`) accepts a call only when the connector is LIVE, enabled and in an authorised
  connected status, the signature verifies against the stored secret, the timestamp is fresh and the
  nonce has not been seen. A refused call is recorded without the body, and the answer reveals no
  secret. Bodies over 256 KB are refused.
* Tests: `test_webhook_replay_bad_signature_stale_timestamp_and_wrong_status_are_refused`,
  `test_webhook_refusals_leak_nothing_and_store_nothing`.

## Rate limiting

`government_integration/rate_limit.py` is a sliding-window limiter, per caller address and per
endpoint group (webhook, import, console). The default is 120 calls a minute
(`ASHA_INTEGRATION_RATE_LIMIT_PER_MINUTE`, 0 turns it off). Over the limit the answer is 429 with
`Retry-After`.

**Limits of this control:** counters are in memory, so each process counts alone. With several workers
or replicas the effective limit is the limit times the process count, and a restart resets it. Behind a
proxy the caller address is the proxy's unless forwarded headers are trusted. The existing sign-in
endpoints have their own account lockout. A deployment that faces the internet should also limit at the
reverse proxy or gateway. The existing application had no general rate limiter before V3.

## Retention

| Data | Kept | Mechanism |
|---|---|---|
| Ledger rows, hashes, audit trail | Indefinitely, append-only | Not deleted |
| Raw integration payloads (encrypted) | `ASHA_INTEGRATION_PAYLOAD_RETENTION_DAYS` (90) | `retention.py` deletes rows past `retain_until`, daily by default, and audits the count |
| WhatsApp message content | 30 days | Existing job |
| Draft complaints, expired memory, finished sessions | Existing windows | Existing job |

## Deployment responsibilities

Terminate TLS in front of the app (the cookie flag defaults to secure), run PostgreSQL in production
and keep SQLite for local use, keep keys outside the repository (environment or a secret manager),
run migrations (`python -m asha_shahayak.cli migrate`), back up the database (not tested here), and run a
single application process unless the rate limit is also enforced at the gateway. The `Dockerfile` and
`docker-compose.yml` follow this but **were not built or run** (no Docker daemon was available).

## Not tested

Behaviour under real load, multi-process rate limiting, real TLS and proxy headers, restore from
backup, key rotation across a live database, and any real government endpoint (never contacted).
