# Inbound webhooks

A state system that really offers webhooks can deliver payment events to
`POST /api/v1/integration/webhooks/{state_code}/{connector_code}`. **No government system is known to
send them to this application.** The signature scheme below is this project's own HMAC design, to be
agreed with a sender, not any state's specification. Everything here was tested only with synthetic
signed calls.

| Part | Status |
|---|---|
| Endpoint, signature check, replay protection, rate limit, ledger write | Fully implemented |
| Tests with synthetic signed calls | Working with synthetic data |
| A real government sender, sandbox or production | None. Waiting for government permission and technical documentation |

## When a call is accepted

All of these must hold, otherwise the answer is 401 (or 413, 429) and nothing enters the ledger:

1. The connector exists in that state, is `LIVE` mode and enabled, and its status is
   `SANDBOX_CONNECTED` or `PRODUCTION_CONNECTED` (that is, it was authorised and tested first).
2. A `webhook_secret` credential (kind `hmac_secret`) is stored for the connector.
3. The signature verifies, the timestamp is within 300 seconds, and the nonce is new.
4. The body is at most 256 KB, valid JSON, and holds one to 500 valid events.
5. The caller is under the rate limit.

## Signing

Headers: `X-Asha-Timestamp` (Unix seconds), `X-Asha-Nonce` (unique per call, at most 120 characters),
`X-Asha-Signature` (hex).

```
signature = HMAC_SHA256(secret, METHOD + "\n" + PATH + "\n" + timestamp + "\n" + nonce + "\n" + SHA256_hex(body))
```

`PATH` is the request path as received, for example `/api/v1/integration/webhooks/UP/pfms_feed`.
Because the path, method and body hash are signed, a captured signature cannot be reused elsewhere.

```python
import hashlib, hmac, time, uuid
body = b'{"events": [...]}'
path = "/api/v1/integration/webhooks/UP/pfms_feed"
ts, nonce = str(int(time.time())), uuid.uuid4().hex
message = "\n".join(["POST", path, ts, nonce, hashlib.sha256(body).hexdigest()]).encode()
signature = hmac.new(secret, message, hashlib.sha256).hexdigest()
```

## Body

```json
{"events": [{
  "external_event_id": "E-1",
  "event_type": "payment_success",
  "claim_number": "CLM-1",
  "transaction_reference": "UTR-1",
  "pfms_reference": null,
  "batch_number": null,
  "amount_paise": 30000,
  "occurred_at": "2026-04-12T10:00:00+05:30",
  "transaction_date": "2026-04-12",
  "stage_marker": null
}]}
```

`event_type` is one of the ledger event types (`docs/integration/PAYMENT_EVENT_MODEL.md`). `occurred_at` needs a UTC
offset. `amount_paise` is a whole number. Keys that look like a phone, Aadhaar, account or secret are
stripped before the body is stored (encrypted) and are never needed.

## Results

| Answer | Meaning |
|---|---|
| 200 `{"accepted": n, "duplicates": m}` | Recorded. An event id seen before is a duplicate and adds nothing |
| 401 | Refused: one generic answer for an unknown or non-accepting connector, bad or stale signature or missing nonce; a replayed nonce or malformed body (after authentication) has its own reason. The reason never reveals a secret |
| 413 | Body too large |
| 429 | Rate limit (`Retry-After` is set) |
| 503 | Integration encryption is not configured |

Accepted events are stored with verification `signature_valid`, mode `live`. A call that passes
authentication leaves a row in `integration_webhook_events`. A call that fails authentication (unknown
or non-accepting connector, missing nonce, bad or stale signature) leaves no row and gets one generic
401 ("the request could not be authenticated"). A signed event that the ledger refuses (for example a
reused event id with different content) is quarantined in the dead-letter queue, counted as `rejected`
in the answer, and does not undo the rest of the batch or the nonce.
