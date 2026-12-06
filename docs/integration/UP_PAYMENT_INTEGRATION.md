# Uttar Pradesh payment integration

How an ASHA incentive payment is tracked for Uttar Pradesh (UP) in this application, and what is
real. Read `docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md` for the sources. The honest summary: **no UP
government system is connected.** What works is the tracking engine, demonstrated with synthetic
data and with files an authorised officer provides in this platform's own template.

## Status of each part

| Part | Status |
|---|---|
| Eleven-stage payment timeline built from ledger events only | Fully implemented |
| Event ledger (append-only), reconciliation engine, manual review, dead letters, freshness | Fully implemented |
| Worker dashboard, claim-level grievance, Hindi voice status, officer views (ANM, BCPM, MOIC, BAM, region) | Fully implemented; they show whatever the ledger holds |
| Mock adapters (activity and voucher, BCPM MIS, bank response) | Working with synthetic data. Labelled, never verified, never reconciled |
| File-import adapters (ASHA Incentive App, BCPM MIS, bank response) | Working with authorised file imports, in **our own CSV template, not an official format** |
| UP ASHA Incentive Application, live | Waiting for technical documentation (`DOCUMENTATION_PENDING`) |
| BCPM MIS, live | Waiting for technical documentation (`DOCUMENTATION_PENDING`) |
| Bank or PFMS payment response feed, live | Waiting for government permission and documentation (`AUTHORIZATION_PENDING`) |
| FAMS, PFMS, eKavach, HFR, NPCI | Waiting for technical documentation. See their specs |
| Connected to an official sandbox | None |
| Connected to official production | None |

No connector is `SANDBOX_CONNECTED` or `PRODUCTION_CONNECTED`. The first status of each live UP row
is the pending status above, and the database refuses a connected status without a recorded
authorisation.

## The chain, and what is verified

The approval chain ASHA, ANM, BCPM, MOIC, BAM comes from the IHAT page (a technical partner's
publication). BAM uploading a sheet to PFMS is mentioned there too. Whether UP's FAMS or bank feed
reports each later stage is **not verified**, so a stage with no evidence shows as unknown and is
never filled in from a neighbouring stage.

| # | Stage | Evidence comes from |
|---|---|---|
| 1 | Activity recorded | ASHA Incentive App file, or mock |
| 2 | Voucher submitted | ASHA Incentive App file, or mock |
| 3 to 6 | ANM verified, BCPM entered, MOIC approved, BAM processed | BCPM MIS file (stages `anm_verified`, `bcpm_entered`, `moic_approved`, `bam_processed`, plus rejections), or mock |
| 7 | FAMS accepted or rejected | Bank response file only if the file carries it |
| 8 | PFMS accepted or rejected | Bank response file only if the file carries it |
| 9 | Payment instruction processed | Bank response file |
| 10 | Bank or payment response received | Bank response file: success, failed, returned, reversed |
| 11 | Transaction reconciled | Written by the reconciliation engine or a named officer |

## Rules that hold everywhere

* **Approval is not payment.** Stage 5 or 8 never sets "paid". Payment is confirmed only by a
  non-synthetic stage 10 success that is verified (attested by a named officer, or signature
  verified from a live source).
* **Synthetic data is never evidence.** Mock events are marked `is_synthetic`, forced to unverified,
  skipped by reconciliation, and shown as "SYNTHETIC" apart from real events.
* **A missing event is "not available"**, not a guess. A stale response says how old it is.
* **Nothing initiates a payment.** There is no approve, pay or submit endpoint
  (`test_no_approval_or_payment_endpoint_is_exposed`).

## Loading real UP data today

1. A BAM or administrator with `payments:import` uploads a CSV in the platform template through
   `POST /api/v1/integration/connectors/<system>_file/import` (or the console).
2. The file is validated whole; a bad file stores nothing and reports every problem.
3. Only an officer holding `payments:attest`, signed in under their own name, may attest the file.
   An unattested file is `schema_valid`: it shows as reported, not as confirmed.
4. The same file imported twice adds nothing.

The templates are in `docs/templates/` and `tests/fixtures/government/`. Converting a real export to
a template is a manual step the state must authorise. Reading a real UP export directly needs its
layout from the system owner.

## Reconciliation of bank responses

A bank or payment response is matched to a claim by claim number or transaction reference, never
guessed. Amount differences, partial payments, duplicates, conflicting sources, returns and reversals
go to the review queue. See `docs/integration/RECONCILIATION_ENGINE.md`.

## Open questions for the UP owners

See section 11 of `docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md` (which system returns which status, the
official file formats, the identifier that ties a voucher to a payment line, the current head-wise
rates, who may authorise read-only access).
