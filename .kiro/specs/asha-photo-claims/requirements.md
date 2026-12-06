# Requirements: photo claims (ASHA incentive form by WhatsApp)

Source: the full requirement document saved in `.agents/tasks/task-v5-photo-claims/SPEC.md`. This file lists what was built against it. Items not built are listed at the end.

## Goal

An ASHA photographs her monthly incentive form and sends it to the WhatsApp bot. A document reader extracts the lines, a rule engine (code, never an LLM) checks them, the ASHA confirms with yes or no, and a claim is created that goes ANM, BCPM, MOIC. Every stage change is told to the ASHA in plain Hindi (text and voice). She can ask where her claim is, why it was rejected and what is missing.

## Fixed rules

1. No evidence, no claim. Amounts, dates and status are never decided by an LLM. Money is integer paise.
2. The new flow writes no payment. New code never sets `paid` or `paid_amount_paise`. No payment word in its messages or screens.
3. Claim stages ANM, BCPM, MOIC and maker-checker are unchanged. Amounts can only go down. The MOIC cannot raise or change an amount.
4. Everything is behind `ASHA_PHOTO_CLAIMS_ENABLED` (default `0`). With the flag off, an image or document gets one polite message and nothing is stored. Text and audio behave as before.
5. Fail closed. A reader error, an empty or late answer, a failed check or a failed TTS never creates a claim. TTS failure still sends the text.
6. Idempotency by WhatsApp message id. The webhook signature check is unchanged.
7. Privacy: phone numbers only as hashes. Photos are stored encrypted (Fernet keys from `ASHA_INTEGRATION_ENCRYPTION_KEYS`), purged after `ASHA_PHOTO_RETENTION_DAYS`, and shown only on a scope-checked, authenticated, audited route. Beneficiary references are HMACs (`ASHA_INTEGRATION_HASH_KEY`).
8. Honest labels: anything tested only with mocks is called mock-tested. Demo data carries "SYNTHETIC / डेमो".

## Functional requirements (built)

| # | Requirement | Where |
|---|---|---|
| R1 | Reader interface with Sarvam Document AI (`doc_ai`), optional Gemini, and mock readers, chosen by `ASHA_DOC_READER` | `claims_intake/readers.py` |
| R2 | Engine 1: per-line and whole-form checks, verdict OK / REVIEW / INCOMPLETE, Hindi reason and fix hint per flag | `claims_intake/validation.py` |
| R3 | Pipeline: photo, reader, checks, wait for yes/no, claim through `claims_service` | `claims_intake/service.py` |
| R4 | Encrypted photo store, retention, audited read | `claims_intake/store.py`, `retention.py` |
| R5 | Engine 2: Hindi template messages, validated, then TTS | `claims_intake/messages.py`, `tts.py` |
| R6 | WhatsApp `image` and `document` branches, yes/no answers, claim questions | `whatsapp.py`, `claims_intake/chat.py`, `intent.py` |
| R7 | Demo bot `POST /api/photo`, `GET /api/notices`, camera button, same pipeline as WhatsApp | `demo_test_bot/` |
| R8 | MOIC review screen: photo with zoom, read lines, warnings, approve / reject / return with required reason, no amount field | `claims_intake/review.py`, `templates/claim_review.html`, `dashboard.py` |
| R9 | Stage notices in order (submitted, ANM, BCPM, MOIC, approved / returned / rejected), claim timeline | `claims_intake/chat.py`, `notices.py` |
| R10 | `demo-fast-forward` CLI and `demo-up` additions (`demo-anm`, flags, offline demo reader) | `cli.py`, `demo_up.py`, `claims_intake/demo_reader.py` |
| R11 | Status CSV rule v2 (form-shaped, new stages, shared row checks) | `status.py`, `docs/CSV_RULE_V2_HI.md`, `docs/samples/status_v2_sample.csv` |
| R12 | Rate card draft from form photos (`rate-card-draft`) and admin verify (`rate-card-verify`) | `claims_intake/rate_card.py`, `cli.py` |
| R13 | Migration 0010 (`photo_claim_submissions`, `form_activity_aliases`) | `migrations/versions/0010_photo_claims.py` |

## Not built or not verified

- No test with a real WhatsApp number or a real ASHA.
- OCR accuracy on handwritten Hindi forms is untested.
- Real incentive rates are not verified. The only rates used are fictional demo rates (A5 = 100, A12 = 200, A40 = 50 rupees per unit), and only when `ASHA_DEMO_MODE=1`.
- The rate card draft or verified file is not read by any claim engine yet. Wiring is open.
- Consent plus encrypted phone storage plus a Meta-approved template message for a closed 24-hour window: not built.
- Multi-page forms beyond what the reader accepts per file: not specially handled.
- The form columns come from the requirement's Appendix A. They are not matched to a real form photo (none was available).
