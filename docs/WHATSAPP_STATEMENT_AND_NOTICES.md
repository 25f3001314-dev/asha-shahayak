# WhatsApp statement, delay alerts and officer notices

An ASHA has WhatsApp only. So the monthly statement is short Hindi text, one line per month, and
the same text is spoken as a voice note by the existing Sarvam path (`tts.synthesize_hindi`, sent by
`whatsapp._send_voice`, text-only when TTS or ffmpeg is unavailable). **PDF or document sending is
not built and not needed.**

## Statement ("मेरा हिसाब", "पिछले 3 महीने का हिसाब", "statement")

- Intent `payment_statement` (`intent.py`). "पैसा किस स्टेज पर" stays `payment_stage`, "पैसा कब"
  stays `payment_status`.
- `voice_status.statement_reply` / `whatsapp_statement_reply`: the last N months (default 3, at most 6),
  newest claim of each month, one line per month, then one fixed line saying what the ASHA can do next.
- Wording is the existing wording: `STAGE_HI` stage names, the evidence states VERIFIED / REPORTED /
  UNKNOWN, "बैंक से भुगतान की पुष्टि अभी दर्ज नहीं है", the demo badge `डेमो डेटा` (`demo_marker`), and
  for the block's own CSV the `build_reply` lines ("ब्लॉक रिकॉर्ड में भुगतान हो चुका है: ₹N",
  "ANM voucher pending", "MOIC approval pending", "BAM payment pending"; labels now live in
  `status.STAGE_LABELS`).
- Claim lines carry no amount and no date (nothing to invent). SAMPLE_ONLY rates are never shown.
  The only amount is the block CSV's approved amount on a `paid` row, as in the existing reply.
- Only the registry-bound ASHA sees anything. A demo or unbound sender gets `NOT_SHOWN` or the
  registration prompt. Another worker's claims never appear.

### What changed in the shared rules (exactly)

- `factset.FactSet(facts, lines=())`: new optional `lines`, pairs of (line text, FactSet of that line).
- `validator.validate_reply`: when `factset.lines` is set, each line of the reply is validated against
  its own FactSet; a line with no registered facts is validated against an empty FactSet (a fixed line
  passes only if it has no amount, date or status wording). Without `lines` behaviour is unchanged.
  Reason: `FactSet.get` returns the first fact of a name, so one month's `payment_status` could
  otherwise vouch for another month's line.
- `status.STAGE_LABELS` extracted from `whatsapp.build_reply` (same strings).
- `voice_status.payment_stage_reply` is unchanged (still one latest claim, or up to 3 of one period).

### Statement behaviour added after review

- Each line is validated against its own facts. A failing line is dropped and a note says some months
  are not shown; the generic fallback is used only when every line fails.
- The number of months is read from whole words only ("दोबारा" no longer means two).
- Demo claims with no ledger events yet are still badged when the worker's ASHA ID is a demo ID.

## Delay alerts

`notices.delay_alerts` finds open claims of registry-bound ASHAs whose stage age passed the threshold
(`stuck_payments.thresholds_from(settings.stuck_after_days)`, same positions as the stuck view). The
message: "{month} का दावा {N} दिन से रुका है: {who it waits on}।" plus the next-step line, validated.
No date, amount or cause is added.

- Scope: the dashboard route builds alerts only for workers the signed-in officer reaches (the same
  `worker_filters` as the stuck view: state, district, block). Other bound ASHAs are counted as
  `outside_your_scope` and never named. An account with no block, and the shared officer token (it
  names no block), get nothing. Only the local CLI (no officer account) is unscoped.
- On demand only: `python -m asha_shahayak.cli delay-alerts` (preview) and `... delay-alerts --queue`;
  admin route `POST /dashboard/notices/delay-alerts` (preview, `confirm=yes` queues). No background worker.
- Dedupe: `notice_outbox.dedupe_key` is UNIQUE (`delay:<claim>:<waiting on>:<stage start date>`). A new
  stage gives a new alert. No Alembic migration: the outbox is in the legacy SQLite file next to the
  status store.

## Officer CSV notices

Reuses the dashboard status CSV format (`StatusStore.import_csv` parses it). `notices.csv_notices`
turns the rows into one notice per registry-bound ASHA ("आपके {head} ({month}) का भुगतान अब ब्लॉक
रिकॉर्ड में {stage label} चरण पर है।"), validated per line.

- `POST /dashboard/notices/csv/preview`: counts, skipped reasons, a 5-notice sample. Stores nothing.
- `POST /dashboard/notices/csv/queue` with `confirm=yes`: queues; never sends.
- Permission: the existing `DASHBOARD_UPLOAD`. Rows without an ASHA ID, or for an ASHA the registry
  has not bound, produce no notice.
- Scope: a row for an ASHA outside the uploader's state, district or block is skipped as
  `outside_your_scope` (also when no platform worker can prove her scope), and its text never
  appears in the preview sample.
- A `paid` row is the block's own record, typed by an officer. The notice says so: "यह ब्लॉक का अपना
  रिकॉर्ड है, बैंक की पुष्टि नहीं।" It is never bank evidence.

## Sending

`notices.send_pending` sends queued text with `meta.send_text` and then the voice note. It needs a
phone number, and the registry stores only a hash, so a number is never read from storage:

- `python -m asha_shahayak.cli send-notices --phones-csv file.csv` (columns asha_id, phone_number; read
  for that run only), or
- automatically right after a bound ASHA writes to the bot (`WA_REPLY=1`), when her number is known
  and the WhatsApp 24-hour window is open.

Before each send the number given for an ASHA must be the one the registry bound to her
(`AshaRegistry.resolve_sender(number) == asha_id`). A typo or swapped row is counted as
`phone_mismatch`, nothing is sent and the notice stays queued.

Without Meta credentials nothing is sent and the notices stay queued. A failed send is retried up to 3
times. The stored text is hashed at queue time and not sent if it changed.

## Retention

The outbox holds notice text, which can contain an amount. `python -m asha_shahayak.cli purge-notices
--days 90` deletes sent and failed notices older than that; queued notices are never purged. The outbox
stays in the legacy SQLite file (not moved to the platform database in this change: that needs a
migration and a scheduled retention job, which do not exist yet). Nothing runs the purge by itself.

## Limits

- The legacy registry (`asha_registry`) is not linked to platform workers. The link is the ASHA ID,
  through `worker_for_registered_asha_id`, as for the payment-stage reply. Delay alerts need a platform
  worker with that ID; officer CSV notices need only the registry binding.
- Officer notices come from the dashboard status CSV. Payment status imported through the connectors
  file import reaches the ASHA through the statement and delay alerts (ledger), not as a separate notice.
- Preview and queue are JSON routes; there is no dashboard page for them yet.
- Everything is mock-tested. No live Meta, Sarvam or government system was used.
