# Integration test report (V3)

Everything here ran against synthetic data. No real government endpoint was contacted, and no
credential for one exists. Numbers are from the final run on branch
`feature/v3-government-integration-layer`.

## Status of each part

| Part | Status |
|---|---|
| Integration test profile (`pytest -m govint`, synthetic fixtures in `tests/fixtures/government/`, in-process mock government server) | Fully implemented |
| Results from the mock server and fixtures | Working with synthetic data. They prove behaviour of this code, not of any government system |
| File-import behaviour (CSV, XML, SFTP with an in-memory fake) | Working with authorised file imports (our own templates) |
| Any test against an official sandbox | Not possible. Waiting for government permission and technical documentation |
| Any test against official production | Not done and never to be done without written authorisation. Production endpoints are never tested |

## Final counts

| Run | Command | Result |
|---|---|---|
| SQLite | `.venv/bin/python -m pytest -q -p no:cacheprovider` | **668 passed, 248 skipped** (V4 branch after the review fixes; 654/235 before them; V3 alone was 587 passed, 186 skipped) |
| PostgreSQL 16 | `/projects/sandbox/.pgtest/run.sh .venv/bin/python -m pytest -q -p no:cacheprovider` | **914 passed, 2 skipped** (V4 branch after the review fixes; 887/2 before them; V3 alone was 771 passed, 2 skipped) |
| Integration profile, SQLite | `.venv/bin/python -m pytest -q -p no:cacheprovider -m govint` | 232 passed, 127 skipped, 414 deselected |
| Migrations | `alembic upgrade head --sql` | Runs 0001 to 0009 (V4 added no migration) |
| Model and migration drift | `test_models_and_migrations_have_not_drifted` | Passes |

The skips on SQLite are the PostgreSQL variants of each database test (they run in the PostgreSQL
row). The 2 skips on PostgreSQL are the audio tests that need `ffmpeg`, which is not installed here.
Before Phase 9 the suite was 554 passed on SQLite and 726 on PostgreSQL. This phase added 19 and 21. The review follow-up added 14 more on SQLite and 24 on PostgreSQL (`tests/test_government_review_fixes.py`, `tests/test_government_sync_fixes.py`).

## The 25 required areas

Each row names a test (`file::name`). A test checks that every name below exists
(`test_the_report_names_only_tests_that_exist`).

