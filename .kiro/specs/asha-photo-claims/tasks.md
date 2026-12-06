# WhatsApp photo-to-claim implementation tasks

Do not start a later dependency until its prerequisites and focused/full tests are green.
The photo layout and official rate mapping are not verified; code must fail closed where
those facts are needed.

## P0 — safe demo path

- [x] P0.1 Add a strict normalized extraction model, user-provided form field list, confidence
      annotations, and `OK` / `REVIEW` / `INCOMPLETE` results. Exact photo match pending.
- [x] P0.2 Implement Sarvam Document AI `doc_ai.extract` and the mock reader,
      supported MIME/size checks, bounded polling, and offline failure tests.
- [x] P0.3 Add image/document webhook handling, bounded media download, prompt receipt, and
      background OCR with existing Meta signature and message-ID idempotency.
- [x] P0.4 Add Alembic-backed encrypted intake storage, sender/worker binding, retention, and
      scope-checked authenticated document retrieval.
- [x] P0.5 Add detailed Hindi guidance and sender-bound yes/no confirmation. No confirmation,
      no activity or claim.
- [x] P0.6 Support monthly quantities safely and build claims through existing activity/claim
      services only; implement a least-privilege `whatsapp-intake` principal and prevent use
      without an applicable approved rate/mapping.
- [x] P0.7 Add a scoped MOIC review queue with photo/OCR/flags and approve/reject/return using
      existing transition, maker-checker, CSRF, reasons, audit, and expected version.
- [x] P0.8 Add ordered status notices, validated Hindi claim questions, optional TTS, and
      delivery only on the next verified inbound message.
- [x] P0.9 Add `ASHA_DEMO_MODE=1`-gated fictional A5/A12/A40 rates, never official, and a
      synthetic-only `demo-fast-forward` CLI using real transition rules.
- [ ] P0.10 Reconcile the existing CSV v2 documentation/sample with the missing KIRO Section F
      before implementing importer behavior; keep the existing status/payment importer separate.
- [x] P0.11 Update `.env.example`, README, and Hindi demo walkthrough. Mark mock-only behavior
      accurately; run full pytest and `git diff --check`.

## Release prerequisites

- [ ] Confirm the real form layout and required verification marks from both original photos.
- [ ] Obtain approved production activity mappings/rates; do not promote demo rates.
- [ ] Set stable private auth, encryption, and hash keys; configure durable database and
      retention before deploy.
- [ ] Verify Meta webhook signature and the WhatsApp business number. Keep outgoing replies
      disabled until synthetic smoke tests pass.
- [ ] Evaluate OCR on consented synthetic/redacted forms; no live provider call in automated
      tests.
