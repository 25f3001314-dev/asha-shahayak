# Design: photo claims

Written fresh in this repository. See `requirements.md` for scope and `docs/PHOTO_CLAIMS_AS_IS_HI.md` for the audit that came before the build.

## Files that were not available

These existed only in the user's GitHub Codespace (unpushed) and were not in this repository:

- `claims_intake/` with its original `readers.py` and `validation.py`
- `KIRO_PROMPT_HI.md`, `KIRO_NEXT_HI.md`
- `docs/CSV_RULE_V2_HI.md` (rebuilt here from section 5.6 of the requirement document)
- the form photos `docs/samples/incentive_form_page1.jpg` and `incentive_form_page2.jpg`
- earlier `.kiro/specs/asha-photo-claims/*` (these three spec files are new)

Consequences: `claims_intake/` was rebuilt from the requirement document, so the audit of the old `readers.py` and `validation.py` could not be done. The form schema uses Appendix A of the requirement and is not matched to a real form photo. Unpushed Codespace changes to `asha_shahayak/whatsapp.py`, `data/status_v2_sample (1).csv` and `docs/samples/ASHA_PROJECT_FULL_HI.md` are not visible here. The new modules are self-contained so the user can merge by hand. Edits to existing files were kept small (see "Changes to existing code").

## Architecture

One pipeline, two doors. `claims_intake.service.PhotoClaimService` is called by both the WhatsApp handler (`whatsapp._handle_photo_message`) and the demo bot (`POST /api/photo`). Both get the service from `whatsapp.photo_service(settings)`.

Flow: photo stored encrypted (committed before the reader runs), reader extracts form rows with confidence, engine 1 gives OK / REVIEW / INCOMPLETE with flags, the bot reads back what it understood and asks yes or no. INCOMPLETE gives no prompt and no claim. After a yes, each form line becomes one `record_activity` and one claim item, then `build_claim` and `transition` of `claims_service` (unchanged). MOIC decisions use `claims_service.transition` at stage `moic`.

## Chosen defaults for open questions