| # | Area | Test |
|---|---|---|
| 1 | Connector interface compliance | `tests/test_government_integration.py::test_existing_and_new_connectors_define_every_operation`; `tests/test_government_integration.py::test_unsupported_operations_return_not_supported_never_success`; `tests/test_government_extensibility.py::test_the_example_connector_meets_the_interface_and_says_what_it_cannot_do` |
| 2 | Connector registration | `tests/test_government_integration.py::test_registry_registers_and_refuses_duplicates_and_noncompliant_classes`; `tests/test_government_systems.py::test_up_adapters_come_from_the_registry_and_live_is_honest`; `tests/test_government_systems.py::test_a_new_state_is_onboarded_by_configuration_and_an_adapter_without_touching_core` |
| 3 | Mock API integration | `tests/test_government_sync.py::test_mock_api_integration_pages_by_cursor_and_stores_live_events`; `tests/test_government_systems.py::test_pfms_status_response_and_beneficiary_operations_use_only_masked_data` |
| 4 | SFTP file import | `tests/test_government_sync.py::test_sftp_import_is_cursor_based_and_never_repeats_a_file`; `tests/test_government_sync.py::test_sftp_listing_failure_is_transient` |
| 5 | CSV validation | `tests/test_government_sync.py::test_csv_validation_reports_every_problem_and_returns_nothing_partial`; `tests/test_government_sync.py::test_a_bad_file_import_is_a_failed_run_that_stores_nothing` |
| 6 | XML validation | `tests/test_government_sync.py::test_xml_validation` (includes an entity-expansion attack file) |
| 7 | API timeout | `tests/test_government_sync.py::test_api_timeout_is_retried_with_exponential_backoff_then_raised` |
| 8 | Token expiration | `tests/test_government_sync.py::test_token_expiry_triggers_one_refresh_before_the_call`; `tests/test_government_systems.py::test_an_expired_token_is_renewed_automatically_and_an_early_expiry_is_retried_once` |
| 9 | Authentication failure | `tests/test_government_sync.py::test_authentication_failure_is_never_retried_and_no_token_is_leaked`; `tests/test_government_systems.py::test_wrong_client_credentials_fail_authentication_and_are_not_retried` |
| 10 | Retry logic | `tests/test_government_sync.py::test_server_errors_retry_and_then_succeed`; `tests/test_government_sync.py::test_failed_jobs_retry_with_exponential_backoff_then_die_into_the_dead_letter_queue`; `tests/test_government_sync.py::test_a_client_error_is_not_retried` |
| 11 | Duplicate event | `tests/test_government_review_fixes.py::test_a_repeat_import_does_not_claim_to_have_attested_anything`; `tests/test_government_sync.py::test_the_same_event_delivered_again_in_another_file_is_a_duplicate`; `tests/test_government_sync.py::test_a_replayed_page_adds_no_events`; `tests/test_government_sync.py::test_importing_the_same_file_twice_creates_no_second_event`; `tests/test_government_security.py::test_a_signed_webhook_is_accepted_once_and_a_replay_is_refused` |
| 12 | Duplicate transaction | `tests/test_government_reconciliation.py::test_a_duplicate_response_is_marked_duplicate_and_not_counted_as_a_second_payment`; `tests/test_government_reconciliation.py::test_two_distinct_payments_for_one_claim_are_reviewed_not_summed_into_a_match` |
| 13 | Worker ID mapping | `tests/test_government_integration.py::test_identity_mapping_duplicate_is_idempotent_and_stores_no_raw_identifiers`; `tests/test_government_integration.py::test_worker_transfer_keeps_history_and_resolves_by_date`; `tests/test_government_integration.py::test_systems_do_not_share_identifiers` |
| 14 | Conflicting worker identity | `tests/test_government_integration.py::test_conflicting_identity_is_flagged_never_merged_until_a_person_decides` |
| 15 | Partial payment | `tests/test_government_reconciliation.py::test_partial_payment_goes_to_review_with_the_numbers`; `tests/test_payment_dashboards.py::test_confirmed_payment_failure_partial_and_synthetic_are_distinguished` |
| 16 | Reversed payment | `tests/test_government_review_fixes.py::test_a_failed_returned_or_reversed_item_cannot_be_accepted_only_rejected`; `tests/test_government_reconciliation.py::test_failed_returned_and_reversed_payments_are_queued_never_reconciled`; `tests/test_government_sync.py::test_failed_returned_and_reversed_payments_are_never_paid` |
| 17 | Payment failure | `tests/test_government_reconciliation.py::test_failed_returned_and_reversed_payments_are_queued_never_reconciled`; `tests/test_government_sync.py::test_failed_returned_and_reversed_payments_are_never_paid`; `tests/test_payment_dashboards.py::test_a_negative_stage_is_reported_as_the_source_reported_it` |
| 18 | Reconciliation | `tests/test_government_review_fixes.py::test_a_failed_payment_is_still_the_current_stage_when_a_reconciled_marker_exists`; `tests/test_government_review_fixes.py::test_a_delayed_response_item_cannot_be_accepted`; `tests/test_government_review_fixes.py::test_manual_accept_carries_the_source_verification_and_mismatch_note`; `tests/test_government_reconciliation.py::test_a_certain_match_is_reconciled_automatically_and_recorded_in_the_ledger`; `tests/test_government_reconciliation.py::test_an_uncertain_match_is_never_decided_by_the_engine`; `tests/test_government_reconciliation.py::test_manual_acceptance_needs_a_reason_writes_an_audit_event_and_a_ledger_event` |
| 19 | Unauthorized access | `tests/test_government_reconciliation.py::test_unauthorized_access_to_every_integration_route`; `tests/test_government_sync_fixes.py::test_every_unauthenticated_webhook_refusal_is_the_same_and_leaves_no_row`; `tests/test_government_review_fixes.py::test_an_all_states_admin_must_name_the_state_for_a_connector_code`; `tests/test_government_systems.py::test_only_administrators_reach_the_console`; `tests/test_payment_dashboards.py::test_authentication_and_permissions_guard_the_worker_endpoints`; `tests/test_government_security.py::test_unauthenticated_webhook_refusals_are_identical_and_store_nothing` |
| 20 | State isolation | `tests/test_government_integration.py::test_cross_state_reads_and_writes_return_nothing`; `tests/test_government_reconciliation.py::test_state_isolation_over_the_api`; `tests/test_government_sync.py::test_state_isolation_for_sync_and_timeline`; `tests/test_government_reconciliation.py::test_state_isolation_for_reconciliation_and_review` |
| 21 | Historical event integrity | `tests/test_government_integration.py::test_ledger_refuses_update_and_delete_and_history_is_preserved`; `tests/test_government_integration.py::test_correction_is_a_new_event_and_the_original_stays`; `tests/test_government_sync.py::test_the_ledger_and_event_details_are_append_only_after_sync_and_reconciliation`; `tests/test_government_reconciliation.py::test_reconciliation_leaves_every_ledger_event_and_claim_untouched` |
| 22 | Data freshness | `tests/test_government_sync.py::test_data_freshness_indicators`; `tests/test_government_sync.py::test_a_stale_response_is_flagged_not_presented_as_current`; `tests/test_payment_dashboards.py::test_voice_answer_for_a_stale_report_says_how_old_it_is` |
| 23 | Failed synchronization recovery | `tests/test_government_sync_fixes.py::test_replaying_a_dead_letter_from_an_attested_import_keeps_it_attested`; `tests/test_government_review_fixes.py::test_a_replay_that_hits_a_ledger_conflict_is_a_409_not_a_500`; `tests/test_government_sync_fixes.py::test_a_conflicting_event_in_a_signed_batch_is_quarantined_and_the_rest_is_stored`; `tests/test_government_sync.py::test_failed_synchronisation_recovery`; `tests/test_government_sync.py::test_a_job_whose_worker_died_is_recovered_after_the_lease`; `tests/test_government_sync.py::test_a_dead_letter_can_be_replayed_once_the_cause_is_gone` |
| 24 | Existing WhatsApp regression | `tests/test_whatsapp.py::test_post_valid_bad_and_missing_signature`; `tests/test_whatsapp.py::test_text_message_reaches_intake`; `tests/test_whatsapp.py::test_same_message_id_is_saved_once`; `tests/test_payment_dashboards.py::test_the_hindi_question_is_recognised_without_changing_older_intents`; `tests/test_payment_dashboards.py::test_whatsapp_answers_only_a_registry_bound_worker_from_the_ledger` (the whole of `tests/test_whatsapp.py` also runs in every suite) |
| 25 | Existing Sarvam regression | `tests/test_whatsapp.py::test_sarvam_request_uses_api_key`; `tests/test_whatsapp.py::test_sarvam_api_error_is_raised`; `tests/test_whatsapp.py::test_audio_downloads_media_and_reaches_asr`; `tests/test_whatsapp.py::test_blocked_reply_does_not_invoke_tts`; `tests/test_whatsapp.py::test_asr_failure_sends_retry_message_without_crashing` (and `tests/test_tts.py`, `tests/test_audio.py`). These use mocked Sarvam responses, never the live service |

