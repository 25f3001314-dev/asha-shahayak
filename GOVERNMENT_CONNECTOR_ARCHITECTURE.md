# Government connector architecture (V3)

Companion to `GOVERNMENT_INTEGRATION_RESEARCH.md`. It adapts the V3 specification to the code
that exists. The specification names `backend/app/government_integration/`; that path does not
exist here. The package is `asha_shahayak/`, so the V3 code goes in
`asha_shahayak/government_integration/`.

## 1. Principles (non-negotiable, already enforced in part by the database)

1. This application observes government payment systems. It never initiates a payment, never
   approves one on behalf of an official, and never edits a government record.
2. A status shown to a worker is only ever one that a recorded event supports. No event, no status.
   "Not available yet" is a valid answer and is shown as such.
3. A synthetic (mock) event can never become authoritative and is always labelled.
4. A government system is contacted only through a connector whose state is `CONFIGURED` or later,
   with written authorisation recorded, and only with credentials held outside the database.
5. No Aadhaar, phone number or account number is stored (existing test enforces it). Connector
   payloads are stored only after a field allow-list strips these.
6. No LLM sees personal data or states a payment fact. Voice answers come from the existing
   `factset.py` and `validator.py` pipeline, fed from the event ledger.

## 2. Implementation status (what exists, what is planned)

| Part | State at the end of FEAT-001 |
|---|---|
| Existing `connectors/` (mock, file import, ingest, routes) | Fully implemented, synthetic data and our own CSV template |
| Existing payment tables and DB rules | Fully implemented |
| `government_integration/` package: interface, registry, status rules, credentials, signing, identity mapping, event ledger, 18 tables (migration 0007) | **Implemented** (FEAT-002) |
| UP mock and file-import adapters, transports, sync engine, job queue, timeline, reconciliation (migration 0008, section 13) | **Implemented** (FEAT-003) |
| Worker dashboard, grievance by claim, Hindi voice status, officer dashboards | **Planned** (FEAT-004) |
| PFMS, FAMS, eKavach, HFR, NPCI connector shells (documentation pending) | **Planned** (FEAT-005) |
| Official sandbox or production connection | **Not possible today.** Waiting for government permission and technical documentation |

## 3. Connector status vocabulary

Stored per (state, connector) in a table with a CHECK constraint, using one closed enum.

| Status | Meaning | May call an external system? |
|---|---|---|
| `NOT_CONFIGURED` | Connector code exists, nothing set up for the state | No |
| `DOCUMENTATION_PENDING` | Target system known, no technical specification in hand | No |
| `AUTHORIZATION_PENDING` | Specification in hand, written permission or credentials not yet granted | No |
| `CONFIGURED` | Permission recorded, endpoints and secret references set, not yet verified against the system | Health check only |
| `SANDBOX_CONNECTED` | A verified connection to the owner's sandbox | Sandbox only |
| `PRODUCTION_CONNECTED` | A verified connection to production, recorded with the authorising reference | Yes |
| `SYNC_FAILED` | Last sync failed; retry policy applies | Yes, with backoff |
| `DEGRADED` | Partial results, repeated errors or stale data beyond a threshold | Yes |
| `DISABLED` | Turned off by an administrator | No |

Rules the code and database will enforce:

* The status can only move to `SANDBOX_CONNECTED` or `PRODUCTION_CONNECTED` if an authorisation
  reference and the approving user are recorded (CHECK constraint on the row).
* Transitions are recorded in an append-only history table.
* The default on creation is `NOT_CONFIGURED`. A seeded PFMS, FAMS, eKavach, HFR or NPCI connector
  starts at `DOCUMENTATION_PENDING`, because no specification is in this repository.
* Connector mode and status are separate. A `MOCK` or `FILE_IMPORT` connector has a status too, but
  neither can ever produce `PRODUCTION_CONNECTED`.
* The UI and the voice answers show the status. `DEGRADED`, `SYNC_FAILED` and any non-connected
  state add a visible "data may be out of date" line instead of hiding the gap.

## 4. Package layout

