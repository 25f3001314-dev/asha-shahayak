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

It creates `demo_run/`, generates random demo secrets once (kept in `demo_run/.env.demo`, git-ignored, reused on every restart, so a new terminal never loses them), migrates, loads the demo story (state `ZZ`), creates `demo-moic`, `demo-bcpm` and `demo-asha1`, and starts the server on `0.0.0.0:8000` (Codespaces port forwarding works). It prints the login address, username and password; the sign-in form is pre-filled, so you only press **Sign in**. Run it again any time: it is idempotent. It uses `demo_run/app.sqlite3` and ignores `ASHA_DATABASE_URL`; only an explicit `ASHA_DATABASE_PATH` points it elsewhere. After pulling new code, stop the server (Ctrl+C) and run it again, or the old page stays.

The manual route (your own accounts):

Sign-in is required: the dashboard and the chat both show real payment records, so neither is open to anonymous visitors. The chat is also **off unless `ASHA_DEMO_ENABLED=true`**.

1. Start the server with the settings in [Run locally](#run-locally) and create a MOIC Portal account (`python -m asha_shahayak.cli create-user --username officer --role moic`; `--role bcpm` also works).
2. Open `/dashboard`, sign in, and upload a registry CSV and a status CSV (the sample files are in [`data/`](data)).
3. Create an ASHA account linked to one of the uploaded IDs, open `/chat` and sign in as her.
4. Ask a question, for example `vaccination january count 3 amount 300`. She can only ever see her own record.
5. The reply comes only from the uploaded record. If there is no evidence, the assistant says so.

The API documentation is at `/docs`.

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
- **Read next:** [`GOVERNMENT_INTEGRATION_RESEARCH.md`](GOVERNMENT_INTEGRATION_RESEARCH.md), [`GOVERNMENT_CONNECTOR_ARCHITECTURE.md`](GOVERNMENT_CONNECTOR_ARCHITECTURE.md), [`UP_PAYMENT_INTEGRATION.md`](UP_PAYMENT_INTEGRATION.md), [`PFMS_INTEGRATION_SPEC.md`](PFMS_INTEGRATION_SPEC.md), [`FAMS_INTEGRATION_SPEC.md`](FAMS_INTEGRATION_SPEC.md), [`EKAVACH_INTEGRATION_SPEC.md`](EKAVACH_INTEGRATION_SPEC.md), [`PAYMENT_EVENT_MODEL.md`](PAYMENT_EVENT_MODEL.md), [`RECONCILIATION_ENGINE.md`](RECONCILIATION_ENGINE.md), [`INTEGRATION_SECURITY.md`](INTEGRATION_SECURITY.md), [`STATE_ONBOARDING_GUIDE.md`](STATE_ONBOARDING_GUIDE.md), [`CONNECTOR_DEVELOPER_GUIDE.md`](CONNECTOR_DEVELOPER_GUIDE.md), [`INTEGRATION_TEST_REPORT.md`](INTEGRATION_TEST_REPORT.md), [`docs/WEBHOOKS.md`](docs/WEBHOOKS.md), [`docs/LICENSE_ATTRIBUTION.md`](docs/LICENSE_ATTRIBUTION.md).
- **For partners:** OpenAPI in `docs/openapi.json`, JSON schemas in `docs/schemas/`, CSV templates in `docs/templates/`, an example connector in `asha_shahayak/government_integration/examples/`, and tools in `tools/` (`export_contracts.py`, `mutation_check.py`, `perf_ledger.py`).
- **Docker:** a `Dockerfile` and `docker-compose.yml` are provided but **were not built or run** (no Docker daemon was available where they were written). Review and build them before relying on them.

## V4: WhatsApp payment journey (prototype)

Branch `feature/v4-whatsapp-payment-journey` builds on V3 so an ASHA can ask on WhatsApp where her money is, and an officer can see where claims wait. **It never releases money, and no government system is connected.** Judges: start with [`DEMO_WALKTHROUGH_HI.md`](DEMO_WALKTHROUGH_HI.md) (Hindi, exact commands). Why payments are delayed: [`DELAY_ANALYSIS.md`](DELAY_ANALYSIS.md) (analysis from repository documents and public sources, not measured data).

| Part | Status |
|---|---|
| Claim service: record work, build a claim, ANM, BCPM, MOIC, BAM in order, maker-checker (the person who recorded or built a claim cannot decide it either), amounts can only go down (`/api/v1/claims`) | Built. Never sets a paid status or writes `paid_amount_paise` |
| Source watchers (7, on demand): last seen, health, real and synthetic events counted apart | Built. None is connected to a government system |
| Demo story: five example ASHAs with full 11-stage timelines, badge "डेमो डेटा", never a confirmed payment (`cli demo-story`) | Built. Mock data only |
| Stuck-payment view: days at stage, who it waits on, cause only from stored records, otherwise UNKNOWN (`/dashboard/payments?view=stuck`) | Built |
| Hindi WhatsApp statement, one line per month, per-line validation, voice note path (`मेरा हिसाब`) | Built. Mock-tested; live Meta and Sarvam **not verified** |
| Delay alerts and officer CSV notices in plain Hindi, preview before queue, dedupe | Built. On demand only. Limited to the officer's own block, and a send checks the number against the registry binding |
| Local demo helpers `cli demo-register` and `cli demo-ask` (demo IDs only, nothing sent) | Built |
| PDF statement | **Not built** (text and voice only) |
| Background scheduler for watchers, alerts or sending | **Not built**. Every step runs on demand |
| Any live government connection (FAMS, PFMS, BCPM MIS, bank) | **Not built**. Needs written permission, specification and credentials |
| Rejection reason from FAMS or PFMS | **Not stored** by the ledger, so a rejection cause shows as UNKNOWN |
| Link from the WhatsApp registry to platform workers | **Partial**: by ASHA ID only. Phone numbers are not stored (salted hash only), so sending needs a number supplied for that run |
| Dashboard page for notice preview and queue | **Not built** (JSON routes only) |

Tests: SQLite 668 passed, 248 skipped. PostgreSQL 16: 914 passed, 2 skipped (audio tests need `ffmpeg`). Mutation check: 57 of 57 mutants caught. Details in [`INTEGRATION_TEST_REPORT.md`](INTEGRATION_TEST_REPORT.md).

## V5: photo claims (ASHA incentive form by WhatsApp)

Branch `feature/v5-photo-claims`. An ASHA sends a photo (or PDF) of her monthly incentive form. A document reader extracts the lines, rule code checks them, she confirms with yes or no, and a claim goes ANM, BCPM, MOIC. The MOIC reviews the photo with warning marks and approves, rejects or returns it (a reason is required for the last two). She is told every stage in Hindi (text and voice) and can ask "मेरा दावा कहाँ है?", "क्यों reject हुआ?", "क्या छूटा?". The flow is **off by default** (`ASHA_PHOTO_CLAIMS_ENABLED=0`), writes no payment, and all of it is fail-closed. Design: [`.kiro/specs/asha-photo-claims/design.md`](.kiro/specs/asha-photo-claims/design.md). Audit and status: [`docs/PHOTO_CLAIMS_AS_IS_HI.md`](docs/PHOTO_CLAIMS_AS_IS_HI.md). Demo steps: [`DEMO_WALKTHROUGH_HI.md`](DEMO_WALKTHROUGH_HI.md) part 5. The new code is in `asha_shahayak/claims_intake/` and is self-contained, so it can be merged by hand with unpushed work from another checkout.

### Limits, stated plainly

- **No test with a real WhatsApp number or a real ASHA.** The WhatsApp photo path is tested only with mocked Meta calls.
- **Handwriting OCR accuracy is untested.** That is why both the ASHA's confirmation and the MOIC's review exist. The form columns come from the requirement document, not from a real form photo.
- **Real rates are not verified.** The demo rates (A5 = 100, A12 = 200, A40 = 50 rupees per unit) are fictional and work only with `ASHA_DEMO_MODE=1`. Without a verified rate no claim is created. The drafted rate card file (`rate-card-draft`) is not read by the claim engines yet.
- **Gemini is an optional backup, off by default** (`ASHA_DOC_READER=sarvam` is the default).
- **Mock-tested only, never run live:** Sarvam Document AI (`doc_ai`), Gemini, live WhatsApp sending, and Sarvam text-to-speech (including the slower pace setting).
- On WhatsApp, a stage notice reaches the ASHA after her next message, because Meta allows free text only inside a 24-hour window and only a phone hash is stored. Consent plus a Meta template message for a closed window is not built. In the demo bot notices appear in the chat directly.
- Photos are removed after `ASHA_PHOTO_RETENTION_DAYS` (default 90); the MOIC review needs the photo inside that window.
- Not mutation-tested: the WhatsApp path, review screen, CSV v2 and rate card CLI. The engine and service have 26 mutants, all caught.
- Tests: SQLite 934 passed, 322 skipped. PostgreSQL: 1254 passed, 2 skipped.

### Render pre-deploy checklist

1. Keep `ASHA_PHOTO_CLAIMS_ENABLED=0` until every item below is done. Never set `ASHA_DEMO_MODE=1` on a real deployment (it switches on fictional rates).
2. Set `ASHA_AUTH_SECRET_KEY`, `ASHA_SESSION_SALT`, `ASHA_INTEGRATION_ENCRYPTION_KEYS` (Fernet) and `ASHA_INTEGRATION_HASH_KEY`. Photos are encrypted with the first, and beneficiary references use the hash key. Keep the keys: losing the encryption keys makes stored photos unreadable.
3. Run the migrations up to 0010 (head): `python -m asha_shahayak.cli migrate`. Set `ASHA_AUTO_MIGRATE=false` on several replicas and run it as a release step.
4. Attach a **persistent disk** and point `ASHA_DATABASE_PATH` at it. The SQLite file holds the chatbot tables, the notice outbox and the stored photos. Render's default disk is wiped on every deploy. Without `ASHA_DATABASE_URL` the platform tables use the same file.
5. Set `ASHA_SARVAM_API_KEY`, and `ASHA_DOC_READER=sarvam`. Set `ASHA_META_*` and `WA_REPLY=1` only when WhatsApp is ready.
6. Know that without `ASHA_DEMO_MODE=1` every form line is INCOMPLETE today: verified rates cannot reach the claim engines yet (the `rate-card-verify` file is not read by them). A real launch needs that wiring first.
7. Run one real-photo test with a test number, then switch the flag to `1`.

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
| `ASHA_SARVAM_API_KEY` | Speech-to-text, text-to-speech and Document AI for photo claims (optional) |
| `ASHA_PHOTO_CLAIMS_ENABLED` | Photo claims on (`1`) or off (`0`, default). Off: an image gets one polite message and nothing is stored |
| `ASHA_DEMO_MODE` | `1` enables the fictional demo rates and the offline demo reader. Never on a real deployment. Different from `ASHA_DEMO_ENABLED` (the `/chat` page) |
| `ASHA_DOC_READER` | `sarvam` (default, Document AI, needs `ASHA_SARVAM_API_KEY`), `gemini` (optional backup) or `mock` |
| `ASHA_GEMINI_API_KEY`, `ASHA_GEMINI_MODEL` | Only for `ASHA_DOC_READER=gemini` (default model `gemini-2.0-flash`) |
| `ASHA_PHOTO_MAX_BYTES`, `ASHA_PHOTO_MIN_CONFIDENCE` | Photo size limit (5 MiB) and the confidence below which a read is flagged for review (0.8) |
| `ASHA_PHOTO_RETENTION_DAYS` | Days before stored photos are removed (90) |
| `ASHA_PHOTO_CONFIRM_WINDOW_HOURS` | How long her yes or no still counts for a photo (24) |
| `ASHA_DOC_AI_TIMEOUT_SECONDS`, `ASHA_DOC_AI_POLL_SECONDS` | Document AI job timeout (90) and poll interval (3) |
| `ASHA_TTS_PACE` | Speaking pace of voice replies, 0.5 to 2.0 (default 0.9). Applies to all voice replies |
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
- `PROJECT_REPORT.md` detailed code report

## Roadmap

- Pilot with real ASHA workers and a block office; test Hindi/Awadhi speech accuracy.
- Replace the sample rate card with the verified UP incentive schedule and connect real payment records.
- Verified WhatsApp Business number, IVR for basic phones, Bhashini as an alternative speech provider. Port the chatbot's own tables to PostgreSQL (the platform tables already support it).

## License

MIT. See [LICENSE](LICENSE).
