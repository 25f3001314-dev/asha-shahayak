# Payment event model

The canonical record of what a government or bank source reported about a payment: the event ledger (`payment_event_ledger`) and the details beside it. The ledger records reports. It never decides that something was paid.

## Status of each part

| Part | Status |
|---|---|
| Ledger table, append-only triggers on SQLite and PostgreSQL, idempotency, corrections, encrypted raw payload with retention | Fully implemented |
| Event details (amount, references, period) in `payment_event_details` | Fully implemented |
| Synthetic events (mock sources) | Working with synthetic data. Marked `is_synthetic`, forced `unverified` |
| File-import events | Working with authorised file imports. `schema_valid`, or `attested` by a named officer |
| Signature-verified live events (webhook) | Fully implemented and tested with synthetic signed calls. No official source sends them |
| Official sandbox | None connected. Waiting for government permission |
| Official production | None connected. Waiting for government permission |
| Demo journeys (V4, `cli demo-story`) | Synthetic only. Written as mock events, so the database forces them to be unverified and never confirmed, even for the smooth journey |
| Rejection reason from a source (FAMS, PFMS, bank) | **Not stored.** The ledger keeps the outcome, not why. Views show UNKNOWN for the cause |
| Official event vocabularies of PFMS, FAMS, eKavach, bank or NPCI | Waiting for technical documentation. Event types here are this platform's own |

## An event

| Field | Meaning |
|---|---|
| `id`, `state_code` | Identifier and the state the event belongs to |
| `worker_id`, `claim_id`, `payment_batch_id` | Our records the event was matched to. Empty when no certain match exists. The event is then kept by its external reference alone |
| `payment_status_event_id` | Link to the older confirmation table when the same fact drives a transaction |
| `external_system`, `external_reference` | The reporting system and its own reference |
| `event_type` | One of the closed list below |
| `previous_status`, `new_status` | The source's wording or a stage marker (for example `bam_processed`) |
| `source_timestamp`, `received_at` | When the source says it happened, and when we stored it |
| `verification_result` | `unverified`, `schema_valid`, `signature_valid`, `attested`, `rejected` |
| `source_payload_hash` | SHA-256 of the canonical payload. Kept after the raw payload expires |
| `correlation_id`, `idempotency_key`, `actor_identity` | Tracing, de-duplication key (unique), who or what recorded it |
| `source_mode`, `is_synthetic` | `mock`, `file_import` or `live`. A mock event is always synthetic (database CHECK) |
| `correction_of_event_id`, `correction_reason` | Set on a correction |
| `sync_run_id` | The synchronisation run that produced it |

Event types: `activity_reported`, `claim_submitted`, `claim_verified`, `claim_approved`,
`claim_rejected`, `sent_to_payment_system`, `payment_processing`, `payment_success`,
`payment_failed`, `payment_returned`, `payment_reversed`, `reconciled`, `status_observed`,
`correction`. `status_observed` carries a stage marker word in `new_status`
(`bcpm_entered`, `bam_processed`, `fams_accepted`, `fams_rejected`, `pfms_accepted`,
`pfms_rejected`).

`payment_event_details` holds the amount in integer paise, ASHA id, claim number, transaction
reference, PFMS reference, batch reference, period and transaction date. Money is always paise.

## Guarantees

* **Append-only.** A trigger refuses UPDATE and DELETE on the ledger and the details. History is
  never rewritten (`test_ledger_refuses_update_and_delete_and_history_is_preserved`).
* **Idempotent.** The same idempotency key and payload returns the existing event. The same key with
  a different payload is refused and the sync engine sends it to the dead-letter queue, so a source
  cannot rewrite history.
* **Corrections are new events.** A correction points at the original; the original stays. The
  timeline shows the original as corrected and uses the correction.
* **Mock is never evidence.** A mock event is synthetic and unverified whatever the caller passed.
* **Demo events are never a payment.** The V4 demo story writes only mock events. A claim with only
  synthetic events shows `SYNTHETIC`, `payment.confirmed` is false, and any real event removes the demo
  badge (`demo_marker.py`). Stages 1 to 6 of a real claim come from the claim service, not the ledger.
* **No personal data.** Aadhaar, phone, account, IFSC, PAN, password, secret, token and authorisation
  keys are stripped (recursively) before a payload is stored (`sanitize.py`).
* **Raw payload.** Encrypted (Fernet) in `integration_raw_payloads` with a `retain_until` date
  (`ASHA_INTEGRATION_PAYLOAD_RETENTION_DAYS`, default 90). The retention job deletes expired rows. The
  ledger row and its hash stay.
* **State scoped.** Every row has `state_code`. A user reads and writes only their own state, and a
  claim, worker or batch of another state cannot be attached.

## From event to stage

`tracking/stages.py` maps an event type or stage marker to one of eleven stages and an outcome
(reached, rejected, failed, returned, reversed). The timeline (`tracking/payment_timeline.py`) then
applies:

* A stage with no evidence is UNKNOWN. Nothing is inferred from a neighbour.
* Real evidence beats synthetic evidence. If only synthetic events exist the stage shows SYNTHETIC.
* Approval (stage 5) and PFMS acceptance (stage 8) never mean paid.
* Payment is confirmed only by a non-synthetic stage 10 success that is attested or signature
  verified. An unverified success shows as "reported, not confirmed".
* A response older than the stale limit (48 hours by default) is flagged stale, with its date.
* Failed, returned and reversed outcomes are shown as the source reported them and are never paid.

## Schemas

JSON schemas of the canonical contracts (worker, activity, claim, approval, payment, reconciliation)
are in `docs/schemas/`, generated by `tools/export_contracts.py`. They refuse unknown properties, which
is how a payload carrying a phone or account number is rejected.
