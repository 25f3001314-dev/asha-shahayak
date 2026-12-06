# WhatsApp photo-to-claim intake requirements

## Scope

An ASHA submits a monthly incentive form in WhatsApp. The service reads the document,
checks it with deterministic rules, asks the ASHA to confirm, and sends a resulting claim
through the existing ANM -> BCPM -> MOIC workflow. The new flow ends at the MOIC decision.
It does not include payment tracking, gap analysis, grievances, or BAM processing.

The user referenced `KIRO_PROMPT_HI.md`, two form photos, and
`docs/CSV_RULE_V2_HI.md` / `docs/samples/status_v2_sample.csv`. These files were not present
when this update was verified. The field list below is therefore taken from the user's
written prompt; exact matching against the photos remains pending.

## Invariants

1. No claim is created until an authenticated, registry-bound ASHA explicitly confirms.
   `REVIEW`, `INCOMPLETE`, unknown rates, OCR/provider errors, and a negative/ambiguous
   confirmation create no claim.
2. OCR output is untrusted. Activities must map uniquely to a configured activity and
   applicable rate; all arithmetic uses integer paise. OCR-declared rates and totals are
   comparison evidence only.
3. Only explicitly selected demo mode may use the three supplied fictional rates. They are
   labelled `डेमो दर` everywhere and never represented as official.
4. The WhatsApp service principal has only `CLAIMS_RECORD` and is bound to the worker resolved
   from the sender's salted-hash registry binding. Its audit identity is `whatsapp-intake`.
5. The existing claim service, stage order, maker-checker restrictions, reason requirements,
   expected-version checks, and amount-decrease-only rules are preserved. The new path ends
   at MOIC; it makes no further transition.
6. WhatsApp message ID is the unique idempotency key. A replay cannot create a second
   document intake, activity, claim, or status notice. Meta webhook signature verification
   remains mandatory.
7. Phone numbers are never persisted in clear. Original images/PDFs and sensitive OCR are
   encrypted with the existing Fernet `SecretBox`; missing encryption configuration refuses
   persistence. Beneficiary references, if needed, use the existing keyed HMAC.
8. Document viewing requires authentication and jurisdiction/worker scope, and responses are
   `no-store`. Retention deletes encrypted document/OCR payloads.
9. All new ASHA-facing copy is short Hindi, validated before sending; optional Sarvam TTS
   failure must not remove the text response.
10. Demo fixtures and rates are visibly synthetic. Mock tests do not establish live provider
    connectivity or OCR accuracy.

## Form fields

Use the fields explicitly stated in the user's prompt:

- form sequence number, programme, activity label;
- declared incentive per unit, monthly work count;
- ASHA-declared total and BCPM-declared total;
- month/year, ASHA ID/name, and signature/verification indicator.

The exact field names and layout are **photo se milan baaki** until the two referenced images
are available and reviewed.

## Outcomes

- `INCOMPLETE`: unreadable/unsupported document, missing required identity/period/row data,
  no unique activity mapping, or no applicable approved rate outside demo mode. Explain what
  is missing and how to resend/correct it.
- `REVIEW`: low/unknown confidence, ambiguous mapping, invalid count, amount mismatch,
  duplicate row, existing monthly claim, or missing/unclear required verification.
- `OK`: all required data and mappings are unambiguous and consistent. `OK` still requires
  explicit ASHA confirmation.

Each flag has a stable code, Hindi explanation, optional row number, and available confidence
and source evidence.

## User flow

1. Receive signed WhatsApp `image` or supported `document`, enforce MIME/size limits, and
   promptly return HTTP 200 while work runs in the background.
2. Send a short receipt; resolve the sender through the existing registry binding.
3. Download and encrypt the media, run the explicitly configured reader, persist encrypted
   extraction, and validate against the worker/period/configured rate data.
4. Show read values, calculated amount, flags, and specific correction guidance. Ask
   `सही है? हाँ/नहीं`. Only `OK` can be confirmed automatically; review/incomplete paths do
   not create claims.
5. On explicit yes, call existing `record_activity` and `build_claim` through the restricted
   WhatsApp service principal. On no, timeout, malformed reply, duplicate, or any error, do
   not create a claim.
6. MOIC sees only in-scope claims with image, extracted fields, and flags. Advance, reject,
   or return using existing transition service; reject/return require a reason and all writes
   use CSRF and `expected_version`. The form has no amount-edit control.
7. Send validated Hindi text and optional voice updates in sequence for receipt, OCR result,
   confirmation/submission, ANM, BCPM, MOIC, and the final MOIC decision. No raw phone number
   is added to the notification store; deliver queued updates only on the next verified
   inbound message.

## Demo rates

The only allowed fictional demo rates are A5 = ₹100, A12 = ₹200, and A40 = ₹50 per unit,
from the user's prompt. Store these separately from approved rates, use only when
`ASHA_DEMO_MODE=1`, label every display `डेमो दर`, and never let them activate or override an
official rate. No other rates or activity mappings may be inferred.

## CSV v2 boundary

The referenced KIRO Section F is unavailable, so its v2 contract and relationship to the
existing status/payment CSV importer cannot be verified. The current Hindi guide/sample are
published separately but are documentation-only; do not claim the importer accepts them or
map them into the photo-claim workflow until Section F is reviewed. Existing CSV formats
remain unchanged in the meantime.

## Acceptance criteria

- Webhook responds promptly and verifies Meta signatures; duplicate IDs remain idempotent.
- No claim or activity exists before explicit ASHA confirmation.
- Missing approved rates outside demo mode fail closed; demo rates only work under explicit
  demo mode and always remain visibly fictional.
- Image/OCR contents cannot be retrieved without authentication and matching worker scope.
- MOIC decisions are audited and retain approval history, reasons, and optimistic version
  checks; amount is not editable on the new page.
- OCR status notifications are validated Hindi text with optional voice; live provider use is
  never claimed based only on mocks.
