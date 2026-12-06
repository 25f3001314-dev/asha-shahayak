# ASHA Sahayak

**Voice-first incentive transparency and grievance support for ASHA workers.**

ASHA workers are paid per activity, and the payment record sits with the block office. An ASHA who wants to know "has my incentive been paid, and if not, why?" often has to travel to ask. ASHA Sahayak lets her ask in Hindi, by voice or text, and answers from the same record the MOIC or BCPM uploaded to the MOIC Portal.

> **No evidence, no claim.** The assistant never states an amount, date or payment status that the record does not support. An LLM is never allowed to decide money, dates or status.

Built for the Hack for Social Cause hackathon (Healthcare & Wellbeing). Team Aryavart.

## Important: what is real and what is a sample

- All data in this repository is **synthetic**. Phone numbers are dummy numbers.
- `data/sample_rate_cards.csv` is **sample only** and is **not** the official Uttar Pradesh rate card.
- The Sarvam (speech) and Meta (WhatsApp) integrations are covered by mock-based tests. A live end-to-end test with a verified WhatsApp Business number is still pending.
- Hindi/Awadhi speech accuracy has not been tested with real ASHA workers yet.
- Much of the code was written with AI coding assistants and then reviewed and tested by the team.

## Try it in 2 minutes

**Fastest: one command.**

```bash
bash scripts/run_demo.sh
```

It creates `demo_run/`, generates random demo secrets once (kept in `demo_run/.env.demo`, git-ignored, reused on every restart, so a new terminal never loses them), migrates, loads the demo story (state `ZZ`), creates `demo-moic`, `demo-bcpm`, `demo-bam` (payment officer) and `demo-asha1`, and starts the server on `0.0.0.0:8000` (Codespaces port forwarding works). It prints the login address, username and password; the sign-in form is pre-filled, so you only press **Sign in**. Run it again any time: it is idempotent. It uses `demo_run/app.sqlite3` and ignores `ASHA_DATABASE_URL`; only an explicit `ASHA_DATABASE_PATH` points it elsewhere. After pulling new code, stop the server (Ctrl+C) and run it again, or the old page stays.

The manual route (your own accounts):

Sign-in is required: the dashboard and the chat both show real payment records, so neither is open to anonymous visitors. The chat is also **off unless `ASHA_DEMO_ENABLED=true`**.

