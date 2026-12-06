# Onboarding a state

This guide replaces the shorter `STATE_ONBOARDING.md`. It covers what a new state or partner needs
to do, what the platform already provides, and what only the state can supply.

A state is a `StateProfile` (data) plus, if the state has one, an adapter per system and mode. The
payment engine, ledger, tracking, reconciliation and synchronisation never read a state name. Every
integration table carries `state_code`, and a user sees only their own state
(`government_integration/access.py`).

## Status of each part

| Part | Status |
|---|---|
| State profile, registry, persistence of a profile into connector rows | Fully implemented |
| State isolation, per-state connector configuration and matching rules (the retention period is one setting for all states) | Fully implemented |
| Uttar Pradesh adapters (mock and the platform's own CSV template) | Working with synthetic data; working with authorised file imports (our template only) |
| Templates for Rajasthan, Odisha, Haryana, Uttarakhand and a generic state | Fully implemented as empty, honest templates. Every entry is `not_verified` and lists no system, URL, scheme identifier or head code |
| Mock government server for developing an adapter | Working with synthetic data |
| Any official sandbox | None connected. Waiting for government permission and technical documentation |
| Any official production system | None connected. Waiting for government permission and technical documentation |
| Official file formats, scheme identifiers, incentive head codes for any state | Waiting for technical documentation from the state |

## Steps

1. **Collect what only the state can give.** Written authorisation for read-only status access, the
   interface document of each system (API, SFTP or file layout), the official scheme and head codes,
   the approval hierarchy, test credentials for a sandbox. Do not start an adapter without the
   document. The research for UP found that several systems publish nothing public
   (`docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md`).
2. **Create the profile.** Add `asha_shahayak/government_integration/states/<state>.py` with a
   `StateProfile`. Copy a template (`rajasthan.py`, `odisha.py`, `haryana.py`, `uttarakhand.py`,
   `generic.py`).
3. **Fill an entry only from the state's own documents.** Mark it `verified` and name the source;
   keep everything else `not_verified` or `sample`. A verified entry without a source is refused,
   and only verified heads (with scheme codes and a start date) are written to `scheme_mappings`.
4. **Write the adapter if the state has an interface this project may use.** A `Connector`
   subclass; see `docs/integration/CONNECTOR_DEVELOPER_GUIDE.md`. Register it with
   `registry.register_adapter(state, system, mode, factory)`.
5. **Register the profile** in `states/registry.py::default_registry` (or call `register_state` in a
   test).
6. **Persist it.** `registry.persist(db, scope, state)` saves the profile to
   `state_connector_configurations` and creates each system's connector at its honest pending status.
   It never creates a connected one.
7. **Create the state's users.** Give each officer the `state_code` of the state (and district or
   block where the role needs it). A user with no state sees nothing.
8. **Configure in the console.** An administrator enters base URLs, IP allow-lists, SFTP details and
   secret references (names, never values) in the integration console
   (`/dashboard/integration`, `/api/v1/integration/console/*`), from the system owner's approved
   interface document, and records the written authorisation. Secrets are stored encrypted or as an
   environment reference, and no endpoint returns one.
9. **Test against the owner's sandbox, then production.** A connector becomes `SANDBOX_CONNECTED` or
   `PRODUCTION_CONNECTED` only through `ConnectorService.transition` with an authorisation reference
   and the recording user, and for production a recorded, passed, authorised production test. The
   database refuses a connected row without these. The mock government server is synthetic and never
   counts.
10. **Run the state's synthetic regression.** Add a fixture directory of invented responses in the
    state's layout and tests under the `govint` marker. Run
    `pytest -m govint` on SQLite and PostgreSQL.
11. **Review the dashboards.** The worker and officer views show real and synthetic data apart, and a
    stage with no evidence as "not available". Check that the state's stage names map to the eleven
    stages (`tracking/stages.py`) without inventing evidence for a stage the system does not report.

## What a state does not need to change

The ledger, reconciliation engine, synchronisation engine, dead-letter queue, dashboards, voice
status and permission matrix are state-neutral. Per-state differences live in the profile, the
adapter, the matching rules (`save_config` for connector code `reconciliation`) and the
configuration rows.

## Uttar Pradesh today

UP is the only state with working adapters (mock and platform-template file import). Its approval
chain (ASHA, ANM, BCPM, MOIC, BAM) comes from a published description by a technical partner (IHAT),
not a government document, and no scheme identifier or head code has been verified, so none is
recorded. See `docs/integration/UP_PAYMENT_INTEGRATION.md`.