Other V3 guarantees with tests: approval is not payment and only a verified non-synthetic response
confirms payment (`test_approval_is_not_payment_and_pfms_acceptance_is_not_bank_credit`,
`test_only_a_verified_non_synthetic_success_response_confirms_payment`); production connection needs
authorisation and a passed test (`test_production_connected_is_refused_without_authorised_passed_test`,
`test_database_refuses_connected_rows_without_authorisation_or_test`); mock results can never become a
connection (`test_database_and_status_rules_refuse_a_connected_status_after_a_synthetic_test`);
credentials never returned (`test_credentials_are_encrypted_and_never_returned`); no payment endpoint
exists (`test_no_approval_or_payment_endpoint_is_exposed`); no speech or language service import
(`test_the_integration_package_imports_no_speech_or_language_service`).

## V4 additions (branch `feature/v4-whatsapp-payment-journey`)

Still synthetic and mocked: no government endpoint, no live Meta, no live Sarvam. New test files:
`tests/test_claims_service.py`, `test_demo_story.py`, `test_stuck_payments.py`, `test_statement_notices.py`,
`test_demo_walkthrough.py`. The commands in `docs/project/DEMO_WALKTHROUGH_HI.md` were run on a scratch database and
their Hindi output matched the guide; the web pages were fetched with a real uvicorn and curl (login,
stuck view, CSV preview and queue).

**Review of 2026-12-05 (8 issues, each fixed or answered):** delay alerts and CSV notices are limited to the
officer's own workers and the preview sample no longer shows other blocks (fixed, 3 tests plus a route test); a
send checks the number against the registry binding (fixed); maker-checker now counts recording and building
(fixed; the demo generator uses a separate demo ASHA account so demo data still builds); the demo badge covers a
demo-ASHA claim with no ledger events (fixed, tested in alerts, statement and stuck view); the outbox stays in
the status SQLite file, with a purge command added as the review allowed (not moved: a migration and a
retention job are a larger change, listed as a limit); a `paid` CSV notice now says it is the block's record and
not bank confirmation, and remains an officer-asserted VERIFIED block fact (changed wording, not excluded); month
words match whole words only and a failing statement line is dropped alone (fixed, tested).