1. Start the server with the settings in [Run locally](#run-locally) and create a MOIC Portal account (`python -m asha_shahayak.cli create-user --username officer --role moic`; `--role bcpm` also works).
2. Open `/dashboard`, sign in, and upload a registry CSV and a status CSV (the sample files are in [`data/`](data)).
3. Create an ASHA account linked to one of the uploaded IDs, open `/chat` and sign in as her.
4. Ask a question, for example `vaccination january count 3 amount 300`. She can only ever see her own record.
5. The reply comes only from the uploaded record. If there is no evidence, the assistant says so.

The API documentation is at `/docs`.

See the [architecture diagram](docs/ARCHITECTURE.md) for the application components,
storage boundaries, and external integrations.

## How it works

```
Hindi voice note or text
  -> ffmpeg (16 kHz mono WAV)
  -> Sarvam Saaras speech-to-text (voice only)
  -> rules-based extraction: activity, month, count, amount
  -> reconciliation against the rate card and the uploaded status record
  -> FactSet with evidence states
  -> template reply + output validator
  -> Sarvam Bulbul text-to-speech voice reply (optional)
```

- **Evidence states:** VERIFIED, SMS, DERIVED, REPORTED, UNKNOWN, CONFLICTING.
- **Output validator:** blocks any rupee amount, date or status in a reply that the evidence does not support. Blocked replies fall back to a safe text.
- **Grievances:** a gap between expected and reported amounts creates a complaint draft. It is filed only after the ASHA confirms, and she receives a receipt ID. Receipts are recorded in a hash-chained ledger.
- **Idempotency:** the external WhatsApp message ID is a unique key, so a replayed webhook never creates a second record.
- **Privacy:** phone numbers are hashed with a salt. The WhatsApp webhook's sender number and profile name are not stored; message content older than `ASHA_INTAKE_PAYLOAD_RETENTION_DAYS` (30) is removed, as are unconfirmed complaint drafts and expired conversation memory. Raw voice bytes are deleted after transcription.
- **Worker isolation:** a payment record is only shown to the worker it belongs to. A sender who is not a verified, registered ASHA is told her identity is not verified and sees no block record.

## MOIC approvals and payment officer funding

Same sign-in (`/dashboard/login`), two roles, one shared record that the WhatsApp bot reads.

- **MOIC** lands on `/dashboard` and opens `/dashboard/approvals`: approve (amount can only go down) or reject (a reason is required and the ASHA is told it).
- **Payment officer (BAM, user `demo-bam` in the demo)** lands on `/dashboard/funding`: records the bank reference of funding that was sent. The row becomes `paid`, and the ASHA sees it in WhatsApp. This app does not move money; this step is the officer's record of a payment made elsewhere.
- Both pages show the same activity log (who, what, when) and a separate record for each ASHA. Each action is also written to the platform audit log.
- The MOIC approvals page has a "Register an ASHA" form (ID, name, WhatsApp number). She then sends her ASHA ID once on WhatsApp from that number. No sample ASHAs ship with the app.
- The sign-in page has "Login as MOIC" and "Login as Payment officer"; both pages are headed CHC Ramnagar.
- A photo form the ASHA confirms on WhatsApp appears on the approvals page (with a link to the photo), then goes to the payment officer after the MOIC accepts it.

> **The old `/dashboard` page was removed.** `/dashboard` now sends a signed-in MOIC to `/dashboard/approvals` (BAM lands on `/dashboard/funding`). The CSV upload, registry-reset and complaint-reason routes still exist as form endpoints, but no page links to them, so the sections below describe them for API use only.

## MOIC Portal (officer dashboard)

The MOIC Portal (Medical Officer In-Charge, चिकित्सा अधिकारी प्रभारी; served at `/dashboard`) shows ASHA-confirmed complaints, ledger entries and gap traces. The MOIC or BCPM uploads two CSV files, and the chatbot reads exactly this data.

In the real UP ASHA Incentive Application (per the IHAT description), claim data entry is done by the BCPM/BPM and the MOIC approves. This app lets either role (`moic` or `bcpm`) use the portal, and the claim workflow still keeps entry and approval by different people: one person cannot decide two stages of a claim or approve a claim they recorded or built.

Registry CSV (`asha_id,phone_number`):

```csv
asha_id,phone_number
ASHA-101,9876501001
```

Working status CSV, with this exact header (the page also shows it under **CSV format**):

```csv
asha_id,month,head,claimed_amount,approved_amount,stage,stage_date
ASHA-101,january,vaccination,300,300,paid,2026-01-28
```

- `month` is an English month name; amounts are whole numbers; `stage_date` is `YYYY-MM-DD` and may be empty.
- `stage` is one of `anm_pending`, `moic_pending`, `bam_pending`, `paid` (ANM voucher pending, MOIC approval pending, BAM payment pending, payment complete).
- A third accepted format follows the paper voucher: see [Voucher CSV](#voucher-csv).
- The two files are validated together. A successful upload replaces the previous data. An invalid file leaves the existing data unchanged.
- Sign in at `/dashboard/login` with your own account. The session is an HttpOnly, SameSite=Strict cookie and every change needs a CSRF token that the page supplies; no secret appears in a URL or in the page.
- The shared `ASHA_OFFICER_TOKEN` still works for scripts, but **only as an `x-officer-token` header** (a `?token=` in the URL is refused). It identifies no person, so prefer user accounts and set `ASHA_LEGACY_OFFICER_TOKEN_ENABLED=false` once you have them.
- Every upload, reset and complaint-reason change is written to an audit trail with who did it.

### Voucher CSV

The status file may instead use the voucher header (detected by its exact header; the two formats above are unchanged). One row is one printed voucher line of one ASHA for one month:

```csv
asha_id,month,voucher_line,activity,count,rate_rupees,amount_rupees,stage,stage_date
EXAMPLE-W1,march,1,EXAMPLE ONLY (fictional) home visit,4,11,44,anm_pending,2026-03-20
```

- `voucher_line` is the printed line number, `activity` the printed text (Hindi allowed), `count` how many times the work was done (whole number, at least 1), `rate_rupees` the per-unit rate **printed on that voucher line, typed by whoever fills the CSV** (whole rupees, at least 1).
- `amount_rupees` may be empty (it is computed as `count x rate_rupees`). If given it must equal that product, otherwise the whole file is rejected with the row number.
- `stage` is `anm_pending`, `moic_pending` or `bam_pending`. `paid` is **not** accepted: a voucher records a claim, not a payment. `stage_date` is `YYYY-MM-DD` or empty. The same `voucher_line` cannot repeat for one ASHA and month.
- **The amount is what the voucher claims.** It is not approved or paid. Replies, notices and statements say "वाउचर पर दावा ... मंज़ूर या भुगतान की गई नहीं, रेट वाउचर से लिया गया, प्लेटफ़ॉर्म ने जाँचा नहीं"; the portal shows "voucher claim, rate R x N, not verified" and no approved amount. This repository does not contain the official activity or rate schedule, and nothing here claims to be official.
- Storage: rows go into the same `officer_status` table (`head` = the printed activity, `claimed_amount` = count x rate). `approved_amount` is stored as 0, because the column is NOT NULL in existing databases, and is always read back as empty for voucher rows. Four nullable columns (`source`, `voucher_line`, `unit_count`, `rate_rupees`) are added by the store's own constructor when missing, the same way earlier columns were. There is no Alembic migration and no data is rewritten, so older rows and databases keep working. The platform tables, claim service and ledger are untouched, and nothing is marked paid.
- Samples (fictional lines and rates, labelled as such): [`docs/samples/voucher_example.csv`](docs/samples/voucher_example.csv) and the blank [`docs/samples/voucher_template.csv`](docs/samples/voucher_template.csv).

## Run locally

Requires Python 3.11+ and ffmpeg (with libopus) for voice conversion.

```bash
# Reproducible install: exact, hash-checked versions (requirements-dev.lock adds the test tools)
python -m pip install --require-hashes --no-deps -r requirements-dev.lock
python -m pip install --no-deps -e .

export ASHA_AUTH_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export ASHA_SESSION_SALT="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
export ASHA_COOKIE_SECURE=false          # plain http on localhost only; keep it true in production
export ASHA_DEMO_ENABLED=true            # the chat page; omit it to keep the chat off

python -m asha_shahayak.cli create-user --username officer --role bcpm   # prompts for a password
uvicorn asha_shahayak.api:app --reload
```

Open `http://127.0.0.1:8000/dashboard` (and `/chat` if the demo is enabled) and sign in. On a host with no shell (for example a free tier), set `ASHA_BOOTSTRAP_ADMIN_USERNAME` and `ASHA_BOOTSTRAP_ADMIN_PASSWORD` once: the first administrator is created when the server starts and no users exist yet. Remove them afterwards.

Run the tests (add `ASHA_TEST_DATABASE_URL=postgresql+psycopg://...` to also run them on PostgreSQL):

```bash
python -m pytest
```

Optional local demo data (every seeded row is labelled `DEMO`):

```bash
python seed_demo.py --database asha_shahayak.sqlite3
```

A standalone browser test bot is in [`demo_test_bot/`](demo_test_bot).

## V3: government payment transparency layer

Branch `feature/v3-government-integration-layer` adds a layer that **observes** how an ASHA incentive payment moves through government systems. It never approves or initiates a payment.

- **What it does:** an append-only payment event ledger, an eleven-stage payment timeline per claim, a reconciliation engine with a manual review queue, a worker payment dashboard and Hindi voice answer built only from recorded events, read-only officer views (ANM, BCPM, MOIC, BAM, district, state), claim-level grievances, and an administrator integration console. Each state is isolated.
- **What is real:** **no government system is connected.** No connector is `SANDBOX_CONNECTED` or `PRODUCTION_CONNECTED`. The PFMS, FAMS, eKavach, HFR and NPCI adapters are `DOCUMENTATION_PENDING` because no interface specification was available (some sources were unreachable, so those APIs are not verified). Results from the bundled mock government server are **synthetic**. Real data enters only as files in this platform's own CSV template, optionally attested by a named officer.
- **Approval is not payment.** A payment shows as confirmed only when a non-synthetic bank or payment response is verified. No event means "not available", never a guess.
- **Run the integration tests:** `.venv/bin/python -m pytest -q -m govint` (synthetic fixtures, never a real endpoint).
- **Read next:** [`docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md`](docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md), [`docs/integration/GOVERNMENT_CONNECTOR_ARCHITECTURE.md`](docs/integration/GOVERNMENT_CONNECTOR_ARCHITECTURE.md), [`docs/integration/UP_PAYMENT_INTEGRATION.md`](docs/integration/UP_PAYMENT_INTEGRATION.md), [`docs/integration/PFMS_INTEGRATION_SPEC.md`](docs/integration/PFMS_INTEGRATION_SPEC.md), [`docs/integration/FAMS_INTEGRATION_SPEC.md`](docs/integration/FAMS_INTEGRATION_SPEC.md), [`docs/integration/EKAVACH_INTEGRATION_SPEC.md`](docs/integration/EKAVACH_INTEGRATION_SPEC.md), [`docs/integration/PAYMENT_EVENT_MODEL.md`](docs/integration/PAYMENT_EVENT_MODEL.md), [`docs/integration/RECONCILIATION_ENGINE.md`](docs/integration/RECONCILIATION_ENGINE.md), [`docs/integration/INTEGRATION_SECURITY.md`](docs/integration/INTEGRATION_SECURITY.md), [`docs/integration/STATE_ONBOARDING_GUIDE.md`](docs/integration/STATE_ONBOARDING_GUIDE.md), [`docs/integration/CONNECTOR_DEVELOPER_GUIDE.md`](docs/integration/CONNECTOR_DEVELOPER_GUIDE.md), [`docs/integration/INTEGRATION_TEST_REPORT.md`](docs/integration/INTEGRATION_TEST_REPORT.md), [`docs/WEBHOOKS.md`](docs/WEBHOOKS.md), [`docs/LICENSE_ATTRIBUTION.md`](docs/LICENSE_ATTRIBUTION.md).
- **For partners:** OpenAPI in `docs/openapi.json`, JSON schemas in `docs/schemas/`, CSV templates in `docs/templates/`, an example connector in `asha_shahayak/government_integration/examples/`, and tools in `tools/` (`export_contracts.py`, `mutation_check.py`, `perf_ledger.py`).
- **Docker:** a `Dockerfile` and `docker-compose.yml` are provided but **were not built or run** (no Docker daemon was available where they were written). Review and build them before relying on them.

## V4: WhatsApp payment journey (prototype)

Branch `feature/v4-whatsapp-payment-journey` builds on V3 so an ASHA can ask on WhatsApp where her money is, and an officer can see where claims wait. **It never releases money, and no government system is connected.** Judges: start with [`docs/project/DEMO_WALKTHROUGH_HI.md`](docs/project/DEMO_WALKTHROUGH_HI.md) (Hindi, exact commands). Why payments are delayed: [`docs/project/DELAY_ANALYSIS.md`](docs/project/DELAY_ANALYSIS.md) (analysis from repository documents and public sources, not measured data).

### WhatsApp photo-to-claim intake

The separate photo-intake flow accepts WhatsApp JPEG/PNG images and PDF documents, replies that the photo was received, then downloads and reads it in background work. It checks the extracted form against the registered ASHA, configured activity mappings, and rates; gives Hindi correction guidance; and creates a claim only after an explicit `हाँ`. Claims then use the existing ANM → BCPM → MOIC workflow. The photo flow itself does not perform payment, gap analysis, complaint, or BAM processing.

- Set `ASHA_INTEGRATION_ENCRYPTION_KEYS` before enabling intake. The encrypted document and OCR payload are retained for `ASHA_PHOTO_INTAKE_RETENTION_DAYS` (30 days by default); run the existing retention worker/command to purge expired payloads.
- Configure `ASHA_SARVAM_API_KEY` and `ASHA_DOCUMENT_READER=sarvam` for document reading, plus the Meta webhook credentials and a sender-bound ASHA registry. A missing reader, key, mapping, or applicable approved rate fails closed; no claim is created.
- `ASHA_DEMO_MODE=1` enables only the clearly labelled fictional A5 = ₹100, A12 = ₹200, and A40 = ₹50 demo rates, plus (matched by the printed serial number, serials 1-9 only, at the amounts printed on the form) demo rates for the paper incentive form. `demo-up` turns it on. `python tools/make_demo_forms.py [ASHA-ID] [Name] [MM/YYYY]` writes five hand-filled test photos into `demo_forms/`. Keep it unset/`0` outside an isolated demo. Demo rates are not official entitlements.
- MOIC review is at `/dashboard/photo-claims`; it requires a signed-in, in-scope MOIC account. The photo/document route is separately authenticated and scoped. Status updates are queued in order and sent as Hindi text, with voice where configured, on the ASHA's next verified inbound message.
- The reader, Meta transport, and TTS integrations are **mock-tested/offline-tested only**; live provider behavior and OCR accuracy on real forms have not been verified. The sample form photos and the referenced updated `KIRO_PROMPT_HI.md` were unavailable, so exact photo-to-field matching remains pending.
- CSV v2 documentation and a sample are at [`docs/CSV_RULE_V2_HI.md`](docs/CSV_RULE_V2_HI.md) and [`docs/samples/status_v2_sample.csv`](docs/samples/status_v2_sample.csv). The referenced KIRO Section F was unavailable; the v2 CSV is documented separately and is not the photo-claim intake contract.

| Part | Status |
|---|---|
| Claim service: record work, build a claim, ANM, BCPM, MOIC, BAM in order, maker-checker (the person who recorded or built a claim cannot decide it either), amounts can only go down (`/api/v1/claims`) | Built. Never sets a paid status or writes `paid_amount_paise` |
| Source watchers (7, on demand): last seen, health, real and synthetic events counted apart | Built. None is connected to a government system |
| Demo story: five example ASHAs with full 11-stage timelines, badge "डेमो डेटा", never a confirmed payment (`cli demo-story`) | Built. Mock data only |
| Stuck-payment view: days at stage, who it waits on, cause only from stored records, otherwise UNKNOWN (`/dashboard/payments?view=stuck`) | Built |
| Hindi WhatsApp statement, one line per month, per-line validation, voice note path (`मेरा हिसाब`) | Built. Mock-tested; live Meta and Sarvam **not verified** |
| WhatsApp photo-to-claim intake: image/PDF, encrypted storage, ASHA confirmation, scoped MOIC review, ordered notices | Built. Mock-tested/offline-tested; live Meta/Sarvam and real-form OCR **not verified** |
| CSV v2 guide/sample | Documentation-only pending the missing KIRO Section F; not accepted by the current importer |
| Delay alerts and officer CSV notices in plain Hindi, preview before queue, dedupe | Built. On demand only. Limited to the officer's own block, and a send checks the number against the registry binding |
| Local demo helpers `cli demo-register` and `cli demo-ask` (demo IDs only, nothing sent) | Built |
| PDF statement | **Not built** (text and voice only) |
| Background scheduler for watchers, alerts or sending | **Not built**. Every step runs on demand |
| Any live government connection (FAMS, PFMS, BCPM MIS, bank) | **Not built**. Needs written permission, specification and credentials |
| Rejection reason from FAMS or PFMS | **Not stored** by the ledger, so a rejection cause shows as UNKNOWN |
| Link from the WhatsApp registry to platform workers | **Partial**: by ASHA ID only. Phone numbers are not stored (salted hash only), so sending needs a number supplied for that run |
| Dashboard page for notice preview and queue | **Not built** (JSON routes only) |

Tests: latest full SQLite suite for this work: **741 passed, 252 skipped**. PostgreSQL 16: 914 passed, 2 skipped in an earlier run before photo intake; not rerun for this change. Mutation check: 57 of 57 mutants caught. Details in [`docs/integration/INTEGRATION_TEST_REPORT.md`](docs/integration/INTEGRATION_TEST_REPORT.md).

## Configuration

Set these as environment variables only. Never commit them. See `.env.example`.

| Variable | Purpose |
|---|---|
| `ASHA_AUTH_SECRET_KEY` | **Required for sign-in.** At least 32 characters; signs access tokens and CSRF tokens. Without it every login answers 503 |
| `ASHA_COOKIE_SECURE` | Dashboard cookie is `Secure` (default `true`). Set `false` only for plain-http local runs |
| `ASHA_DEMO_ENABLED` | Turns on `/chat`, `/api/text`, `/api/voice`, `/api/health` (default `false`) |
| `ASHA_DEMO_LOGIN_USERNAME`, `ASHA_DEMO_LOGIN_PASSWORD` | Demo only (set by `scripts/run_demo.sh`). Pre-fills the sign-in form, and only when `ASHA_DEMO_ENABLED=true` and the named user is an active account in the demo state `ZZ`. Otherwise ignored, with a startup warning saying why. Never set these on a real deployment |
| `ASHA_DATABASE_URL` | PostgreSQL (or other SQLAlchemy URL) for the platform tables. Empty = the SQLite file below |
| `ASHA_DATABASE_PATH` | SQLite file for the chatbot's tables (and the platform tables when no URL is set) |
| `ASHA_AUTO_MIGRATE` | Apply migrations on start (default `true`). Set `false` on multi-replica PostgreSQL and run `python -m asha_shahayak.cli migrate` as a release step |
| `ASHA_OFFICER_TOKEN` | Legacy shared credential, `x-officer-token` header only |
| `ASHA_LEGACY_OFFICER_TOKEN_ENABLED` | Set `false` to switch the shared token off |
| `ASHA_API_KEY` | Machine API (`/v1/*`) key |
| `ASHA_INTAKE_PAYLOAD_RETENTION_DAYS`, `ASHA_COMPLAINT_DRAFT_RETENTION_DAYS`, `ASHA_RETENTION_INTERVAL_HOURS` | Retention policy (30 / 7 days; run every 24 h, `0` = off). Run it by hand with `python -m asha_shahayak.cli retention --dry-run` |
| `ASHA_INTEGRATION_ENCRYPTION_KEYS`, `ASHA_INTEGRATION_HASH_KEY` | V3 integration layer: Fernet key list for stored credentials and payloads, and the keyed-hash secret for identifiers. Without a key the layer refuses to store secrets |
| `ASHA_INTEGRATION_PAYLOAD_RETENTION_DAYS`, `ASHA_INTEGRATION_RATE_LIMIT_PER_MINUTE` | Raw integration payload retention (90 days) and the in-process rate limit on the webhook, import and console endpoints (120 per minute, `0` = off; single process only) |
| `ASHA_SESSION_SALT` | Salt for hashing phone numbers and session memory. **Without it WhatsApp registration, and therefore any record lookup, is off** |
| `ASHA_SARVAM_API_KEY` | Speech-to-text and text-to-speech (optional) |
| `ASHA_DOCUMENT_READER`, `ASHA_DOCUMENT_READER_TIMEOUT_SECONDS`, `ASHA_DOCUMENT_READER_POLL_INTERVAL_SECONDS` | WhatsApp form reader selection and bounded Sarvam Document AI polling |
| `ASHA_DEMO_MODE` | Enables only the fictional A5/A12/A40 photo-intake rates and synthetic `demo-fast-forward`; keep `0`/unset outside an isolated demo |
| `ASHA_PHOTO_INTAKE_RETENTION_DAYS` | Encrypted photo/OCR payload retention (default 30 days) |
| `ASHA_META_VERIFY_TOKEN`, `ASHA_META_ACCESS_TOKEN`, `ASHA_META_PHONE_NUMBER_ID`, `ASHA_META_APP_SECRET` | WhatsApp Cloud API webhook (optional) |
| `WA_REPLY=1` | Enables outgoing WhatsApp replies |
| `ASHA_REGISTRY_CSV_PATH`, `ASHA_STATUS_CSV_PATH` | Default CSV paths |

Without a Sarvam key, voice notes go to human callback. Text works without any external credentials.

## API

| Route | Purpose |
|---|---|
| `POST /api/v1/auth/login`, `/refresh`, `/logout`; `GET /api/v1/auth/me` | Sign in with a username and password; short-lived access token plus a rotating refresh token |
| `GET/POST/PATCH /api/v1/admin/users` | User administration (admin only) |
| `POST /api/v1/payments/import` | Load a payment-status CSV. Records evidence; only an *attested* import (a named officer vouches for it) can confirm a payment |
| `/api/v1/integration/*`, `/api/v1/tracking/*`, `/api/v1/worker/*` | V3 integration, tracking and worker payment endpoints (signed-in, permission and state scoped). `POST /api/v1/integration/webhooks/{state}/{connector}` takes signed webhooks; see [`docs/WEBHOOKS.md`](docs/WEBHOOKS.md) |
| `GET /chat` | Demo chat page (only when `ASHA_DEMO_ENABLED`; signed-in users only) |
| `GET /dashboard`, `/dashboard/login` | MOIC Portal and sign-in page |
| `GET /dashboard/photo-claims` | Authenticated, jurisdiction-scoped MOIC photo-claim review |
| `GET /dashboard/photo-claims/{intake_id}/document` | Authenticated, scoped, no-store original document |
| `POST /dashboard/photo-claims/{claim_id}/decision` | Reason-required MOIC approve/reject/return using the claim transition service |
| `POST /dashboard/registry`, `/dashboard/status`, `/dashboard/data` | Officer CSV uploads (signed-in, CSRF-protected) |
| `POST /v1/intake` | Durably records a request and returns a receipt |
| `POST /v1/reconcile` | Text claim -> extraction -> reconciliation -> gap trace. Pass `asha_id` to also look up that worker's block record; without it none is looked up |
| `POST /v1/complaints/{id}/decision` | Confirm or reject a complaint draft |
| `GET/POST /webhooks/whatsapp` | WhatsApp Cloud API webhook (signed) |

Full documentation: `/docs`.

## Repository layout

- `asha_shahayak/` application code (API, extraction, rules, FactSet, validator, ledger, dashboard, ASR/TTS, WhatsApp)
  - `auth/` sign-in, sessions, roles and permissions; `db/` platform models and engine; `migrations/` Alembic; `connectors/` mock and file-import payment sources; `retention.py`, `privacy.py`, `audit.py`
- `asha_shahayak/government_integration/` the V3 layer (connectors, contracts, core, adapters, transports, synchronization, tracking, reconciliation, dashboards, states, mock_server, console, examples)
- `docs/PLATFORM_FOUNDATION.md` the platform database, auth model, connectors, and what is and is not built; `docs/` also holds the OpenAPI file, JSON schemas, CSV templates and webhook notes
- `tools/` development tools (contract export, mutation check, performance timing)
- `data/` sample rate card and sample CSVs
- `demo_test_bot/` standalone browser test bot
- `tests/` automated tests
- `Privacy policy/` privacy policy and data-deletion pages
- `docs/project/PROJECT_REPORT.md` detailed code report

## Roadmap

- Pilot with real ASHA workers and a block office; test Hindi/Awadhi speech accuracy.
- Replace the sample rate card with the verified UP incentive schedule and connect real payment records.
- Verified WhatsApp Business number, IVR for basic phones, Bhashini as an alternative speech provider. Port the chatbot's own tables to PostgreSQL (the platform tables already support it).

## License

MIT. See [LICENSE](LICENSE).
