# Connector developer guide

How to write a connector for a new state system, with a working example. A connector reads from a source and returns normalised events. It never writes to the database, never initiates a payment, and never reports what it was not given.

## Status of each part

| Part | Status |
|---|---|
| Connector interface, operation wrapper, registry, sync engine, example connector with a test | Fully implemented |
| Example connector `example_state_payments_file` | Working with synthetic data and with authorised file imports (a made-up layout, not an official format) |
| A connector for a real government API, SFTP feed or file layout | Waiting for technical documentation and government permission (none exists in this repository) |
| Official sandbox / production | None connected |

## The contract

Subclass `asha_shahayak.connectors.base.Connector` (the adapters here extend `UpAdapter`, which adds
`synchronize` and a pending-status report). Set `name` and `mode` (`MOCK`, `FILE_IMPORT` or `LIVE`).
The fourteen operations the layer calls (`contracts/operations.py::REQUIRED_OPERATIONS`) are
`health_check`, `authenticate`, `fetch_workers`, `fetch_activities`, `fetch_claims`, `fetch_approvals`,
`fetch_payment_batches`, `fetch_payment_status`, `fetch_payment_responses`, `fetch_facility_mappings`,
`validate_incoming_data`, `normalize_response`, `synchronize` and `get_last_sync_status`.

Override only what the source really offers. An operation you do not override returns
`NOT_SUPPORTED` through `execute_operation`. Never return an empty list to mean "unsupported", and never
a success you were not told of. `submit_authorized_records` stays unimplemented: this application
observes payments, it does not make them.

## The example

`asha_shahayak/government_integration/examples/example_state_connector.py` reads a CSV in a made-up
layout (`docs/templates/example_state_payments.csv`) and shows each step:

1. Declare the columns with `CsvSpec` and `Column` parsers (`transports/csv_importer.py`). The whole
   file is validated first. A bad file stores nothing and reports up to twenty problems.
2. Map each row to an `ObservedEvent` with a stable `external_event_id`, the source's own wording in
   `external_status`, amounts in integer paise and the source timestamp.
3. Return a cursor token (here the file checksum) so a repeated file adds nothing.
4. Leave everything else NOT_SUPPORTED.

`tests/test_government_extensibility.py` shows the test pattern: interface compliance, bad-file
rejection, an import through `SyncEngine` that confirms nothing, and a repeat import that is skipped.

## Rules for a real connector

* **Mode honesty.** `MOCK` data is synthetic and never authoritative. `FILE_IMPORT` becomes
  `attested` only through a named officer. `LIVE` needs a connector row in an authorised connected
  status, which needs a recorded authorisation. Until then it may not contact anything.
* **No personal data.** The events carry references, not Aadhaar, phone or account numbers. Anything
  extra in `raw` is stripped by `sanitize.py`, but do not rely on that.
* **Secrets by reference.** Take the secret through `CredentialManager.use_secret`, never from
  configuration text, and never log it.
* **Retry.** Raise the exceptions in `transports/rest_client.py` (`RestTimeout`, `RestServerError`,
  `RestAuthError`, `RestClientError`). Timeouts and server errors retry with exponential backoff.
  Authentication and client errors do not, and never hammer an official system.
* **Pagination.** Return `SyncBatch(events, next_cursor)`. The engine pages up to 100 times per run and
  keeps the cursor between runs.
* **Idempotency.** The same `external_event_id` with the same content is a duplicate. The same id with
  different content goes to the dead-letter queue. Never rewrite history.
* **Official layouts.** Do not guess a field name or status code. If the document is missing, report
  the connector as `DOCUMENTATION_PENDING` and implement nothing against it.

## Registering and testing

Register an adapter factory with `StateConnectorRegistry.register_adapter(state, system, mode, factory)`
(`docs/integration/STATE_ONBOARDING_GUIDE.md`). Put synthetic fixtures under `tests/fixtures/government/` and mark tests
`pytest.mark.govint`. Test against `mock_server` (an in-process transport, invented endpoints) and
never against a real endpoint. Run `.venv/bin/python -m pytest -q -m govint` on SQLite and with
`ASHA_TEST_DATABASE_URL` for PostgreSQL.

## Contracts and API documents

* `docs/schemas/*.schema.json`: canonical contracts (worker, activity, claim, approval, payment,
  reconciliation).
* `docs/openapi.json`: the application's OpenAPI document.
* Regenerate both with `.venv/bin/python tools/export_contracts.py`. A test fails when they are stale.
* `docs/templates/`: CSV templates (the platform's own, not official formats).
* `tests/fixtures/government/`: synthetic datasets.
* `tools/mutation_check.py`: removes each protection in turn and confirms a test notices.
