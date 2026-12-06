# WhatsApp photo-to-claim intake design

## Verified inputs and current state

- Branch: `feature/v4-whatsapp-payment-journey`; existing user edits and untracked files are
  preserved.
- Baseline before this task: `python -m pytest -q` -> **678 passed, 248 skipped**.
- The referenced `docs/samples/incentive_form_page1.jpg`,
  `docs/samples/incentive_form_page2.jpg`, and `KIRO_PROMPT_HI.md` are not present. This design
  uses the user's message as the current prompt, uses its written field list, and records
  **photo se milan baaki**. No actual form image was inspected.
- The OCR foundation, WhatsApp integration, encrypted persistence, confirmation flow, claim
  creation, and scoped MOIC review are implemented in `claims_intake/`, `whatsapp.py`, and
  `government_integration/dashboard_routes.py`; provider integration remains mock-tested only.
- Sarvam Document AI `doc_ai.extract` SDK/API and the `sarvamai >= 0.1.50` minimum were
  previously verified. Reader tests are offline mocks only.

## Architecture

1. Keep the existing signature-verified WhatsApp webhook and background-task pattern.
   Extend `MediaClient` to handle image/PDF downloads with streaming size and MIME checks.
2. Persist an idempotent photo-intake row in the platform database. Store message ID, owner
   worker ID, state, expiry, MIME, and ciphertext only; encrypt document and extraction
   together with `SecretBox`. Refuse writes without a valid Fernet key.
3. Resolve the incoming sender using the salted-hash `AshaRegistry`, then
   `worker_for_registered_asha_id`. Do not trust an ASHA ID from OCR as authorization.
4. Use the existing `DocumentReader` provider selection and deterministic validation.
   Require a unique configured mapping and approved effective rate unless
   `ASHA_DEMO_MODE=1`, where only the three prompt-supplied sample rates are available.
5. Persist confirmation state encrypted and sender/worker-bound. Yes calls the existing claim
   service with a narrowly scoped `whatsapp-intake` principal. No/timeout/replay/failure
   creates no claim.
6. Add a dedicated MOIC queue and authenticated document route. Apply `StateScope`/worker
   checks before decrypting. Use the existing `claims_service.transition`, CSRF dependency,
   maker-checker, mandatory reasons, and expected-version behavior.
7. Store status notices without clear phone numbers. Use only a verified inbound sender for
   delivery; reuse existing validated Hindi reply and TTS paths.
8. Keep the existing status/payment CSV importer separate from photo claims. The referenced
   KIRO Section F was not available to establish which v2 fields or stages are still in scope;
   the written `docs/CSV_RULE_V2_HI.md` and sample remain documentation-only until reconciled
   with that section. Do not infer payment/gap/grievance behavior into this photo flow.

## Important constraints and choices

- **No payment, gap, grievance, or BAM action is part of this flow.** Existing unrelated
  modules remain untouched. The new workflow ends at MOIC.
- The written form columns are sequence, programme, activity, per-unit incentive, monthly
  work count, ASHA total, and BCPM total, plus month/year, ASHA identity, and
  signature/verification. Since the sample images are absent, exact layout, mandatory
  marks, and OCR schema-to-photo matching remain pending.
- The three supplied A5/A12/A40 values are fictional demo rates only. Do not copy them into
  active official rate-card configuration. Do not invent activity-to-`ActivityType`
  mappings from the missing form. If a mapping is unavailable, no claim is created.
- Existing `Activity` is event-based, whereas the form supplies monthly quantities. A claim
  implementation must represent a monthly count without fabricating individual work dates
  and must ensure the selected rate/mapping covers the reporting period. If this cannot be
  proven from the configured data, return `INCOMPLETE` rather than guessing.
- A MOIC approve/reject/return action must not add a later transition or alter the amount.
- Do not store phone numbers in a queue. Queue notices by worker/intake and send only when
  the bound sender next messages in the active WhatsApp window.
- Provide exact reasons in sanitized text. Do not report a status not present in the claim
  history; unknown data remains unknown.

## CSV v2 boundary

The KIRO Section F source was not present. A Hindi CSV v2 guide/sample are available in the
repository, but they describe the earlier status/payment CSV model and are not an implemented
photo-claim contract. Keep existing CSV behavior unchanged; reconcile that documentation with
the updated KIRO section before adding a parser, stage mapping, or status notifications.
Preserve both legacy formats meanwhile.

## Rollout boundary

No live Sarvam, Gemini, Meta, or production worker data is used in tests. Before a live pilot,
provide and review the actual form images, approve activity aliases/rates, configure Fernet
and HMAC keys, complete authorization/privacy review, verify the WhatsApp sender/webhook, and
test on synthetic accounts first. Mock-tested means only the adapters/flows were tested
without external provider calls.