```
asha_shahayak/
  connectors/                      EXISTING, kept and reused
    base.py                        Connector ABC, PaymentStatusRecord, errors
    mock.py, file_import.py        mock and our-template import
    ingest.py                      PaymentIngestService (idempotent, mode isolated)
    routes.py                      POST /api/v1/payments/import
  government_integration/          NEW
    __init__.py
    status.py                      ConnectorStatus enum, transition rules
    contracts.py                   canonical, state-neutral records (ClaimRecord, PaymentEvent, ...)
    registry.py                    connector registry keyed by (state_code, system)
    service.py                     status transitions, authorisation checks, sync orchestration
    sync.py                        sync engine, retry with backoff, cursor, run records
    mapping.py                     field mapping and identity mapping (hashes only)
    sanitize.py                    allow-list that strips banned personal fields
    timeline.py                    claim payment timeline built from ledger events
    reconcile.py                   reconciliation over the existing reconciliation_records
    routes.py                      admin and officer endpoints
    states/
      __init__.py                  state registry (state code to config)
      base.py                      StateProfile: workflow stages, heads, system list
      up/
        profile.py                 UP stages and systems
        mock.py                    UP synthetic scenario connector
        file_import.py             UP approved-file import (our template until a format is documented)
        pfms.py, fams.py, ekavach.py, bcpm_mis.py, hfr.py, npci.py
                                   shells in DOCUMENTATION_PENDING; raise NotSupported until documented
```

The six UP system shells exist so that status and gaps are visible in the admin view. They contain
no endpoint, no field names and no authentication code. Their health check reports the status and
the reason ("documentation pending") without a network call.

Adding a state later means adding `states/<code>/` and a row, with no change to core modules.

## 5. State isolation

* Every V3 table carries `state_code` (a short fixed code, `UP` first). Queries always filter on it.
* Connector configuration, credentials references, field mappings, workflow stage lists and rate
  sources are per state. A state's records are never visible through another state's connector.
* Role permissions are extended with a state scope, so a district or state officer sees only their
  own state. This reuses the existing jurisdiction fields on workers and the permission matrix in
  `auth/permissions.py`, and does not replace them.
* Secrets are not stored in the database. The configuration row holds a reference name (an
  environment variable or secret-store key), never the secret. Logs and `detail` JSON pass through
  `sanitize.py`.
* Tests will create two states and assert that a UP connector run cannot read, write or reconcile
  a record of the second state.

## 6. Extend or add: decisions

### 6.1 `payment_status_events` versus a new `payment_event_ledger`

**Decision: extend `payment_status_events`. Do not add a second ledger table.**
The spec's "payment event ledger" is this table.

Reasons:

* It already is a ledger: append-only through triggers on SQLite and PostgreSQL, idempotent on
  `(source, external_event_id)`, with the `mock_not_authoritative` and `file_import_needs_attester`
  CHECKs, links to claim, batch and transaction, and an `integration_log_id`.
* A second table would duplicate those rules and split "what happened" across two places, which
  invites the exact inconsistency a transparency layer must avoid. Claim `paid_amount_paise` and
  the ingest service already read this table.
* Adding nullable columns is migration-safe for existing rows and tests. Append-only blocks UPDATE
  and DELETE, not `ALTER TABLE ADD COLUMN`.

What changes in migration 0007+:

