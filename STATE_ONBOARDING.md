# Onboarding a state

A state is a `StateProfile` (data) plus, if the state has one, an adapter per system and mode. The
payment engine, ledger, tracking, reconciliation and synchronisation never read a state name.

1. Create `asha_shahayak/government_integration/states/<state>.py` with a `StateProfile`. Copy a
   template (`rajasthan.py`, `odisha.py`, `haryana.py`, `uttarakhand.py`, `generic.py`). Each template
   is marked NOT VERIFIED and lists no system, URL, scheme identifier or head code.
2. Fill an entry only from the state's own documents. Mark it `verified` and name the source; keep
   everything else `not_verified` or `sample`. Only verified heads (with scheme codes and a start
   date) are written to `scheme_mappings`.
3. If the state has a file format or API that this project is allowed to use, add an adapter (a
   `Connector` subclass) and register it: `registry.register_adapter(state, system, mode, factory)`.
4. Register the profile in `states/registry.py::default_registry` (or call `register_state` in a test).
5. `registry.persist(db, scope, state)` saves the profile to `state_connector_configurations` and
   creates each system's connector at its honest pending status. It never creates a connected one.
6. An administrator enters base URLs, IP allow-lists, SFTP details and secret references in the
   integration console, from the system owner's approved interface document, and records the written
   authorisation. A connector becomes SANDBOX_CONNECTED or PRODUCTION_CONNECTED only through
   `ConnectorService.transition` with an authorisation and (for production) a passed production test.
   The mock government server (`government_integration/mock_server`) is synthetic and never counts.

Uttar Pradesh is the only state with working adapters (mock and platform-template file import).
Its approval chain (ASHA, ANM, BCPM, MOIC, BAM) comes from a published description, and no scheme
identifier or head code has been verified, so none is recorded.