1. **Claims_intake name clash.** Built new here. On a later merge the user reconciles by hand rather than us guessing at unpushed work.
2. **Intake service accounts.** `users` rows `whatsapp-intake` and `demo-bot`: role asha, `is_active` false, `password_hash` `!` (cannot log in), permission `CLAIMS_RECORD` only. A Principal is built per request from the registry-bound worker (asha_id, state), so an intake account cannot act for another ASHA. Audit actor is the account name, the channel is also in `claims_intake.*` audit detail. Intake accounts cannot read photos.
3. **Activity mapping.** The three old text activities (`vaccination`, `home_visit`, `antenatal_visit`) are unchanged. Photo lines use the form serial `A1`..`A74`, stored as heads `FORM-A<n>`, created lazily and only for demo rates with `SAMPLE_ONLY` rate versions. An alias table (`form_activity_aliases`, `ADMIN_CONFIGURED`) exists for later admin mapping. No automatic mapping between old text names and form serials, because no verified mapping exists. Each line is `other_approved` with `quantity = units`, `unit_rate`, `calculated = units x rate` in paise, `beneficiary_ref` = HMAC of asha|month|serial, `evidence_ref` = `photo:<id>`. `claims_service` is not modified (only its private `_retotal` and `_reaches_worker` are imported).
4. **Rate gating.** No verified rate means no claim. Demo rates A5 = 100, A12 = 200, A40 = 50 exist only with `ASHA_DEMO_MODE=1` and are shown as "डेमो दर". A line with no verified rate is INCOMPLETE and is never priced at zero. A stored rate that differs from the card refuses with `rate_conflict`. On an amount mismatch our units x rate is used.
5. **Verdicts.** INCOMPLETE: no prompt, no claim. REVIEW: needs a yes, flags are stored in item evidence and shown to the MOIC. Confidence below 0.8 or unknown is REVIEW. Below 0.3 is unreadable and INCOMPLETE. An ambiguous alias match is INCOMPLETE (stricter than the requirement's REVIEW, since no rate can be chosen).
6. **One claim per worker and month.** An existing claim blocks (`claim_exists`) unless it is returned for correction. Then a newly confirmed photo cancels the old items, rebuilds and calls `claims_service.resubmit`.
7. **Document reader.** Default `sarvam`, optional `gemini` (off unless chosen and keyed), `mock` for tests. Offline demo: `DemoScriptReader` (only when reader is `mock` and demo mode is on). Sarvam via the installed SDK `sarvamai` `client.doc_ai` (extract, get_status, get_results). SDK chosen over raw REST because it exposes the job calls and an idempotency key (a hash of photo and schema). The `sarvamai` lower bound in `pyproject.toml` was raised from 0.1.36 to 0.1.50 (`language` on extract needs it); no new dependency, locks regenerated with no diff. Per the Sarvam docs JPEG, PNG, TIFF and PDF are accepted directly, so there is no image-to-PDF step. Language `hi-IN`. Job is asynchronous: create, poll every `ASHA_DOC_AI_POLL_SECONDS`, give up after `ASHA_DOC_AI_TIMEOUT_SECONDS`. The deprecated `document_intelligence` API is not used.
8. **TTS.** Kept the current docs model `bulbul:v3` and speaker `ritu` (valid). Added `pace` 0.9 (docs range 0.5 to 2.0), override with `ASHA_TTS_PACE`; a bad value falls back to 0.9. This slows all voice replies, including the old text and audio flow (audio only). `bulbul:v4-flash` needs `ASHA_TTS_MODEL` and `ASHA_TTS_SPEAKER` set together. Short sentences, numbers in words, month spoken. TTS failure leaves the text reply.
9. **24-hour window and stage notices.** `claims_service` does not push. `sync_stage_notices` pulls: one outbox notice per `ApprovalHistory` row of the worker's photo claims (dedupe key `claimstage:<claim>:<history id>`). On WhatsApp the notices go out right after her next message (text, audio or photo) through `_deliver_queued_notices` / `send_pending`. Reason: the registry stores only a phone hash, and Meta allows free text only inside the 24-hour window, so only an inbound message proves both the number and the open window. Not built: consent, encrypted phone storage and an approved template for a closed window (P1). In the demo bot the window is always open and `/api/notices` is polled, so notices appear in the chat.
10. **Flag-off behavior.** One polite message (`messages.DISABLED`), no download, nothing stored, message id marked processed.
11. **`ASHA_DEMO_MODE` vs `ASHA_DEMO_ENABLED`.** Separate. The first enables demo rates and the demo reader, the second the `/chat` page. `demo-up` sets both.
12. **Demo accounts.** `demo-up` adds `demo-anm`, sets the two flags (hard) and `ASHA_DOC_READER=mock` (default, operator may export `sarvam`), and assigns the five `DEMO-ASHA-*` workers' ANM and BCPM to `demo-anm` and `demo-bcpm`. `demo-asha1` is the ASHA login (no `demo-asha` alias). One BCPM account is enough because the intake account records the claim.
13. **Retention.** Default 90 days (`ASHA_PHOTO_RETENTION_DAYS`). The blob is nulled, the row stays. The MOIC review needs the photo inside that window; afterwards the page says the photo was removed. Hooked into `retention.py`.
14. **Photo yes/no vs complaint yes/no.** While a photo awaits her answer (window `ASHA_PHOTO_CONFIRM_WINDOW_HOURS`, 24) a yes or no goes to the photo. `classify_claim_intent` is a separate function from `classify_intent` so old text answers are byte-identical.
15. **Commits and transactions.** The service commits itself (after storing the photo, before the reader). On a claim error it rolls back and marks the submission failed. No savepoints (pysqlite quirk).
16. **CSV v2.** Units are stored in the existing `unit_count` column. `remark` and `row_flags` columns added with the same ALTER loop. Format errors refuse the file with a row number. Semantic problems flag the row and the file still loads. Row checks are shared with engine 1 (`validation.semantic_row_issues`). A flagged row is told as "जाँच में", never as certain. Old 4 and 7 column files behave as before.
17. **Rate card draft CLI.** Every drafted row is `verified=false`. Verify needs a source text and an existing serial. Mock-tested only.
18. **Dead `except AudioTooShortError` branch in `send_reply`.** Left as is (out of scope).

## Changes to existing code

`whatsapp.py` (image and document branches, `photo_text_reply`, `MediaClient.download` generalised), `intent.py` (new separate function), `tts.py` (pace), `status.py`, `factset.py`, `voice_status.py`, `notices.py`, `data_handler.py`, `dashboard.py` and `dashboard.html` (CSV v2, review routes), `retention.py`, `demo_up.py`, `cli.py`, `demo_test_bot/main.py` and `index.html`, `config.py`. New modules are under `asha_shahayak/claims_intake/`, plus `templates/claim_review.html` and migration 0010.

## Testing

All offline with mocks. Sarvam `doc_ai`, Gemini, live WhatsApp send and TTS are mock-tested only, never run against the live services. A mutation file (`tools/mutations_photo_claims.py`, run `tools/mutation_check.py "V5 photo"`) covers 26 mutants of the engine, all caught. The CSV v2, review screen, demo script and rate card CLI are tested but not mutation-tested. A grep test confirms `claims_intake` has no `paid_amount_paise`, ledger or payment transaction writes.
