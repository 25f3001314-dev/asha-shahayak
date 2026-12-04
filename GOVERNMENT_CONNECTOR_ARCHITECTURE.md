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
| `government_integration/` package, state registry, connector status tables | **Planned** (FEAT-002) |
| UP mock and file-import connectors, sync engine, timeline, reconciliation | **Planned** (FEAT-003) |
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
