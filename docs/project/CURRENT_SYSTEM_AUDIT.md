# ASHA Sahayak Current System Audit

> **Status update (2026-12-04):** this document describes the repository as audited, at commit
> `c676859`. The critical and high findings that were fixed afterwards, and those that were not,
> are tracked in [docs/PLATFORM_FOUNDATION.md](../PLATFORM_FOUNDATION.md#4-audit-findings-status).

**Audit date:** 2026-12-04  
**Repository:** `25f3001314-dev/asha-shahayak`  
**Audited commit:** `c676859338b92d1d773aa302f84bd29151ebd5df`  
**Audited branch:** `main`  
**Audit mode:** Source inspection and local test execution; no feature code changed

> The V2 master prompt received for this audit ends mid-sentence after `Adapt names and routes to th...`. This document covers every complete requirement received before that point. The missing remainder must be supplied before implementation scope is finalized.

## 1. Executive Summary

ASHA Sahayak is a functional hackathon prototype, not yet a production government payment platform. Its strongest existing capability is a cautious, voice-first transparency flow:

1. A MOIC (or BCPM) officer uploads an ASHA registry and payment-status CSV.
2. An ASHA sends a text or voice message through WhatsApp or the browser demo.
3. Deterministic rules extract a small set of activities, dates, counts, and reported amounts.
4. The application compares the report with an explicitly sample-only rate card and the uploaded block record.
5. Evidence states and an output validator prevent unsupported amounts, dates, and payment statuses from being stated in the primary WhatsApp flow.
6. A gap can create a complaint draft, which the ASHA must explicitly confirm.
7. Receipts are linked across intake, ledger, complaint, and response records.

The repository contains useful foundations that must be preserved:

- FastAPI and SQLite implementation.
- Signed Meta WhatsApp webhook handling.
- Sarvam Saaras ASR and Bulbul TTS adapters.
- ffmpeg audio conversion.
- Hindi/Awadhi-oriented deterministic extraction.
- Evidence facts and response validation.
- External-message idempotency.
- Officer CSV uploads and dashboard.
- Sender-to-ASHA registry binding.
- Complaint confirmation and receipt propagation.
- Existing tests and explicit `SAMPLE_ONLY` warnings.

The repository does **not** currently implement the V2 government-payment domain:

- No normalized worker profile, activity, claim, claim-item, approval-action, payment-transaction, payment-batch, reconciliation, state, scheme, facility, or connector entities.
- No ANM, BCPM/BPM, MOIC, BAM, district, state, or administrator identities and permissions.
- No PostgreSQL adapter or Alembic migrations.
- No eKavach, BCPM MIS, FAMS, PFMS, or bank connector.
- No authoritative government rate card.
- No durable queue, transactional outbox, dead-letter queue, or background worker.
- No multi-state workflow/configuration engine.
- No role-specific worker, ANM, BCPM, MOIC, BAM, district, or state dashboard.

Several current behaviors are production blockers. The highest-risk findings are unauthenticated access to worker payment data through the mounted demo, fail-open WhatsApp worker isolation when registry configuration is absent, indefinite raw webhook/PII retention, shared dashboard tokens in URLs, and financial comparisons based on sample-only rates.

## 2. Audit Scope and Method

The audit inspected:

- All 25 Python package modules under `asha_shahayak/`.
- `demo_test_bot/` backend and browser UI.
- Both HTML interfaces.
- `README.md`, `docs/project/PROJECT_REPORT.md`, `.env.example`, `.gitignore`, and `pyproject.toml`.
- All bundled CSV files and `seed_demo.py`.
- The privacy, terms, and data-deletion pages.
- All 24 test files.
- Git branch, remote, head commit, and working-tree state.

No `CONTRIBUTING.md` was present. The working tree was clean before this audit document was created.

Static findings were checked against source rather than accepted from `README.md` or `docs/project/PROJECT_REPORT.md`. The historical report is useful, but several details in it are stale; those differences are recorded below.

## 3. Baseline Test Results

### 3.1 Environment preparation

The initial system Python did not have project dependencies installed. Test collection stopped with 14 import errors for packages including `httpx`, `pydantic`, and `rapidfuzz`. An ignored repository-local `.venv` was therefore created and the declared `.[dev]` dependencies were installed. This did not alter tracked source files.

### 3.2 Unlocked dependency resolution failure

A clean install from the current broad dependency ranges resolved, among other packages:

- FastAPI `0.165.1`
- Starlette `1.10.0`
- OpenTelemetry API `1.46.0`

That environment produced:

- **125 passed**
- **25 failed**
- **2 skipped**

The 25 failures shared an environment-level root cause in FastAPI native telemetry:

```text
TypeError: get_logger() takes 1 positional argument but 3 positional arguments
(and 1 keyword-only argument) were given
```

This is evidence that the unpinned ranges in `pyproject.toml` do not currently produce a reproducible working environment.

### 3.3 Application baseline within the declared FastAPI range

FastAPI was then set to `0.115.14`, which is within the repository's declared `>=0.115,<1` range.

Without `ASHA_SESSION_SALT`:

- **149 passed**
- **1 failed**
- **2 skipped**

The failure was `test_combined_dashboard_upload_replaces_both_datasets`; registry import correctly refused to operate without a session salt. The test fixture implicitly depends on an environment setting it does not declare.

With `ASHA_SESSION_SALT=audit-test-salt`:

- **150 passed**
- **2 skipped**
- **0 failed**
- **1 deprecation warning**

The two skipped audio tests require ffmpeg. Provider integrations are mocked; this run does not prove live Meta or Sarvam connectivity.

### 3.4 Baseline conclusion

The application behavior has a green baseline under a compatible dependency set and a configured salt, but the repository cannot currently reproduce that result from `pyproject.toml` alone. Before feature work, the project needs:

- A tested dependency lock or constraints file.
- Explicit test fixtures for all required environment settings.
- A CI workflow that runs the supported Python/dependency matrix.
- A deliberate compatibility policy for FastAPI/Starlette upgrades.

## 4. Repository and Runtime Architecture

### 4.1 Technology stack

Declared in `pyproject.toml:1-31`:

- Python `>=3.11,<4.0`.
- FastAPI.
- Pydantic Settings.
- SQLite via Python's standard library.
- pandas for a startup CSV path.
- RapidFuzz for deterministic fuzzy matching.
- Jinja2 for the officer dashboard.
- httpx for provider calls.
- Sarvam SDK.
- uvicorn.
- pytest and pytest-asyncio.

External runtime tools:

- `ffmpeg` for audio conversion and outgoing Opus audio.
- `ffprobe` for duration checks.

There is no SQLAlchemy, Alembic, psycopg, asyncpg, Redis, task queue, or workflow engine dependency.

### 4.2 Application shape

`asha_shahayak/api.py:65-175` creates one module-global FastAPI app. There is no application factory. It mounts:

- Versioned machine endpoints.
- Officer dashboard routes.
- Meta WhatsApp webhook routes.
- Handlers imported directly from `demo_test_bot.main` for the public browser demo.

Dependencies create SQLite store objects around the configured database path. Each store creates or alters its own tables in its constructor. This makes the system a small modular monolith at the module level, but the database and service boundaries are ad hoc.

### 4.3 Current data flow

```text
Text or voice input
  -> intake receipt
  -> optional audio conversion and Sarvam ASR
  -> deterministic intent/extraction
  -> sample rate-card lookup
  -> expected/reported gap calculation
  -> hash-linked ledger entry and gap trace
  -> optional uploaded officer-status lookup
  -> evidence FactSet
  -> deterministic response
  -> response validator
  -> optional Sarvam TTS
  -> WhatsApp text/voice response
```

The browser demo has a second, separate payment-summary path that bypasses the reconciliation FactSet and output validator.

### 4.4 Module inventory

| Module | Current responsibility |
|---|---|
| `asha_shahayak/api.py` | App construction, API-key auth, machine APIs, middleware, route mounting |
| `config.py` | Environment-backed settings and cached settings provider |
| `dashboard.py` | Officer token checks, dashboard data, CSV imports, complaint reason, binding reset |
| `whatsapp.py` | Webhook verification, message processing, registration, complaints, replies |
| `meta.py` | Meta Graph API text/media/audio operations |
| `asr.py` | ASR protocol, unconfigured stub, Sarvam SDK adapter |
| `audio.py` | WAV conversion, duration checks, OGG/Opus conversion |
| `tts.py` | Sarvam Bulbul TTS and request-shape fallback |
| `extraction.py` | Activity/month/count/amount/date extraction and emergency detection |
| `dates.py` | IST relative-day and weekday resolution |
| `intent.py` | Greeting, follow-up, grievance, and payment-status intent rules |
| `rules.py` | CSV rate-card loading, effective-date selection, amount helper |
| `gaps.py` | Expected-versus-reported difference and trace |
| `reconciliation.py` | Main extraction-to-ledger/status/complaint orchestration |
| `factset.py` | Evidence states and facts |
| `validator.py` | Outgoing amount/date/status validation and safe fallback |
| `storage.py` | Idempotent intake receipt store |
| `ledger.py` | Hash-linked ledger rows and gap traces |
| `complaints.py` | Complaint draft/decision/reason/confirmation state |
| `session.py` | Salted sender query memory with a 30-minute TTL |
| `registry.py` | Salted phone hashes, ASHA binding, CSV import, reset |
| `status.py` | Officer-status schema, CSV import, aliases, lookup |
| `data_handler.py` | Separate in-memory pandas CSV loader used only at startup |
| `confidence.py` | Confidence bands; currently test-only |
| `demo_test_bot/main.py` | Public browser app, direct status summaries, direct Sarvam HTTP flow |

## 5. Verified Existing Features

### 5.1 Machine intake and reconciliation

- `POST /v1/intake` accepts `whatsapp`, `ivr`, or `sms`, creates a receipt, and deduplicates on external message ID (`api.py:85-103`).
- `POST /v1/reconcile` saves the intake, performs reconciliation synchronously, and can retry a previously failed receipt (`api.py:107-139`).
- Emergency text returns a medical-safety response and does not create a payment claim.
- `POST /v1/complaints/{complaint_id}/decision` records the first confirm/reject decision and makes it final (`api.py:142-153`).
- All three machine routes fail closed unless a non-empty configured API key matches `x-api-key` (`api.py:45-62`).

### 5.2 WhatsApp and voice

- GET webhook verification checks configured Meta credentials and verification mode/token.
- POST webhook processing verifies `X-Hub-Signature-256` HMAC-SHA256 over the raw body (`whatsapp.py:548-578`).
- Delivery-status callbacks are ignored; message events are processed.
- Audio is downloaded, converted to 16 kHz mono WAV, duration-checked, transcribed, and removed from temporary storage.
- Text replies continue if TTS fails.
- Outgoing replies remain disabled unless `WA_REPLY=1`.
- Meta and Sarvam are covered by mocks/fakes, not live end-to-end tests.

### 5.3 Worker binding and isolation in the configured path

- Registry CSV format is exactly `asha_id,phone_number`.
- Phone numbers are stored as salted SHA-256 hashes in `asha_registry`.
- An unbound WhatsApp sender must provide an ASHA ID and match its uploaded expected phone hash.
- Once bound, status lookup is constrained to that ASHA.
- An officer can reset a binding after a phone change.

This isolation works only when both a registry and session salt exist. The unconfigured path fails open; see finding `C-02`.

### 5.4 Rule engine and evidence validation

- Deterministic extraction supports vaccination, home visit, and antenatal visit aliases.
- It supports English/Hindi months, Devanagari digits, selected Hindi/Awadhi number words, relative dates, and weekday ambiguity.
- Rate selection chooses the latest effective row on or before the inferred month.
- Evidence states are `VERIFIED`, `SMS`, `DERIVED`, `REPORTED`, `UNKNOWN`, and `CONFLICTING` (`factset.py:8-14`).
- The primary WhatsApp flow validates rupee amounts, selected date formats, status words, and named stages before sending.
- Unsupported output falls back to a safe receipt-bearing message.
- No LLM decides amounts, dates, payment status, approvals, or complaint outcomes.

### 5.5 Officer records and dashboard

Current status CSV format:

```csv
asha_id,month,head,claimed_amount,approved_amount,stage,stage_date
```

Allowed stages:

- `anm_pending`
- `moic_pending`
- `bam_pending`
- `paid`

The code also retains a legacy exact four-column status format:

```csv
activity,month,status,amount
```

The dashboard supports:

- Filed complaint display.
- Ledger and gap-trace display.
- Registry-only upload/upsert.
- Status-only upload/append.
- Combined registry/status validation and replacement.
- Complaint reason assignment from five fixed reason codes.
- Worker binding reset.

### 5.6 Complaints and receipts

- Underpayment, missing reported amount, or missing block row can create a complaint draft.
- WhatsApp asks for strict yes/no confirmation.
- Confirmation is sender-bound and considered active for 24 hours.
- Three unclear replies reset the interaction.
- The first decision is immutable.
- Intake, ledger, complaint, and ASHA-facing response share one receipt ID.
- Locally filed complaints are not represented as submitted to a government grievance system.

## 6. Current API Surface

### 6.1 Machine APIs

| Method and route | Auth | Behavior |
|---|---|---|
| `POST /v1/intake` | Global `x-api-key` | Store/deduplicate raw intake; returns 202 |
| `POST /v1/reconcile` | Global `x-api-key` | Synchronous sample-rate reconciliation; returns 202 |
| `POST /v1/complaints/{id}/decision` | Global `x-api-key` | Confirm or reject a local complaint draft |

### 6.2 Officer routes

| Method and route | Auth | Behavior |
|---|---|---|
| `GET /dashboard` | Officer token header or query parameter | Global officer page |
| `POST /dashboard/complaints/{id}/reason` | Officer token | Set one fixed reason on a filed complaint |
| `POST /dashboard/status` | Officer token | Append status CSV rows |
| `POST /dashboard/registry` | Officer token | Upsert registry rows |
| `POST /dashboard/data` | Officer token | Validate and then replace registry/status datasets |
| `POST /dashboard/registry/reset` | Officer token | Clear one sender binding |

### 6.3 WhatsApp routes

| Method and route | Auth | Behavior |
|---|---|---|
| `GET /webhooks/whatsapp` | Meta verification token | Subscription challenge |
| `POST /webhooks/whatsapp` | HMAC signature | Schedule in-process processing and acknowledge |

### 6.4 Public demo routes mounted on the main app

| Method and route | Auth | Behavior |
|---|---|---|
| `GET /chat` | None | Browser chat UI |
| `GET /api/health` | None | Voice/config/database operational details |
| `POST /api/text` | None | Text interaction and optional paid TTS |
| `POST /api/voice` | None | Raw audio interaction and optional STT/TTS |

The standalone demo additionally serves its UI at `GET /`.

FastAPI also exposes default `/docs`, `/redoc`, and `/openapi.json`.

### 6.5 V2 API gap

The requested `/api/v1/...` worker, activity, claim, approval, payment, grievance, integration, analytics, and administration resources do not exist. Existing `/v1` routes must remain as compatibility endpoints while a consistent V2 API is introduced.

## 7. Persistence and Data Integrity

### 7.1 Engine and schema management

The only database is synchronous SQLite. Each store opens its own connections and manages DDL in its constructor. There is no central schema version, ordered migration history, migration lock, downgrade path, or deployment-time migration command.

SQLite configuration does not explicitly enable:

- Foreign-key enforcement.
- WAL mode.
- Busy timeouts.
- Retry-on-lock.
- A documented transaction isolation policy.

No explicit lookup indexes were found beyond implicit primary-key and unique indexes.

### 7.2 Current tables

| Table | Purpose and notable constraints |
|---|---|
| `intake_requests` | Receipt, source, globally unique external ID, timestamp, raw payload JSON, processing status |
| `ledger_entries` | Autoincrement sequence, unique receipt, payload, previous hash, entry hash |
| `gap_traces` | Receipt, stage, rupees, trace JSON; no FK/uniqueness |
| `complaints` | Complaint ID, receipt, draft, state, timestamps, optional reason/sender, retries |
| `asha_registry` | ASHA ID, expected phone hash, optional bound phone hash/time |
| `officer_status` | ASHA, month, head, amounts, stage, date; no business uniqueness/FK/checks |
| `head_aliases` | Spoken name to head mapping |
| `confirmed_queries` | One salted sender query-memory record with timestamp |

### 7.3 Existing ad hoc migrations

- `IntakeStore` adds a missing `status` column and marks legacy rows processed.
- `ComplaintStore` adds columns after checking `PRAGMA table_info`.
- `StatusStore` adds missing columns from a hard-coded map.

Fresh databases and migrated databases can have different nullability constraints. Constructor-driven DDL can also race across application workers.

### 7.4 Idempotency and concurrency

Positive behavior:

- External message IDs are unique.
- Processed duplicates do not repeat reconciliation.
- Failed receipts can be retried.
- Ledger append is idempotent by receipt under sequential execution.

Limitations:

- Intake performs `SELECT` then `INSERT` under an instance-local Python lock. Separate requests/processes do not share that lock, so concurrent duplicates can produce a unique-constraint error.
- Replays do not compare the original source or payload digest.
- Ledger tip read and append are vulnerable to concurrent forks/lock errors.
- Combined registry/status replacement uses two production transactions, so it is not atomic across both datasets.
- Status-only imports append duplicate business rows.
- No transaction spans intake, ledger, gap, complaint, and outbox work.

### 7.5 PostgreSQL readiness

There is no implemented PostgreSQL pilot or migration layer. The README treats PostgreSQL as future work, but the source uses:

- Direct `sqlite3` imports.
- `?` placeholders.
- `PRAGMA`.
- `AUTOINCREMENT`.
- `INSERT OR IGNORE` and `INSERT OR REPLACE`.
- Filesystem database paths.

The V2 requirement to preserve PostgreSQL preparation therefore means preserving any documentation/intent, not preserving existing PostgreSQL code. None exists at this commit.

## 8. External Integrations

### 8.1 Implemented adapters

- Meta WhatsApp Graph API.
- Sarvam Saaras ASR.
- Sarvam Bulbul TTS.
- Local ffmpeg/ffprobe audio processing.

### 8.2 Not implemented

No source code, official endpoint, credentials, or adapter exists for:

- eKavach.
- BCPM MIS.
- FAMS.
- PFMS.
- Bank payment responses.
- Rajasthan ASHA Soft or any other state payment system.

The current officer-status CSV is a manual snapshot input, not an official government connector. No current `paid` row proves that the application received an authoritative bank response; it only proves that an authorized officer uploaded a row labelled `paid`.

V2 must retain this distinction and label mock/file/live modes explicitly.

## 9. Security, Privacy, and Reliability Findings

Severity reflects production use with real worker data. The bundled repository data is documented as synthetic.

### Critical / production-blocking

#### C-01 — Unauthenticated worker-payment disclosure through the mounted demo

**Confirmed.** `asha_shahayak/api.py:163-175` mounts unauthenticated demo handlers. A caller can choose a known/predictable ASHA ID and retrieve all of that worker's uploaded payment rows through `demo_test_bot/main.py:202-247,288-338`. `x-session-id` separates browser state; it does not authenticate the worker.

The same public routes can invoke paid STT/TTS services.

**Required control:** Separate or disable demo routes in production, then introduce authenticated worker ownership checks. Do not rely on CORS or a caller-provided session ID.

#### C-02 — WhatsApp worker isolation fails open without registry configuration

**Confirmed.** `session_salt` defaults to empty. Registration activates only when both salt and registry rows exist. Otherwise reconciliation continues with `asha_id=None`, and `StatusStore.find` can return the newest matching row across all workers (`whatsapp.py:353-425`; `status.py:190-207`).

**Required control:** Payment lookup must fail closed whenever worker identity cannot be resolved.

### High

#### H-01 — Raw sender PII and messages are retained indefinitely

The complete WhatsApp webhook payload is stored in `intake_requests.payload_json` (`whatsapp.py:510-525`). It normally contains sender phone numbers and message text. The browser demo also persists submitted text. There is no retention job or deletion workflow for intake, ledger, gaps, complaints, registry, or statuses.

This conflicts with broad privacy-page statements about minimization and deletion. Registry hashing does not remove plaintext PII from raw intake payloads.

#### H-02 — Webhook processing and outbound delivery are not durable

The signed webhook returns success after scheduling a FastAPI in-process background task. A restart can lose acknowledged work. Outbound Meta failures are caught, but the intake can still be marked processed. The inverse crash window can send a reply and then leave the receipt retryable, causing duplicate delivery.

There is no durable inbox/outbox, lease, delivery-attempt table, provider message ID, retry policy, or dead-letter queue.

#### H-03 — Sample-only rates drive financial gaps and complaint drafts

`reconcile_saved_text` hard-codes `data/sample_rate_cards.csv` (`reconciliation.py:33-54`). The file is labelled `SAMPLE_ONLY`, but its amounts still drive expected values, ledger evidence, gaps, and complaint drafts.

The user-facing warning is valuable and must remain, but a production mode must refuse entitlement calculation until a verified, versioned rate source is active.

#### H-04 — Officer token is exposed in URLs and browser content

The global officer bearer token is accepted via `?token=`, placed into redirects and form actions, and available to page JavaScript (`dashboard.py:22-30`; `templates/dashboard.html`). URLs can leak through browser history, access logs, screenshots, referrers, and support tooling.

There is no expiry, rotation metadata, individual officer identity, role scope, or administrative audit trail.

#### H-05 — Hash chaining is not an immutable government audit trail

The ledger uses unkeyed SHA-256 over the previous hash and local payload. There is no verifier, signature/HMAC, key version, external anchor, immutable storage, or scheduled integrity check. Anyone able to rewrite the database can recompute the chain. Gap traces are outside the chain.

It is accurate to call this a hash-linked local ledger, but not an independently tamper-proof audit record.

#### H-06 — Shared secrets cannot enforce the required approval responsibilities

One API key and one officer token provide global access. There are no users, roles, jurisdictions, facility assignments, approval permissions, delegation, or separation of duties. V2 approval actions cannot be safely added before identity and authorization are implemented.

### Medium

#### M-01 — CSV uploads are unbounded and incompletely validated

Uploads are read fully into memory with no byte/row limit. The backend does not validate:

- `stage_date` format.
- Blank or malformed heads.
- Blank/normalized ASHA IDs.
- Phone format.
- Duplicate status business keys.
- Duplicate phone ownership.
- Upper amount bounds.
- Whether every status ASHA exists in the registry.

The combined production replacement is not one transaction.

#### M-02 — SQLite concurrency controls are insufficient

Per-instance locks do not coordinate requests, processes, or replicas. The code has no WAL, busy timeout, lock retry, or atomic `ON CONFLICT` result path. Synchronous database and some audio work also run inside async request/background flows.

#### M-03 — No tenant/state/block boundary exists in storage

Tables contain no state, scheme, tenant, district, block, or facility ownership key. A shared database is therefore global by construction.

#### M-04 — Deterministic phone hashing has no key-rotation path

Phone hashes use a global salt. Phone numbers have low entropy, and rotating the salt invalidates registry expectations, bindings, complaint ownership, and query memory. There is no salt/key version.

#### M-05 — Operational details leak through public health and provider logs

`/api/health` reveals the database path and configuration/count information. Some provider error logs include response-body snippets that may contain account or message details.

#### M-06 — No provider retry/backoff or integration health model

Meta, Sarvam, and media calls have partial timeouts but no general exponential backoff, jitter, circuit breaker, concurrency cap, durable retry, or connector health history. Sarvam SDK ASR does not configure timeout/retry behavior in application code.

#### M-07 — Media URL trust is provider-dependent

The application forwards the Meta bearer token to a media URL returned by Graph API without a host/scheme allowlist (`meta.py:31-40`; duplicate logic in `whatsapp.py:44-58`). Exploitation depends on a malicious/compromised provider response, but the trust boundary should still be explicit.

#### M-08 — No data-deletion implementation

The repository contains a public deletion page, but no authenticated deletion request, workflow, audit record, retention policy, purge job, legal hold, or backup-deletion procedure exists in the backend.

### Low

- No explicit CSP, HSTS, `X-Content-Type-Options`, frame policy, or referrer policy.
- No dependency lock or reproducible environment.
- Startup can load plaintext registry phones into an unused pandas object.
- No CI/deployment manifest is present.

### Positive security controls to preserve

- Constant-time comparisons for API, dashboard, and registry checks.
- Empty API/dashboard secrets fail closed.
- Exact raw-body HMAC verification for Meta webhooks.
- Jinja autoescaping and safe browser `textContent` use.
- Parameterized runtime SQL.
- Temporary WhatsApp audio-file cleanup.
- `Cache-Control: no-store` on dashboard responses.
- Explicit sample-rate warnings.
- Output validation before the primary WhatsApp reply.

## 10. Confirmed Correctness Bugs and Architectural Debt

### 10.1 Financial/rules defects

1. `rules.calculate_amount()` supports `flat_monthly`, but production reconciliation directly calculates `card.rate * count` (`rules.py:62-66`; `reconciliation.py:35-37`). A flat-monthly rate is multiplied incorrectly in production.
2. Equal expected and reported amounts produce `found=False`; one response path can say the difference could not be determined instead of saying the amounts match.
3. Missing month is silently replaced by the current month. The trace records this, but the behavior is risky for a financial claim and should require confirmation in V2.
4. The sample rate card starts in 2026 and production logic depends on the current clock, making older dates and tests sensitive to execution date.

### 10.2 Evidence/response defects

1. Validator amount matching mainly recognizes `₹`; plain forms such as `300 रुपये` are not equivalently checked.
2. Validator dates recognize `DD-MM-YYYY`/`DD/MM/YYYY`, while imported dates are commonly ISO `YYYY-MM-DD`.
3. `stage_date` facts are not included in the validator's normal date allow-list.
4. `FactSet.get()` returns the first matching fact, even when later facts refine the same name.
5. The browser's direct payment summary bypasses the FactSet and response validator.

### 10.3 Dashboard/data defects

1. Dashboard merged data uses one dictionary value per ASHA, hiding all but one payment row even though the chatbot can see all rows (`dashboard.py:48-78`).
2. Status uploads have no uniqueness key, so re-imports can duplicate rows.
3. Single-file registry updates do not clear a previous phone binding; a separate reset is required.
4. Combined uploads validate in temporary SQLite but replace the two live datasets separately.
5. Invalid upload content is shown in an HTTP 200 page rather than a clear 4xx status.

### 10.4 Conversation defects

1. The assistant can present numbered head choices, but no conversation state consumes a numeric selection.
2. `AsrStub` raises `NotImplementedError`; a documented human-callback fallback is not implemented.
3. Complaint drafts expire for interaction after 24 hours but remain stored indefinitely.
4. Production and demo use separate ASR implementations, error mappings, audio preparation, and payment-reply logic.

### 10.5 Dead or duplicate paths

- `confidence.py` is test-covered but not wired into API, WhatsApp, or demo processing.
- `data_handler.py` loads startup CSV data into `app.state.csv_data`, but runtime dashboard/chatbot paths use SQLite instead.
- `rules.calculate_amount()` is test-covered but bypassed by production reconciliation.
- Meta media download logic exists in both `meta.py` and `whatsapp.py`.
- `SarvamAsr` accepts a URL argument but ignores it; the demo separately honors the configured HTTP URL.
- `CsvDataHandler` treats only ANM/MOIC as pending and omits BAM, although that path is currently unused.

No production `TODO`, `FIXME`, or empty `pass` implementation was found. The only explicit placeholder behavior is the unconfigured ASR stub.

## 11. Documentation and Configuration Drift

1. `README.md` instructs users to upload `data/sample_upload/registry.csv` and `status.csv`, but that directory does not exist. Actual files are `data/Registry · CSV` and `data/Status · CSV`.
2. The dashboard mentions heads such as institutional delivery and family planning, while structured extraction supports only vaccination, home visit, and antenatal visit.
3. The privacy statement that phone numbers are not stored in plaintext is true for `asha_registry`, but not for complete raw WhatsApp webhook payloads.
4. `.env.example` omits Meta settings, `WA_REPLY`, database path, Graph version, receipt prefix, and TTS model/speaker controls.
5. The README configuration table omits at least the API key and database path.
6. `docs/project/PROJECT_REPORT.md` contains useful findings but stale descriptions of demo session handling, browser audio storage, and Sarvam model selection.
7. There is no dependency lock, Dockerfile, Procfile, Render manifest, CI workflow, or versioned deployment configuration.

## 12. Test Inventory and Coverage

The suite contains 24 files and 152 collected cases under the compatible baseline.

| Test file | Cases | Main verified behavior |
|---|---:|---|
| `test_api.py` | 7 | API-key enforcement, intake dedupe, failed reconciliation retry |
| `test_audio.py` | 3 | ffmpeg fallback/conversion; two environment-dependent skips |
| `test_block_payment_records.py` | 8 | Four status labels, aliases, unknown stages, amount helper |
| `test_complaints_api.py` | 1 | First complaint decision is final |
| `test_confidence.py` | 5 | Confidence helper only |
| `test_dashboard.py` | 12 | Token, rendering, CSV validation/replacement, demo status use |
| `test_date_confirmation.py` | 3 | Ambiguous/clear/no-date prompts |
| `test_dates.py` | 5 | Weekday and relative-day resolution |
| `test_demo_extraction.py` | 5 | Extraction and emergency behavior |
| `test_demo_pipeline.py` | 3 | Confidence/validator components in isolation |
| `test_demo_scenarios.py` | 6 | Date and amount-validation scenarios |
| `test_extraction.py` | 15 | Number, alias, month, amount, emergency extraction |
| `test_extraction_dates.py` | 2 | Date-derived claim data |
| `test_factset.py` | 4 | Evidence states and source attribution |
| `test_intent.py` | 14 | Greeting/follow-up/payment/grievance intents |
| `test_ledger.py` | 1 | Sequential hash linkage only |
| `test_meta.py` | 1 | Meta text-send authorization header |
| `test_reconciliation.py` | 10 | Rates/gaps/traces/complaint behavior |
| `test_registry.py` | 6 | Binding, isolation in configured mode, reset |
| `test_session.py` | 5 | Query-memory TTL, hashing, isolation |
| `test_storage.py` | 1 | Ad hoc intake migration |
| `test_tts.py` | 2 | Mocked TTS request and failure fallback |
| `test_validator.py` | 4 | Unsupported amount/status blocking |
| `test_whatsapp.py` | 29 | Signature, webhooks, audio/text, dedupe, confirmation, receipts |

Important untested areas:

- Concurrent duplicate intake and multi-process SQLite locking.
- Unauthenticated demo authorization.
- Default no-salt/no-registry worker isolation.
- Ledger tampering, payload mismatch, and concurrent forks.
- Atomic rollback of live two-file replacement.
- Upload/body size exhaustion.
- Data retention and deletion.
- CSRF/token leakage and browser security headers.
- PostgreSQL migration and rollback.
- RBAC, tenant/state/scheme isolation.
- Durable retries, outbox, dead-letter processing.
- Live Meta, Sarvam, PFMS, FAMS, BCPM, eKavach, or bank integration.
- Load, accessibility, backup/restore, and disaster recovery.

## 13. V2 Requirement Coverage Matrix

| V2 area | Status | Current evidence and principal gap |
|---|---|---|
| Secure worker registry | **Partial** | ASHA ID/phone-hash binding exists; profile, geography, assignments, bank verification, lifecycle, CRUD, and scoped access are absent |
| Activity registry | **Partial** | Three hard-coded extracted activities; no normalized registry, sources, evidence, dedupe, or CRUD/import API |
| Configurable incentive engine | **Partial** | Effective-dated sample CSV helper; no state/scheme/head/rule versions, publication workflow, immutable calculation explanation, or official rates |
| Monthly claims and items | **Missing** | Extracted values live inside ledger JSON; no claim/item tables, IDs, statuses, constraints, or submission APIs |
| Multi-level approvals | **Missing** | Four imported labels only; no actors, decisions, transitions, queues, reasons, permissions, or audit events |
| Government connectors | **Missing** | No eKavach/BCPM/FAMS/PFMS/bank adapter, mode model, fixtures, health logs, or sync history |
| Payment ledger/reconciliation | **Partial** | Local claim-gap ledger and uploaded status snapshot; no batches, transactions, references, partials, reversals, authoritative bank response, or reconciliation entity |
| Claim timeline/escalation | **Missing** | No normalized events, responsible role, stage duration, expected action, SLA, or escalation engine |
| ASHA dashboard | **Partial** | Public demo can summarize uploaded rows but has no authentication, profile, claims, timeline, statement, or secure ownership |
| ANM dashboard | **Missing** | No ANM identity, assignment, queue, evidence review, or actions |
| BCPM/BPM dashboard | **Partial** | One global officer upload/dashboard; no block scope, processing queue, duplicate report, or role identity |
| MOIC dashboard | **Missing** | Imported stage label only |
| BAM/finance dashboard | **Missing** | Imported stage label only |
| District/state dashboard | **Missing** | No geography hierarchy, aggregation policy, or drill-down |
| Multi-state/scheme architecture | **Missing** | No state, district, block, facility, scheme, workflow, language, or mapping registries |
| Dynamic scheme/head builder | **Missing** | No admin configuration entities, effective-dated publishing, or config audit trail |
| Full grievance lifecycle | **Partial** | Local draft/file/reject/reason path; no assignment, comments, evidence, SLA, escalation, resolution, feedback, closure, or reopen |
| Voice-first assistant | **Partial/working prototype** | Core WhatsApp/Sarvam/ffmpeg flow exists; identity fail-open, limited intents/languages, no live E2E, no sensitive-action voice confirmation |
| Authentication/RBAC | **Missing for V2** | Global API/officer secrets only; no login, refresh, logout, users, roles, permissions, jurisdiction, or audit identity |
| PostgreSQL/Alembic | **Missing** | SQLite-specific direct SQL and constructor DDL only |
| Modular service/repository layers | **Partial** | Modules exist, but routes orchestrate concrete stores and duplicate demo/production logic |
| Structured logs/request IDs | **Missing** | Sparse conventional logs; no correlation ID or actor/resource audit context |
| Pagination/filtering/sorting | **Missing** | No list-resource API surface |
| Durable jobs/outbox/DLQ | **Missing** | FastAPI in-process background tasks only |
| Integration health | **Missing** | Public config/count health is not a connector health system |
| Required `/api/v1` endpoints | **Missing except legacy analogues** | Only three `/v1` machine routes exist |

## 14. Contracts That Must Be Preserved

Before refactoring or migration, add contract tests around these existing behaviors:

1. Existing `/v1` paths, methods, 202 statuses, and JSON fields.
2. Non-empty `x-api-key` fail-closed behavior.
3. One external message ID maps to one intake receipt.
4. A failed receipt remains retryable; a processed duplicate does not rerun reconciliation.
5. One receipt ID flows through intake, ledger, complaint, and reply.
6. The first complaint decision remains final and later decisions report `already_recorded`.
7. Existing current and legacy CSV contracts unless explicitly deprecated with a migration window.
8. Existing SQLite data and ad hoc historical columns.
9. Current stage codes and tested Hindi/English replies.
10. `ASHA_META_*` and legacy `WHATSAPP_*` environment aliases.
11. `ASHA_SESSION_SALT` and legacy `SESSION_SALT` alias.
12. Salted phone/session storage and configured sender-to-ASHA isolation.
13. Thirty-minute query memory and 24-hour complaint-confirmation semantics.
14. Strict yes/no confirmation, three-retry reset, and escape commands.
15. Emergency messages never becoming payment claims.
16. Ambiguous dates requiring confirmation.
17. Safe fallback when an outgoing claim lacks evidence.
18. Text replies remaining available when ASR/TTS is absent or fails.
19. Temporary raw voice files being deleted after transcription.
20. Sample-only labels and warnings until an approved rate is configured.
21. No representation that a locally filed complaint reached a government system.
22. No representation that approval equals bank payment.
23. Outbound WhatsApp remaining disabled unless explicitly enabled.

Compatibility does not require preserving unsafe public access or fail-open identity behavior. Those are defects to close with explicit migration and release notes.

## 15. Backward-Compatible Migration Constraints

1. **Inventory and backup first.** Before schema changes, determine whether any deployed SQLite file contains real users. Take and verify a backup.
2. **Introduce versioned migrations before new entities.** Move constructor DDL into ordered, restartable migrations with a schema-version table.
3. **Do not mutate historical financial evidence.** New rate versions must affect only new/recalculated versions, never silently rewrite old claims.
4. **Preserve identifiers.** Existing receipts, complaints, timestamps, and external IDs must survive migration.
5. **Backfill an explicit legacy scope.** Add tenant/state/block ownership to old rows using a documented legacy tenant rather than null/global ownership.
6. **Clean before constraining.** Audit duplicates, nulls, orphan gaps/complaints, invalid dates, and unknown stages before adding keys/checks.
7. **Dual-database pilot.** Keep SQLite supported during migration; validate PostgreSQL parity using repeatable export/import and reconciliation checks.
8. **Additive API evolution.** Keep current `/v1` compatibility handlers while new `/api/v1` resources call shared application services.
9. **Identity before approvals.** Do not expose approve/reject/payment-import actions until user identity, role, scope, and action audit are enforced.
10. **Explicit connector modes.** Mock and file-import data must be visibly labelled and structurally unable to masquerade as authoritative live responses.
11. **Separate status semantics.** Approval, batch creation, FAMS/PFMS acceptance, bank success, and reconciliation must be independent immutable events.
12. **Minimize retained payloads.** Migrate raw webhook payloads to purpose-specific fields and a documented retention/deletion policy.

## 16. Recommended Delivery Sequence

This sequence avoids a rewrite and keeps the current prototype usable.

### Phase 0 — Reproducible baseline and production safety

- Add dependency locking and CI.
- Make tests independent of ambient environment variables and wall-clock assumptions.
- Add regression tests for public demo disclosure and no-registry WhatsApp disclosure.
- Fail closed for unresolved worker identity.
- Gate or separate demo routes in production.
- Remove sensitive health output and query-string officer credentials.
- Add upload/body limits and high-value field validation.
- Correct flat-monthly calculation and equal-amount wording.

**Exit gate:** Existing contracts pass, disclosures are closed, and no sample rate can be mistaken for official entitlement.

### Phase 1 — Internal modular boundaries and migrations

- Introduce application services and repository interfaces behind current routes.
- Add versioned SQLite migrations and schema-version tracking.
- Add request IDs, structured logs, and security headers.
- Create a durable inbox/outbox/job model with retries and dead-letter state.
- Define retention and deletion workflows.

**Exit gate:** Current WhatsApp/dashboard behavior runs through service boundaries and durable processing without data loss.

### Phase 2 — V2 core domain and authorization

- Add state, geography, facility, scheme, worker, role, and assignment entities.
- Add activity/evidence/source/deduplication entities.
- Add versioned incentive heads, mappings, eligibility rules, and rate cards.
- Add claim, claim item, calculation version, and idempotent submission entities.
- Add login/token lifecycle and scoped RBAC.

**Exit gate:** A worker can create a non-payable draft claim from verified data, and every read/write is jurisdiction-scoped.

### Phase 3 — Approval workflow and payment ledger

- Add configurable state/scheme workflows.
- Implement immutable approval events and authorized transitions.
- Add payment batches, transactions, partial payments, failures, returns, reversals, and reconciliation.
- Add a claim timeline and configurable escalation rules.

**Exit gate:** Approval and confirmed payment are technically impossible to conflate.

### Phase 4 — Government connector framework

- Implement the generic connector interface and explicit MOCK/FILE/LIVE modes.
- Deliver a UP mock/file connector first.
- Add schemas, fixtures, retry/idempotency, sync logs, health checks, and last-sync timestamps.
- Keep LIVE mode disabled until NHM-UP supplies official specifications and credentials.

**Exit gate:** Synthetic and file-import flows are testable end to end and visibly non-authoritative where appropriate.

### Phase 5 — Role dashboards, grievances, and operations

- Build ASHA, ANM, BCPM/BPM, MOIC, BAM, district, state, and administrator views on the same scoped services.
- Expand grievance assignment, comments, evidence, SLA, escalation, resolution, feedback, closure, and reopen.
- Add statement exports, analytics, accessibility, localization, load tests, backup/restore drills, and integration monitoring.

**Exit gate:** Production readiness is supported by security, privacy, performance, accessibility, disaster-recovery, and authorized integration evidence.

## 17. Inputs Required Before Government Integration

The repository cannot establish these facts. They require authorized documentation or system-owner decisions:

- Official UP incentive-head and rate-card versions with effective dates.
- BCPM MIS technical architecture and import/export contracts.
- FAMS/PFMS integration specification, status taxonomy, and reconciliation rules.
- Bank response/failure code catalogue and authoritative source hierarchy.
- eKavach activity identifiers and approved activity-to-incentive mappings.
- Official role/jurisdiction definitions and delegation rules.
- Data retention, consent, grievance SLA, audit, and localization policies.
- API credentials, network allowlisting, certificates, and sandbox environments.
- Current workflows for Rajasthan, Odisha, Haryana, Uttarakhand, and other target states.

Until these are supplied, adapters must remain mock/file-only and rates must remain visibly sample or administrator-provided non-official configurations.

## 18. Audit Conclusion

The current system should be evolved, not replaced. Its deterministic evidence discipline, receipt propagation, signed WhatsApp intake, sender binding, voice integrations, CSV compatibility, SQLite data, and tests are useful foundations.

The first implementation milestone should not be the full payment workflow. It should establish a reproducible build and close the current identity/privacy risks while preserving behavior. The second milestone should create versioned migrations, durable processing, service/repository boundaries, and scoped identity. Claims, approvals, payments, connectors, and role dashboards can then be added as new modules without pretending that undocumented government APIs or payment facts are available.
