# Reconciliation engine

Matches a payment response in the ledger to the claim it is about, decides automatically only when it is certain, and queues everything else for a named person. It never marks a payment as paid and never edits a ledger event.

## Status of each part

| Part | Status |
|---|---|
| Matching, amount checks, duplicate and conflict detection, delay detection, review queue, manual decisions with audit | Fully implemented |
| Run on synthetic responses | Working with synthetic data. Synthetic events are skipped, never reconciled |
| Run on authorised file imports | Working with authorised file imports. Only an attested or signature-verified source is auto-matched |
| Reconciliation against official PFMS, FAMS or bank data | Waiting for technical documentation and government permission. No official source is connected |
| Official sandbox / production | None connected |

## Pipeline (`government_integration/reconciliation/`)

1. **Select.** Real, unreconciled payment-response events of the caller's state. Synthetic events are
   skipped and counted.
2. **Duplicate check.** A response that repeats an earlier one from the same system and of the same
   type (same transaction reference, or same claim, amount and transaction date) is marked
   `duplicate` and is not counted as a second payment.
3. **Find candidates** (`matcher.py`). By claim number, transaction reference, batch, PFMS reference,
   worker, period and date, with weights from the rules. The identity score excludes the amount.
4. **Decide.** An automatic match needs all of:
   * a strong identifier (claim or transaction reference),
   * an identity score at or above `auto_threshold` and a lead of `min_gap` over the next candidate,
   * a success event (failed, returned and reversed are queued with their reason),
   * no conflicting report from another source system, and no second payment for the claim,
   * an expected and a reported amount that are equal (tolerance 0 by default, configurable),
   * a verified source (attested or signature valid). `require_verified_source` cannot be turned off.
5. **Otherwise queue** with a reason code and the candidates.

## Outcomes

| Status | When |
|---|---|
| `matched` | Every condition above holds. A `reconciled` ledger event is added |
| `amount_mismatch` | Partial payment (reported below expected) or overpayment |
| `missing_internal` | A response no claim matches |
| `missing_external` | A claim whose payment instruction was processed at least `delay_days` ago (default 7) and has no response yet. Queued once; a delay is not treated as a failure |
| `duplicate` | A repeat of an earlier response |
| `unresolved` | Uncertain match, source conflict, multiple payments, unverified source, failed, returned, reversed, missing amount |
| `resolved` | A person decided |

Review reason codes: `uncertain_match`, `unmatched_response`, `unverified_source`, `source_conflict`,
`multiple_payments`, `partial_payment`, `amount_mismatch`, `amount_missing`, `payment_failed`,
`payment_returned`, `payment_reversed`, `delayed_response`.

## Manual review

`POST /api/v1/integration/reconciliation/review/{id}/resolve` needs `integration:reconcile_resolve`
(BAM and admin), a signed-in named officer, a decision (accept or reject), a reason of at least ten
characters, and for acceptance a claim of the same state. Both decisions write an audit event. Acceptance
adds a `reconciled` ledger event naming the officer. Rejection closes the item without a ledger event.
A decision never edits a claim or a payment transaction.

## Configuration

A state can change weights, thresholds, the date window, the amount tolerance, the delay and the
candidate limit by saving a configuration for connector code `reconciliation` with a `match_rules` entry.
Unknown fields and out-of-range values are refused.

## Not covered

Official bank return codes, official PFMS reconciliation files and NPCI status codes are not
implemented because their specifications are not available to this project.