**What V4 did not verify:** live Meta and Sarvam (mock only); any real WhatsApp delivery; a PDF (not built);
a background scheduler (not built); any government system; a rejection reason (not stored); a registry to
platform worker link beyond the ASHA ID; phone numbers (never stored); browser rendering of the new pages.

## Mutation check

V4 added 14 mutants, and the review fixes added 8 more (57 in total, all caught in the final run of `/projects/sandbox/.pgtest/mutate.py`). The 8 are: delay alerts and CSV notices ignoring the officer's block, a send without the registry number check, the maker of a claim deciding it, a demo claim with no events losing the badge, number words matching inside other words, one bad statement line blanking the reply, and purge deleting queued notices. The first 14:
any role acting at any claim stage; a stage skipped; an amount raised; a paid-looking status written by the
BAM step; the claim view reporting a payment as confirmed; mock ledger events no longer forced to
unverified; a demo response shown as a confirmed payment; statement lines not validated one by one; the
statement showing another worker's claims; the statement answering a sender with no worker; the stuck view
ignoring the officer's area or failing open without a block; a CSV notice sent to an unbound ASHA; a demo
ASHA's notice losing the badge. The webhook replay mutant used to survive because replay has two layers
(an explicit check and a unique key). It now removes both.


`tools/mutation_check.py` removes one protection at a time and runs the tests that should notice. With
the older security mutants from `/projects/sandbox/.pgtest/mutate.py` (not in the repository), **36 of 36
mutants were caught** in the final run. The first run of the new set found two gaps (secret keys no
longer stripped from payloads, and the webhook `enabled` flag), and tests were added; both are now
caught. The 23 V3 mutants:

* ledger append-only trigger removed
* state scope no longer filters reads; another state's record may be written
* PRODUCTION_CONNECTED without a passed production test; connected status without authorisation; a mock
  connector marked connected
* secrets and tokens no longer stripped from stored payloads; credential metadata returns the
  ciphertext
* webhook signature not compared; timestamp freshness skipped; replay not detected; accepted by a
  connector that is disabled or not connected (two mutants)
* reconciliation auto-matches without a strong identifier, an unverified source, a partial payment, or a
  synthetic event
* an unverified success shown as confirmed payment; mock events treated as real evidence; the same
  idempotency key with a different payload accepted
* rate limiter lets every call through; retention deletes the wrong payloads

A caught mutant shows a test notices the change. It does not prove the tests are complete.

## Smoke test

`/projects/sandbox/.pgtest/smoke.sh` boots uvicorn and probes it with curl. It now includes the V3
routes: anonymous console access (401), admin console and connector list (200), MOIC officer on the
console (403), an unsigned and a badly signed webhook (401 each), a burst of webhook calls that reaches
429 under a limit of 6 a minute, and `/openapi.json` (200). All probes gave the expected codes. The
script is outside the repository.

## Performance (one run, one machine, not a benchmark)

`tools/perf_ledger.py` bulk-imports synthetic events through the real `EventStore` (encryption,
hashing, ledger and detail rows, triggers) for 500 claims, then times queries for one claim with 20
events.

| Database | 10,000 events imported | Throughput | `claim_events` median / p95 | `build_timeline` median / p95 |
|---|---|---|---|---|
| SQLite (file) | 15.6 s | 640 events/s | 2.6 ms / 3.2 ms | 2.8 ms / 3.0 ms |
| PostgreSQL 16 (local, `fsync=off`) | 32.4 s | 309 events/s | 2.1 ms / 2.8 ms | 2.3 ms / 2.6 ms |

Import is slower on PostgreSQL here because each event is several round trips through the driver and
triggers. Timeline queries are fast at this size on both. Not measured: concurrent users, a database
with millions of rows, and officer dashboard aggregates over a large state.

## What was not tested

* Any real government endpoint, sandbox or production. None was contacted. Every PFMS, FAMS, eKavach,
  HFR and NPCI API shape is unverified, so a real response format may differ from every test here.
* A real SFTP server (an in-memory fake was used) and real TLS or IP allow-list behaviour.
* A real webhook sender. Signatures were tested with this project's own signing code.
* Multi-process or multi-replica behaviour, including the in-process rate limiter, and the
  database-backed job queue under concurrent workers.
* The Docker image and compose file: no Docker daemon was available, so neither was built or run.
* Live Sarvam and Meta services (mocked), and the 2 audio tests that need `ffmpeg`.
* The GitHub Actions workflow, browser rendering of the new pages beyond HTTP tests, accessibility.
* Load beyond the timing run above, backup and restore, and key rotation on a populated database.
* Penetration testing and any independent security review.