* Add nullable columns: `state_code`, `connector_code`, `stage` (canonical stage), `external_status`
  (the source's own wording, kept verbatim for audit), `payload_checksum`, `sync_run_id`.
* Widen the `event_type` CHECK only if a canonical stage cannot be represented by the existing
  values (`FAMS_REJECTED`, `PFMS_REJECTED` and friends already exist). Any widening is a new
  migration that rebuilds the constraint on both databases.
* Backfill `state_code` for existing rows with a default of `UP`, as the app is UP-first.
* Existing triggers stay. A test proves UPDATE and DELETE are still refused after the migration.

Trade-off accepted: a table that carries both generic and state-specific columns. The raw
source-specific detail stays in the `payload` JSON, not in new columns.

### 6.2 `integration_logs` versus a new `connector_sync_runs`

**Decision: extend `integration_logs`. The spec's "connector sync run" is one `integration_logs`
row with `operation='sync'`.**

Reasons:

* It already holds what a run needs: connector, operation, mode, direction, status
  (`started`, `success`, `partial`, `failed`), start and finish times, received, accepted and
  rejected counts, error code and message, request id, idempotency key, source checksum, actor.
* `payment_status_events.integration_log_id` already links events to the run that produced them.
  A parallel table would need a second link and a migration of that foreign key.
* Different needs are additive: a cursor or watermark, attempt number, next retry time, and state.

What changes in migration 0007+:

* Add nullable columns: `state_code`, `connector_config_id`, `attempt`, `next_retry_at`, `cursor`
  (opaque text, no personal data), `duration_ms`.
* Add an index on `(state_code, connector, started_at)`.
* Keep the mode CHECK. The `status` set is unchanged; connector health uses the new status table,
  not this one, so the two meanings never mix.

**New tables are justified only where nothing existing fits.** The table list is below.

## 7. Tables for migration 0007 and later

| Table | Purpose | Phase |
|---|---|---|
| `states` | Registry of state codes, names, enabled flag | FEAT-002 |
| `connector_configs` | One row per (state, system, mode): status (vocabulary above), endpoint reference, secret reference name, authorisation reference, approver, last health result, enabled | FEAT-002 |
| `connector_status_history` | Append-only record of every status transition, who, why, evidence reference | FEAT-002 |
| `identity_mappings` | Maps an external identifier hash (ASHA ID, beneficiary code, sanction number) to our `workers` or `claims`, per state and system. Hashes only, no raw identifiers beyond what `workers` holds | FEAT-002 |
| `field_mappings` | Per state and system: external field to canonical field, with version and approver | FEAT-002 |
| `import_files` | Registry of approved file imports: checksum, size, uploader, approver, state, parse result, quarantine flag. Content is not stored in the database | FEAT-003 |
| `reconciliation_runs` | A run that groups existing `reconciliation_records`, with source, period and summary counts | FEAT-003 |
| `webhook_receipts` | Verified inbound webhook calls (signature result, timestamp, replay key) before processing. Created only when a documented webhook exists | FEAT-005 |
| `state_workflow_configs` | Per state stage list and which systems evidence which stage | FEAT-005 |

Not new tables (existing ones are extended): payment events (`payment_status_events`), sync runs
(`integration_logs`), grievances (`grievances`, add a claim link if missing), reconciliation
results (`reconciliation_records`).

Every new table follows the existing conventions: `uuid_pk`, `UTCDateTime`, `JSONType`, closed
enums with `check_in`, money as integer paise, append-only triggers where the table is evidence,
migrations written by hand and tested on both databases, and `test_models_and_migrations_have_not_drifted` green.

## 8. Connector contract

The canonical contracts are plain dataclasses in `contracts.py`. External records are converted to
them by a mapping, never used directly. Every record carries `state_code`, `source`, `source_mode`,
`external_event_id`, the source's own status text, and `observed_at`.

The existing `Connector` ABC is reused. New methods are added only where V3 needs them
(for example `sync(cursor)` and `describe()` returning status and gaps). Unsupported operations keep
raising `NotSupported`. `submit_authorized_records` stays unimplemented for every government
system, because this application does not submit payments.

## 9. Sync, retry and failure handling

* A sync run is one `integration_logs` row. A run is idempotent per `(connector, window)` through
  the idempotency key, and individual events through `(source, external_event_id)`.
* Failures use bounded exponential backoff with jitter and a circuit breaker per connector config;
  repeated failure moves the connector to `SYNC_FAILED`, and stale data moves it to `DEGRADED`.
  Krama-Core was read only as a pattern reference for retry, circuit breaker and health modules; no code is copied.
* There is no background job runner in the repository today. The first version exposes an explicit
  admin-triggered sync and a CLI command. A scheduler or outbox is a separate, later decision and is not assumed here.

## 10. What stays out of scope

* Calling any government endpoint. Until written authorisation and documentation exist, every real
  system stays in `DOCUMENTATION_PENDING` or `AUTHORIZATION_PENDING`.
* Reading or replaying private web endpoints, scraping portals, or storing government credentials.
* Producing a payment status that no event supports. A missing event shows as "not available".
* Official PFMS, FAMS or bank file layouts. Until they are documented, file import accepts only
  this platform's template, and the research document says so.

## 11. Revised decisions and the spec table mapping (FEAT-002)

FEAT-002 reconciled the specification's 16 table names with sections 6 and 7 above. Two earlier
decisions changed once the field list for the ledger was written down; the rest stands.

### 11.1 What changed from sections 6 and 7, and why

* **`payment_event_ledger` is a new table, not an extension of `payment_status_events`.** The spec
  needs previous and new status, a correction link, a verification result, a payload hash, a
  correlation id, a globally unique idempotency key and an encrypted payload with retention.
  `payment_status_events` is keyed on `(source, external_event_id)` and its CHECKs tie it to
  transaction confirmation (`mock_not_authoritative`, `file_import_needs_attester`). Adding these
  columns would mix two jobs. The ledger therefore carries no authority: it records what a source
  reported, and links to `payment_status_events` (`payment_status_event_id`) when the same fact
  also drives a transaction. Whether something counts as paid is still decided only by the
  existing transaction rules. The risk named in 6.1 (two places saying what happened) is handled
  by that link and by the rule that ledger rows can never confirm a payment.
* **`connector_sync_runs` is a new table that points at `integration_logs`** (`integration_log_id`).
  The log row stays the record of the operation (counts, error, checksum). The run row holds what
  a log row does not: attempt number, next retry time, cursor before and after.
* **`connector_configs` and `identity_mappings` from section 7 became `integration_connectors`,
  `state_connector_configurations` and `worker_identity_mappings`**, the spec's names. The status
  vocabulary, the CHECK rules in section 3 and the append-only history (`connector_status_history`,
  an extra table beyond the spec's 16) are as described there.
* **`integration_raw_payloads` (extra table)** holds the encrypted raw payload with a
  `retain_until` date. It is separate so the ledger can stay strictly append-only while expired
  payloads are deleted. The ledger keeps the payload hash.
* Existing `payment_status_events`, `integration_logs` and `reconciliation_records` are **not
  altered**. Nothing in 0007 touches an existing table.

### 11.2 The spec's 16 tables

| Spec table | Provided by | Notes |
|---|---|---|
| `integration_connectors` | `integration_connectors` (new) | One row per (state, connector). Holds status, mode, authorisation, production test evidence. CHECKs refuse connected states without authorisation and `production_connected` without a passed test. |
| `connector_credentials_metadata` | `connector_credentials_metadata` (new) | Name, kind, fingerprint, expiry, revocation, and either Fernet ciphertext or an environment reference. No API returns the secret. |
| `connector_sync_runs` | `connector_sync_runs` (new), linked to `integration_logs` | Run-level retry and cursor state. Operation counts and errors stay in `integration_logs`. |
| `connector_sync_cursors` | `connector_sync_cursors` (new) | Unique per (connector, stream). |
| `external_system_references` | `external_system_references` (new) | External reference to our claim, batch, transaction, worker or activity. |
| `worker_identity_mappings` | `worker_identity_mappings` (new) | See section 12. |
| `facility_identity_mappings` | `facility_identity_mappings` (new) | Facility code, HFR id, district, block, PHC, sub-centre, with validity dates and a conflict link. |
| `external_activity_records` | `external_activity_records` (new) | An external system's version of an activity, kept apart from `activities`. Unique per payload hash, so a changed record is a new row. |
| `external_claim_records` | `external_claim_records` (new) | Same idea for claims. Amounts in paise. |
| `payment_event_ledger` | `payment_event_ledger` (new, links to `payment_status_events`) | See 11.1. Append-only by trigger on SQLite and PostgreSQL. |
| `payment_reconciliation_records` | `payment_reconciliation_records` (new, links to `reconciliation_records`) | Expected against observed amount per claim. Payment-level reconciliation stays in the existing table. |
| `integration_error_logs` | `integration_error_logs` (new, links to `integration_logs`) | One row per error, sanitised message, append-only. |
| `integration_webhook_events` | `integration_webhook_events` (new) | Replay key unique per (state, connector). A `verified` row needs `signature_valid`. |
| `state_connector_configurations` | `state_connector_configurations` (new) | Versioned non-secret settings and workflow stages. Keys that look like secrets are refused. |
| `scheme_mappings` | `scheme_mappings` (new) | State scheme and head codes to ours, with validity dates. |
| `data_provenance_records` | `data_provenance_records` (new) | One row per imported field: source system, mode, source field, payload hash, transformation, importer. Append-only. |

Every table carries `state_code`. Access goes through `StateScope`
(`government_integration/access.py`): a user sees only their own state, a user with no state sees
nothing, and only an admin account with no state covers all states.

## 12. Identity mapping rules

`worker_identity_mappings` links ASHA id, government worker id, internal worker id, external
beneficiary id, PFMS beneficiary code, facility code, HFR id and the district, block, PHC and
sub-centre codes. Nothing assumes two systems share an identifier: a government worker id is
scoped to its source system, and the same value in two systems is two unrelated identifiers.

* The beneficiary id and PFMS beneficiary code are stored as a keyed hash (HMAC-SHA256 with
  `ASHA_INTEGRATION_HASH_KEY`) plus a masked form showing the last four characters. The raw values
  are not stored.
* **Duplicate:** proposing the same mapping again returns the existing row.
* **Conflict:** an identifier already held by a different worker produces a `conflicted` row and
  also flags the earlier row. A conflicted identifier resolves as "ambiguous". Only
  `resolve_conflict`, called with a user id and a reason, decides, and code never merges.
* **Transfer:** the old mapping ends the day before the effective date (`superseded`) and a new
  one starts, pointing back through `transferred_from_id`. Lookup takes a date, so history stays
  correct.
* **Provenance:** `record_provenance` writes one `data_provenance_records` row per imported field.

## 13. Adapters, synchronisation, timeline and reconciliation (FEAT-003)

**Adapters** (`adapters/`): UP ASHA Incentive Application (stages 1 and 2), BCPM MIS (stages 3 to 6)
and the bank payment response. Each has a mock mode (synthetic, `is_synthetic`, never verified, skipped
by reconciliation) and a file-import mode that reads this platform's own CSV template. The templates are
not official government formats. LIVE mode has no implementation: `get_adapter(..., LIVE)` raises, and
the live connector rows are seeded as `documentation_pending` (ASHA app, BCPM MIS) and
`authorization_pending` (bank response). Connector codes: `<system>` (live), `<system>_file`,
`<system>_mock`.

**Transports** (`transports/`): `csv_importer` (whole-file validation), `xml_validator` (defusedxml, no
DTD or entities), `sftp_client` (interface, in-memory fake, cursor-based `poll_new_files`, no SSH
dependency), `rest_client` (timeout, retries with exponential backoff 0.5 s, 1 s, 2 s..., one token
refresh, auth failures never retried, https only, refuses a connector that may not call out),
`webhook_receiver` (HMAC over method, path, timestamp, nonce and body hash; nonce replay protection in
`integration_webhook_events`; only for LIVE connectors in an authorised connected status), `file_exporter`
(spreadsheet-formula safe). Webhooks are never assumed: no connector here uses one.

**Synchronisation** (`synchronization/`): a database-backed queue (`sync_jobs`, `FOR UPDATE SKIP LOCKED`
on PostgreSQL), no broker. `run_pending` is what a worker calls on a timer; `enqueue_due` schedules polls
only where `poll_interval_minutes` is configured and the connector is allowed to contact out (file
connectors are never polled). Retries use exponential backoff (default 30 s doubling to 1 h, 5 attempts);
exhausted or non-retryable jobs and poison records land in `dead_letter_items` (encrypted body, replay or
discard with a reason). Cursors advance only after the batch is stored. Re-importing a file is recognised
by checksum and each event by its idempotency key. A connector with repeated failures moves to
`sync_failed` and returns to its earlier connected status after a success. `freshness` and `sync_health`
give last success, age, failure counts, open dead letters and pending jobs.

**Timeline** (`tracking/`): eleven stages from ledger events. No evidence is `UNKNOWN`, never inferred
from a neighbouring stage. `payment.confirmed` is true only for a verified (attested or signature valid),
non-synthetic stage 10 success; approval and PFMS acceptance never set it. Synthetic-only evidence shows
`SYNTHETIC`; real evidence wins over synthetic. Corrected events are not evidence. Data older than 48 hours
is flagged stale with an `as_of` time. `payment_event_details` holds amount and references per event
(the ledger itself has no amount column and is append-only).

**Reconciliation** (`reconciliation/`): configurable weights over claim, transaction, batch, PFMS
reference, worker, amount, period and date (connector code `reconciliation`, key `match_rules`). Automatic
match needs a strong identifier, an identity score at the threshold with a clear lead, an equal amount,
one payment for the claim, agreeing sources and an attested or signed source. Everything else becomes a
`reconciliation_review_items` row with the reason (`uncertain_match`, `unmatched_response`,
`partial_payment`, `amount_mismatch`, `multiple_payments`, `source_conflict`, `payment_failed`,
`payment_returned`, `payment_reversed`, `unverified_source`, `delayed_response`, `amount_missing`).
Duplicates are recorded as `duplicate` without a review. A person with `integration:reconcile_resolve`
(BAM, admin) accepts (naming the claim) or rejects with a reason of at least 10 characters; this writes an
audit event `integration.reconciliation.manual` and, for acceptance, a `reconciled` ledger event naming
the officer. Reconciliation never changes a claim, a payment transaction or an existing ledger event.

**Routes** (`/api/v1/integration`): connectors, health, file import (needs `payments:import`; attesting
needs `payments:attest`), claim timeline, dead letters, reconciliation run, review queue and resolve. New
permissions: `integration:reconcile_view`, `integration:reconcile_run`, `integration:reconcile_resolve`.
Grants: BAM gets ledger read plus all three; district officer gets ledger read and reconcile view; state
officer gets integration view, ledger read and reconcile view.

**Test profile**: pytest marker `govint` (`pytest -m govint`), synthetic fixtures in
`tests/fixtures/government/`, no network and no real endpoint.
