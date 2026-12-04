"""Government integration layer: framework, tables, identity mapping and the event ledger."""

import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from pydantic import SecretStr
from cryptography.fernet import Fernet
from sqlalchemy.exc import DBAPIError, IntegrityError

from asha_shahayak.auth.permissions import ROLE_PERMISSIONS, Permission
from asha_shahayak.auth.principal import Principal
from asha_shahayak.connectors.base import Connector, HealthReport, NotSupported
from asha_shahayak.connectors.file_import import FilePaymentStatusConnector
from asha_shahayak.connectors.mock import MockPaymentConnector
from asha_shahayak.db import models
from asha_shahayak.db.enums import (
    ConnectorStatus,
    CredentialKind,
    LedgerEventType,
    Role,
    SourceMode,
    VerificationResult,
)
from asha_shahayak.government_integration.access import StateAccessDenied, StateScope
from asha_shahayak.government_integration.contracts import (
    REQUIRED_OPERATIONS,
    ResultStatus,
    execute_operation,
    missing_operations,
    supported_operations,
    validate_contract,
)
from asha_shahayak.government_integration.core import (
    ConfigError,
    ConnectorRegistry,
    CredentialError,
    CredentialManager,
    CryptoUnavailable,
    RegistryError,
    SecretBox,
    SignatureError,
    evaluate_health,
    idempotency_key,
    load_config,
    payload_hash,
    save_config,
    sign_request,
    verify_request,
)
from asha_shahayak.government_integration.identity import IdentityError, IdentityMappingService
from asha_shahayak.government_integration.ledger import LedgerConflict, LedgerError, LedgerService
from asha_shahayak.government_integration.provenance import record_provenance
from asha_shahayak.government_integration.sanitize import strip_personal_fields
from asha_shahayak.government_integration.service import ConnectorService
from asha_shahayak.government_integration.status import (
    ALLOWED_TRANSITIONS,
    StatusError,
    check_transition,
    may_contact_external,
)
from tests.test_database_foundation import add, make_claim, make_user, make_worker, rejected

pytestmark = pytest.mark.govint

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
UP, BR = StateScope.for_state("UP"), StateScope.for_state("BR")


def with_settings(settings, **values):
    """model_copy does not validate, so wrap the secret fields the way Settings would."""
    return settings.model_copy(
        update={k: SecretStr(v) if k.startswith("integration_") and isinstance(v, str) else v
                for k, v in values.items()}
    )


@pytest.fixture
def cfg(db_settings):
    return with_settings(
        db_settings, integration_encryption_keys=Fernet.generate_key().decode(),
        integration_hash_key="test-hash-key",
    )


@pytest.fixture
def box(cfg):
    return SecretBox(cfg)


def principal(role=Role.STATE_OFFICER, state="UP", user=True):
    return Principal(
        username="u", role=role, permissions=ROLE_PERMISSIONS[role], auth_method="bearer",
        user_id=uuid.uuid4() if user else None, state_code=state,
    )


def make_live_connector(db, scope=UP, code="pfms", **kw):
    return ConnectorService(db, scope).create(code, "PFMS", SourceMode.LIVE, **kw)


class LiveFake(Connector):
    name = "live_fake"
    mode = SourceMode.LIVE

    def health_check(self):
        return HealthReport(True, self.mode, "ok")

    def fetch_workers(self, **options):
        return iter([{"id": 1}])


# --- connector interface -----------------------------------------------------------------
def test_required_operations_are_the_specified_fourteen():
    assert REQUIRED_OPERATIONS == (
        "health_check", "authenticate", "fetch_workers", "fetch_activities", "fetch_claims",
        "fetch_approvals", "fetch_payment_batches", "fetch_payment_status",
        "fetch_payment_responses", "fetch_facility_mappings", "validate_incoming_data",
        "normalize_response", "synchronize", "get_last_sync_status",
    )


@pytest.mark.parametrize("cls", [MockPaymentConnector, FilePaymentStatusConnector, LiveFake])
def test_existing_and_new_connectors_define_every_operation(cls):
    assert missing_operations(cls) == []


def test_unsupported_operations_return_not_supported_never_success():
    connector = MockPaymentConnector()
    for operation in REQUIRED_OPERATIONS:
        result = execute_operation(connector, operation)
        if operation in supported_operations(connector):
            continue
        assert result.status is ResultStatus.NOT_SUPPORTED and not result.ok
        assert result.data is None and result.error_code == NotSupported.code
    assert execute_operation(connector, "fetch_claims").status is ResultStatus.NOT_SUPPORTED
    assert execute_operation(connector, "synchronize").status is ResultStatus.NOT_SUPPORTED
    assert execute_operation(connector, "authenticate").status is ResultStatus.NOT_SUPPORTED
    assert execute_operation(connector, "health_check").ok


def test_a_supported_operation_returns_its_data_and_unknown_operation_is_refused():
    result = execute_operation(LiveFake(), "fetch_workers")
    assert result.ok and result.data == [{"id": 1}]
    assert execute_operation(LiveFake(), "fetch_claims").status is ResultStatus.NOT_SUPPORTED
    with pytest.raises(ValueError):
        execute_operation(LiveFake(), "submit_authorized_records")


def test_canonical_contract_schemas_reject_personal_fields_and_bad_values():
    source = {"state_code": "UP", "source_system": "x", "source_mode": "mock", "external_id": "1"}
    assert validate_contract("claim", {"source": source, "external_claim_ref": "C1", "amount_paise": 100}) == []
    assert validate_contract("worker", {"source": source, "aadhaar_number": "1"})
    assert validate_contract("claim", {"source": source, "external_claim_ref": "C1", "amount_paise": "100"})
    assert validate_contract("claim", {"source": {**source, "source_mode": "prod"}, "external_claim_ref": "C1"})
    assert validate_contract("payment", {})


# --- registry -----------------------------------------------------------------------------
def test_registry_registers_and_refuses_duplicates_and_noncompliant_classes():
    registry = ConnectorRegistry()
    registry.register("up", "mock", MockPaymentConnector)
    assert registry.is_registered("UP", "MOCK") and registry.list("UP") == [("UP", "mock")]
    assert isinstance(registry.create("UP", "mock"), MockPaymentConnector)
    with pytest.raises(RegistryError):
        registry.register("UP", "mock", MockPaymentConnector)
    with pytest.raises(RegistryError):
        registry.register("UP", "bad", dict)  # type: ignore[arg-type]
    with pytest.raises(RegistryError):
        registry.connector_class("BR", "mock")  # another state does not see UP's connector


def test_registry_refuses_a_non_compliant_connector():
    class Broken(Connector):
        name = "broken"
        mode = SourceMode.LIVE

        def health_check(self):
            return HealthReport(True, self.mode, "")

    Broken.fetch_workers = None  # type: ignore[assignment]
    with pytest.raises(RegistryError, match="fetch_workers"):
        ConnectorRegistry().register("UP", "broken", Broken)


def test_live_connector_cannot_be_created_unless_status_allows_contact():
    registry = ConnectorRegistry()
    registry.register("UP", "fake", LiveFake)
    for status in (ConnectorStatus.NOT_CONFIGURED, ConnectorStatus.DOCUMENTATION_PENDING,
                   ConnectorStatus.AUTHORIZATION_PENDING, ConnectorStatus.DISABLED, None):
        with pytest.raises(StatusError):
            registry.create("UP", "fake", status=status)
    assert registry.create("UP", "fake", status=ConnectorStatus.CONFIGURED)


# --- status ------------------------------------------------------------------------------------
def test_nine_statuses_and_which_may_contact_outside():
    assert len(ConnectorStatus) == 9
    assert {s for s in ConnectorStatus if may_contact_external(s)} == {
        ConnectorStatus.CONFIGURED, ConnectorStatus.SANDBOX_CONNECTED,
        ConnectorStatus.PRODUCTION_CONNECTED, ConnectorStatus.SYNC_FAILED, ConnectorStatus.DEGRADED,
    }


def test_production_connected_is_refused_without_authorised_passed_test(db):
    service, user = ConnectorService(db, UP), make_user(db)
    connector = make_live_connector(db)
    for path in (ConnectorStatus.AUTHORIZATION_PENDING, ConnectorStatus.CONFIGURED):
        service.transition(connector, path, reason="step")
    with pytest.raises(StatusError, match="authorisation"):
        service.transition(connector, ConnectorStatus.PRODUCTION_CONNECTED, reason="x")
    service.record_authorization(connector, "MoHFW letter 123", user.id)
    with pytest.raises(StatusError, match="production test"):
        service.transition(connector, ConnectorStatus.PRODUCTION_CONNECTED, reason="x")
    with pytest.raises(StatusError):
        service.record_production_test(connector, passed=True, evidence="")
    service.record_production_test(connector, passed=True, evidence="test run 7")
    service.transition(connector, ConnectorStatus.PRODUCTION_CONNECTED, reason="verified")
    assert connector.status == "production_connected"
    # A failed later test clears the pass, so it cannot be reused after a downgrade.
    service.transition(connector, ConnectorStatus.DEGRADED, reason="errors")
    service.record_production_test(connector, passed=False, evidence="")
    with pytest.raises(StatusError):
        service.transition(connector, ConnectorStatus.PRODUCTION_CONNECTED, reason="again")
    history = [h.new_status for h in db.scalars(sa.select(models.ConnectorStatusHistory).order_by(models.ConnectorStatusHistory.occurred_at))]
    assert history[0] == "not_configured" and "production_connected" in history


def test_mock_and_file_connectors_can_never_be_connected(db):
    user = make_user(db)
    for mode in (SourceMode.MOCK, SourceMode.FILE_IMPORT):
        with pytest.raises(StatusError, match="can never be"):
            check_transition("configured", "production_connected", mode=mode,
                             authorization_reference="x", authorized_by=user.id,
                             production_test_passed=True)
    with pytest.raises(StatusError):
        check_transition("configured", "sandbox_connected", mode="mock",
                         authorization_reference="x", authorized_by=user.id)


def test_status_transition_table_has_no_shortcut_to_connected_from_start():
    for start in (ConnectorStatus.NOT_CONFIGURED, ConnectorStatus.DOCUMENTATION_PENDING,
                  ConnectorStatus.AUTHORIZATION_PENDING, ConnectorStatus.DISABLED):
        assert not ALLOWED_TRANSITIONS[start] & {ConnectorStatus.SANDBOX_CONNECTED,
                                                 ConnectorStatus.PRODUCTION_CONNECTED}


def test_database_refuses_connected_rows_without_authorisation_or_test(db):
    base = dict(state_code="UP", system_name="PFMS", mode="live")
    rejected(db, lambda: add(db, models.IntegrationConnector, connector_code="a",
                             status="production_connected", **base))
    user = make_user(db)
    rejected(db, lambda: add(db, models.IntegrationConnector, connector_code="b",
                             status="production_connected", authorization_reference="L1",
                             authorized_by_user_id=user.id, **base))
    rejected(db, lambda: add(db, models.IntegrationConnector, connector_code="c",
                             status="sandbox_connected", **base))
    rejected(db, lambda: add(db, models.IntegrationConnector, connector_code="d", state_code="UP",
                             system_name="x", mode="mock", status="sandbox_connected",
                             authorization_reference="L", authorized_by_user_id=user.id))
    rejected(db, lambda: add(db, models.IntegrationConnector, connector_code="e",
                             status="unknown", **base))
    add(db, models.IntegrationConnector, connector_code="ok", **base)
    rejected(db, lambda: add(db, models.IntegrationConnector, connector_code="ok", **base))


def test_health_evaluation_recommends_but_does_not_change_status(db):
    service = ConnectorService(db, UP)
    user = make_user(db)
    connector = make_live_connector(db)
    assert evaluate_health(db, UP, connector, now=NOW).data_may_be_stale
    for step in (ConnectorStatus.AUTHORIZATION_PENDING, ConnectorStatus.CONFIGURED):
        service.transition(connector, step, reason="s")
    assert evaluate_health(db, UP, connector, now=NOW).reason == "no sync has run yet"
    for i in range(3):
        add(db, models.ConnectorSyncRun, state_code="UP", connector_id=connector.id,
            operation="sync", status="failed", started_at=NOW - timedelta(hours=i + 1))
    ev = evaluate_health(db, UP, connector, now=NOW)
    assert ev.recommended_status is ConnectorStatus.SYNC_FAILED and connector.status == "configured"
    with pytest.raises(StateAccessDenied):
        evaluate_health(db, BR, connector, now=NOW)


# --- config, credentials, signing, idempotency -------------------------------------------------
def test_config_refuses_secrets_and_keeps_versions(db):
    with pytest.raises(ConfigError):
        save_config(db, UP, "pfms", {"endpoint_ref": "PFMS_URL", "api_key": "abc"})
    with pytest.raises(ConfigError):
        save_config(db, UP, "pfms", {"auth": {"client_secret": "abc"}})
    first = save_config(db, UP, "pfms", {"timeout_s": 10, "client_secret_ref": "ENV_NAME"})
    second = save_config(db, UP, "pfms", {"timeout_s": 20})
    assert (first.version, second.version) == (1, 2) and not first.is_active
    assert load_config(db, UP, "pfms").settings == {"timeout_s": 20}
    assert load_config(db, BR, "pfms") is None
    with pytest.raises(StateAccessDenied):
        save_config(db, UP, "pfms", {"a": 1}, state_code="BR")


def test_credentials_are_encrypted_and_never_returned(db, box, monkeypatch):
    connector = make_live_connector(db)
    manager = CredentialManager(db, box, UP)
    info = manager.store(connector.id, "hmac", CredentialKind.HMAC_SECRET, secret="s3cr3t-value-123")
    assert info.storage == "encrypted" and "s3cr3t" not in repr(info) and info.fingerprint
    stored = db.scalar(sa.select(models.ConnectorCredentialMetadata.encrypted_secret))
    assert b"s3cr3t" not in stored
    assert [repr(i) for i in manager.describe(connector.id)] and not hasattr(manager, "get_secret")
    assert manager.use_secret(connector.id, "hmac", lambda s: s.decode()[:6]) == "s3cr3t"
    # Rotation keeps one row and changes the fingerprint.
    rotated = manager.store(connector.id, "hmac", CredentialKind.HMAC_SECRET, secret="another-secret-456")
    assert rotated.id == info.id and rotated.fingerprint != info.fingerprint
    # Reference only: the secret lives in the environment.
    manager.store(connector.id, "api", CredentialKind.API_KEY, secret_ref="ASHA_TEST_SECRET_X")
    with pytest.raises(CredentialError):
        manager.use_secret(connector.id, "api", lambda s: s)
    monkeypatch.setenv("ASHA_TEST_SECRET_X", "from-env")
    assert manager.use_secret(connector.id, "api", lambda s: s) == b"from-env"
    manager.revoke(connector.id, "api")
    with pytest.raises(CredentialError, match="revoked"):
        manager.use_secret(connector.id, "api", lambda s: s)
    with pytest.raises(CredentialError):
        manager.store(connector.id, "both", CredentialKind.API_KEY, secret="a", secret_ref="b")
    expired = manager.store(connector.id, "old", CredentialKind.API_KEY, secret="zzzz-old",
                            expires_at=NOW)
    with pytest.raises(CredentialError, match="expired"):
        manager.use_secret(connector.id, "old", lambda s: s, now=NOW + timedelta(days=1))
    assert expired.expires_at == NOW


def test_credentials_fail_closed_without_a_key_and_respect_state(db, cfg):
    connector = make_live_connector(db)
    no_key = SecretBox(with_settings(cfg, integration_encryption_keys=""))
    with pytest.raises(CredentialError, match="no integration encryption key"):
        CredentialManager(db, no_key, UP).store(connector.id, "k", CredentialKind.API_KEY, secret="x")
    with pytest.raises(CryptoUnavailable):
        SecretBox(with_settings(cfg, integration_encryption_keys="not-a-key"))
    with pytest.raises(CredentialError, match="connector not found"):
        CredentialManager(db, SecretBox(cfg), BR).describe(connector.id)


def test_key_rotation_still_reads_old_ciphertext(cfg):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    first = SecretBox(with_settings(cfg, integration_encryption_keys=old))
    token = first.encrypt(b"data")
    rotated = SecretBox(with_settings(cfg, integration_encryption_keys=f"{new},{old}"))
    assert rotated.decrypt(token) == b"data"
    with pytest.raises(CryptoUnavailable):
        SecretBox(with_settings(cfg, integration_encryption_keys=new)).decrypt(token)


def test_request_signing_binds_request_and_rejects_replay_window():
    secret = b"k" * 32
    signed = sign_request(secret, "POST", "/v1/x", b'{"a":1}', nonce="n1", now=NOW)
    ok = dict(timestamp=signed.timestamp, nonce="n1", signature=signed.signature, now=NOW)
    verify_request(secret, "POST", "/v1/x", b'{"a":1}', **ok)
    for args in (("POST", "/v1/y", b'{"a":1}'), ("GET", "/v1/x", b'{"a":1}'), ("POST", "/v1/x", b'{"a":2}')):
        with pytest.raises(SignatureError):
            verify_request(secret, *args, **ok)
    with pytest.raises(SignatureError):
        verify_request(b"other", "POST", "/v1/x", b'{"a":1}', **ok)
    with pytest.raises(SignatureError, match="window"):
        verify_request(secret, "POST", "/v1/x", b'{"a":1}', **{**ok, "now": NOW + timedelta(hours=1)})
    with pytest.raises(SignatureError):
        verify_request(secret, "POST", "/v1/x", b"", **{**ok, "timestamp": "abc"})
    assert set(signed.as_headers()) == {"X-Asha-Timestamp", "X-Asha-Nonce", "X-Asha-Signature"}


def test_idempotency_helpers_are_stable_and_state_specific():
    assert payload_hash({"a": 1, "b": 2}) == payload_hash({"b": 2, "a": 1})
    assert payload_hash({"a": 1}) != payload_hash({"a": 2})
    assert idempotency_key("up", "pfms", "x", 1) == idempotency_key("UP", "pfms", "x", 1)
    assert idempotency_key("UP", "pfms", "x") != idempotency_key("BR", "pfms", "x")


def test_sanitize_strips_personal_fields_recursively():
    clean, removed = strip_personal_fields(
        {"claim": "C1", "aadhaar_no": "1", "rows": [{"mobile": "9", "amount": 5}], "bank": {"account_number": "1", "ok": 1}}
    )
    assert clean == {"claim": "C1", "rows": [{"amount": 5}], "bank": {"ok": 1}}
    assert set(removed) == {"aadhaar_no", "rows[].mobile", "bank.account_number"}


# --- state isolation ---------------------------------------------------------------------------
def test_state_scope_from_principal():
    assert StateScope.for_principal(principal(state="up")).state_code == "UP"
    assert StateScope.for_principal(principal(state=None)).state_code is None
    assert not StateScope.for_principal(principal(state=None)).all_states
    assert StateScope.for_principal(principal(Role.ADMIN, state=None)).all_states
    assert not StateScope.for_principal(principal(Role.ADMIN, state=None, user=False)).all_states
    assert StateScope.for_principal(principal(Role.ADMIN, state="UP")).state_code == "UP"


def test_users_without_a_state_see_nothing_and_cannot_write(db):
    make_live_connector(db)
    nobody = StateScope.for_principal(principal(state=None))
    assert ConnectorService(db, nobody).list() == []
    with pytest.raises(StateAccessDenied):
        ConnectorService(db, nobody).create("x", "X", SourceMode.MOCK)
    assert len(ConnectorService(db, StateScope.for_principal(principal(Role.ADMIN, state=None))).list()) == 1


def test_cross_state_reads_and_writes_return_nothing(db, box, cfg):
    connector = make_live_connector(db)
    other = make_live_connector(db, BR)
    assert [c.id for c in ConnectorService(db, UP).list()] == [connector.id]
    assert [c.id for c in ConnectorService(db, BR).list()] == [other.id]
    assert ConnectorService(db, BR).get(connector.id) is None
    with pytest.raises(StateAccessDenied):
        ConnectorService(db, BR).transition(connector, ConnectorStatus.AUTHORIZATION_PENDING, reason="x")
    # Ledger, identity and workers of another state are invisible and not linkable.
    worker, other_worker = make_worker(db), make_worker(db, state_code="BR")
    ledger_up = LedgerService(db, UP, box, cfg)
    event = ledger_up.append(
        event_type=LedgerEventType.STATUS_OBSERVED, external_system="pfms", idempotency_key="k-up",
        actor_identity="sync", source_mode=SourceMode.LIVE, raw_payload={"s": 1}, worker_id=worker.id,
    ).event
    assert LedgerService(db, BR, box, cfg).history(worker_id=worker.id) == []
    assert len(ledger_up.history(worker_id=worker.id)) == 1
    with pytest.raises(StateAccessDenied):
        LedgerService(db, BR, box, cfg).read_raw_payload(event)
    with pytest.raises(LedgerError, match="not in this state"):
        LedgerService(db, BR, box, cfg).append(
            event_type=LedgerEventType.STATUS_OBSERVED, external_system="pfms", idempotency_key="k-x",
            actor_identity="sync", source_mode=SourceMode.LIVE, raw_payload={}, worker_id=worker.id)
    with pytest.raises(LedgerError, match="not in this state"):
        ledger_up.append(
            event_type=LedgerEventType.STATUS_OBSERVED, external_system="pfms", idempotency_key="k-y",
            actor_identity="sync", source_mode=SourceMode.LIVE, raw_payload={}, worker_id=other_worker.id)
    ident_br = IdentityMappingService(db, BR, box)
    with pytest.raises(IdentityError):
        ident_br.propose(source_system="s", valid_from=date(2026, 1, 1), asha_id="A",
                         internal_worker_id=worker.id, government_worker_id="G1")
    ident_up = IdentityMappingService(db, UP, box)
    ident_up.propose(source_system="s", valid_from=date(2026, 1, 1), asha_id="A",
                     internal_worker_id=worker.id, government_worker_id="G1", match_basis="manual")
    assert ident_br.resolve(government_worker_id="G1", on=date(2026, 2, 1)).outcome == "unmapped"
    assert ident_up.resolve(government_worker_id="G1", on=date(2026, 2, 1)).outcome == "resolved"


def test_integration_permissions_are_admin_plus_a_deliberate_officer_grant():
    """Credentials, configuration and identity management stay admin only. Officers hold only the
    read and reconciliation permissions granted in auth/permissions.py (see test_auth)."""
    new = {p for p in Permission if p.value.startswith("integration:")}
    assert new and new <= ROLE_PERMISSIONS[Role.ADMIN]
    admin_only = {
        Permission.INTEGRATION_MANAGE, Permission.INTEGRATION_CREDENTIALS, Permission.LEDGER_WRITE,
        Permission.IDENTITY_VIEW, Permission.IDENTITY_MANAGE,
    }
    for role, perms in ROLE_PERMISSIONS.items():
        if role is not Role.ADMIN:
            assert not (admin_only & perms), role
    # Only the BAM may decide a review item; nobody below admin may run or resolve unless listed.
    resolvers = {r for r, p in ROLE_PERMISSIONS.items() if Permission.RECONCILE_RESOLVE in p}
    assert resolvers == {Role.ADMIN, Role.BAM}


# --- identity mapping --------------------------------------------------------------------------
def test_identity_mapping_duplicate_is_idempotent_and_stores_no_raw_identifiers(db, box):
    service = IdentityMappingService(db, UP, box)
    worker = make_worker(db)
    args = dict(source_system="pfms", valid_from=date(2026, 1, 1), internal_worker_id=worker.id,
                asha_id=worker.asha_id, government_worker_id="G-1",
                external_beneficiary_id="BEN123456789", pfms_beneficiary_code="PF987654321",
                match_basis="asha_id match")
    first = service.propose(**args)
    again = service.propose(**args)
    assert first.created and not again.created and again.mapping.id == first.mapping.id
    row = first.mapping
    assert row.status == "active" and row.beneficiary_masked == "********6789"
    assert row.pfms_code_masked.endswith("4321")
    dump = json.dumps([getattr(row, c.name) for c in row.__table__.columns], default=str)
    assert "BEN123456789" not in dump and "PF987654321" not in dump
    assert row.beneficiary_hash != box.keyed_hash("BEN123456789", "pfms")  # purpose-separated
    # Lookup by every identifier, and by no identifier.
    on = date(2026, 6, 1)
    for kw in ({"government_worker_id": "G-1"}, {"external_beneficiary_id": "BEN123456789"},
               {"pfms_beneficiary_code": "PF987654321"}, {"asha_id": worker.asha_id}):
        assert service.resolve(on=on, **kw).worker_id == worker.id
    assert service.resolve(on=on).outcome == "unmapped"
    assert service.resolve(government_worker_id="G-1", on=date(2025, 12, 31)).outcome == "unmapped"
    assert service.resolve(government_worker_id="NOPE", on=on).outcome == "unmapped"


def test_systems_do_not_share_identifiers(db, box):
    """The same government worker id in two systems is two unrelated identifiers."""
    service = IdentityMappingService(db, UP, box)
    w1, w2 = make_worker(db), make_worker(db)
    kw = dict(valid_from=date(2026, 1, 1), match_basis="m", government_worker_id="G-7")
    a = service.propose(source_system="fams", internal_worker_id=w1.id, **kw)
    b = service.propose(source_system="pfms", internal_worker_id=w2.id, **kw)
    assert a.conflict_with is None and b.conflict_with is None
    assert service.resolve(source_system="fams", government_worker_id="G-7", on=date(2026, 2, 1)).worker_id == w1.id
    assert service.resolve(source_system="pfms", government_worker_id="G-7", on=date(2026, 2, 1)).worker_id == w2.id


def test_conflicting_identity_is_flagged_never_merged_until_a_person_decides(db, box):
    service = IdentityMappingService(db, UP, box)
    w1, w2, officer = make_worker(db), make_worker(db), make_user(db, "state_officer")
    base = dict(source_system="pfms", valid_from=date(2026, 1, 1), match_basis="m",
                pfms_beneficiary_code="PF111122223333")
    first = service.propose(internal_worker_id=w1.id, **base)
    second = service.propose(internal_worker_id=w2.id, **base)
    assert second.conflict_with.id == first.mapping.id
    assert {first.mapping.status, second.mapping.status} == {"conflicted"}
    assert service.resolve(pfms_beneficiary_code="PF111122223333", on=date(2026, 2, 1)).outcome == "ambiguous"
    assert len(service.conflicts()) == 2
    with pytest.raises(IdentityError):
        service.resolve_conflict(first.mapping, second.mapping, user_id=officer.id, reason=" ")
    service.resolve_conflict(first.mapping, second.mapping, user_id=officer.id, reason="checked sanction letter")
    assert (first.mapping.status, second.mapping.status) == ("active", "rejected")
    assert service.resolve(pfms_beneficiary_code="PF111122223333", on=date(2026, 2, 1)).worker_id == w1.id
    with pytest.raises(IdentityError):
        service.resolve_conflict(first.mapping, second.mapping, user_id=officer.id, reason="again")


def test_database_requires_conflict_link_and_valid_dates(db):
    worker = make_worker(db)
    base = dict(state_code="UP", source_system="s", valid_from=date(2026, 1, 1))
    rejected(db, lambda: add(db, models.WorkerIdentityMapping, status="conflicted", asha_id="A", **base))
    rejected(db, lambda: add(db, models.WorkerIdentityMapping, status="active", asha_id="A", **base))
    rejected(db, lambda: add(db, models.WorkerIdentityMapping, asha_id="A", valid_to=date(2025, 1, 1), **base))
    rejected(db, lambda: add(db, models.WorkerIdentityMapping, asha_id="A", status="bogus", **base))
    add(db, models.WorkerIdentityMapping, status="active", internal_worker_id=worker.id, asha_id="A", **base)


def test_worker_transfer_keeps_history_and_resolves_by_date(db, box):
    service = IdentityMappingService(db, UP, box)
    worker = make_worker(db)
    first = service.propose(source_system="pfms", valid_from=date(2026, 1, 1), internal_worker_id=worker.id,
                            government_worker_id="G-9", district_code="D1", block_code="B1", match_basis="m").mapping
    moved = service.transfer(first, effective_on=date(2026, 7, 1), district_code="D2", block_code="B9")
    assert first.status == "superseded" and first.valid_to == date(2026, 6, 30)
    assert moved.transferred_from_id == first.id and moved.block_code == "B9" and moved.government_worker_id == "G-9"
    assert [m.block_code for m in service.history(worker.id)] == ["B1", "B9"]
    assert service.resolve(government_worker_id="G-9", on=date(2026, 3, 1)).mapping_id == first.id
    assert service.resolve(government_worker_id="G-9", on=date(2026, 8, 1)).mapping_id == moved.id
    with pytest.raises(IdentityError):
        service.transfer(first, effective_on=date(2026, 9, 1))  # already superseded
    with pytest.raises(IdentityError):
        service.transfer(moved, effective_on=date(2026, 1, 1))
    with pytest.raises(IdentityError):
        service.propose(source_system="s", valid_from=date(2026, 1, 1))  # no identifier


def test_facility_mapping_table_and_scheme_mapping_constraints(db):
    add(db, models.FacilityIdentityMapping, state_code="UP", facility_code="F1", hfr_id="H1",
        source_system="hfr", valid_from=date(2026, 1, 1), status="active")
    rejected(db, lambda: add(db, models.FacilityIdentityMapping, state_code="UP", source_system="hfr",
                             valid_from=date(2026, 1, 1), status="conflicted"))
    add(db, models.SchemeMapping, state_code="UP", source_system="pfms", scheme_code="NHM",
        external_scheme_code="X1", valid_from=date(2026, 1, 1))
    rejected(db, lambda: add(db, models.SchemeMapping, state_code="UP", source_system="pfms",
                             scheme_code="NHM", external_scheme_code="X1", valid_from=date(2026, 1, 1)))


# --- provenance ---------------------------------------------------------------------------------
def test_provenance_is_recorded_per_field_and_is_append_only(db):
    entity = uuid.uuid4()
    rows = record_provenance(
        db, UP, entity_type="external_claim_record", entity_id=entity,
        fields={"amount_paise": "Amt", "external_status": "Status"}, source_system="pfms",
        source_mode=SourceMode.FILE_IMPORT, imported_by="officer1", source_payload_hash="ab" * 32,
        transformation="rupees to paise",
    )
    assert {r.field_name for r in rows} == {"amount_paise", "external_status"}
    db.commit()
    rejected(db, lambda: setattr(rows[0], "source_field", "forged"), errors=(DBAPIError,))
    rejected(db, lambda: db.delete(rows[0]), errors=(DBAPIError,))
    with pytest.raises(StateAccessDenied):
        record_provenance(db, BR, entity_type="x", entity_id=entity, fields={"a": "b"}, source_system="s",
                          source_mode=SourceMode.MOCK, imported_by="x", state_code="UP")


# --- ledger -------------------------------------------------------------------------------------
def append(ledger, key, **kw):
    fields = dict(event_type=LedgerEventType.PAYMENT_PROCESSING, external_system="pfms",
                  idempotency_key=key, actor_identity="sync:pfms", source_mode=SourceMode.LIVE,
                  raw_payload={"k": key}, external_reference="REF-1", now=NOW)
    fields.update(kw)
    return ledger.append(**fields)


def test_ledger_event_has_the_specified_fields_and_encrypted_payload(db, box, cfg):
    worker = make_worker(db)
    claim = make_claim(db, worker)
    ledger = LedgerService(db, UP, box, cfg)
    result = append(ledger, "k1", worker_id=worker.id, claim_id=claim.id, previous_status="queued",
                    new_status="processing", source_timestamp=NOW - timedelta(hours=2),
                    correlation_id="corr-1", verification_result=VerificationResult.SIGNATURE_VALID,
                    raw_payload={"claim": "C1", "aadhaar_no": "111122223333", "amount": 5})
    e = result.event
    assert result.created and e.state_code == "UP" and e.worker_id == worker.id and e.claim_id == claim.id
    assert (e.external_system, e.external_reference, e.event_type) == ("pfms", "REF-1", "payment_processing")
    assert (e.previous_status, e.new_status, e.correlation_id) == ("queued", "processing", "corr-1")
    assert e.source_timestamp == NOW - timedelta(hours=2) and e.received_at == NOW
    assert e.verification_result == "signature_valid" and e.actor_identity == "sync:pfms"
    assert e.source_payload_hash == payload_hash({"claim": "C1", "aadhaar_no": "111122223333", "amount": 5})
    vault = db.scalar(sa.select(models.IntegrationRawPayload))
    assert b"claim" not in vault.encrypted_payload and vault.retain_until == NOW + timedelta(days=90)
    assert ledger.read_raw_payload(e) == {"claim": "C1", "amount": 5}  # personal field was stripped


def test_ledger_is_idempotent_and_refuses_a_changed_payload_under_same_key(db, box, cfg):
    worker = make_worker(db)
    ledger = LedgerService(db, UP, box, cfg)
    first = append(ledger, "dup", worker_id=worker.id)
    again = append(ledger, "dup", worker_id=worker.id)
    assert first.created and not again.created and again.event.id == first.event.id
    with pytest.raises(LedgerConflict):
        append(ledger, "dup", worker_id=worker.id, raw_payload={"different": 1})
    assert db.scalar(sa.select(sa.func.count()).select_from(models.PaymentEventLedger)) == 1
    assert db.scalar(sa.select(sa.func.count()).select_from(models.IntegrationRawPayload)) == 1


def test_ledger_refuses_update_and_delete_and_history_is_preserved(db, box, cfg):
    worker = make_worker(db)
    ledger = LedgerService(db, UP, box, cfg)
    event = append(ledger, "imm", worker_id=worker.id, new_status="processing").event
    db.commit()
    rejected(db, lambda: setattr(event, "new_status", "success"), errors=(DBAPIError,))
    rejected(db, lambda: db.delete(event), errors=(DBAPIError,))
    for statement in ("UPDATE payment_event_ledger SET new_status = 'x'", "DELETE FROM payment_event_ledger"):
        with pytest.raises(DBAPIError):
            db.execute(sa.text(statement))
        db.rollback()
    assert db.get(models.PaymentEventLedger, event.id).new_status == "processing"


def test_correction_is_a_new_event_and_the_original_stays(db, box, cfg):
    worker = make_worker(db)
    ledger = LedgerService(db, UP, box, cfg)
    wrong = append(ledger, "wrong", worker_id=worker.id, event_type=LedgerEventType.PAYMENT_SUCCESS,
                   new_status="success").event
    fix = ledger.correct(wrong, reason="source resent as failed", idempotency_key="fix1",
                         actor_identity="officer1", raw_payload={"status": "failed"}, new_status="failed")
    correction = fix.event
    assert correction.id != wrong.id and correction.correction_of_event_id == wrong.id
    assert correction.event_type == "correction" and correction.previous_status == "success"
    assert wrong.new_status == "success"
    history = ledger.history(worker_id=worker.id)
    assert [e.id for e in history] == [wrong.id, correction.id]
    assert ledger.corrected_ids(history) == {wrong.id}
    with pytest.raises(LedgerError):
        ledger.correct(wrong, reason="", idempotency_key="f2", actor_identity="o", raw_payload={})
    with pytest.raises(LedgerError):
        ledger.correct(correction, reason="again", idempotency_key="f3", actor_identity="o", raw_payload={})
    # The database ties a correction to its target in both directions.
    rejected(db, lambda: add(db, models.PaymentEventLedger, state_code="UP", worker_id=worker.id,
                             external_system="x", event_type="correction", source_payload_hash="a" * 64,
                             idempotency_key="bad1", actor_identity="a", source_mode="live"))
    rejected(db, lambda: add(db, models.PaymentEventLedger, state_code="UP", worker_id=worker.id,
                             external_system="x", event_type="payment_failed", source_payload_hash="a" * 64,
                             idempotency_key="bad2", actor_identity="a", source_mode="live",
                             correction_of_event_id=wrong.id))


def test_synthetic_events_are_marked_never_verified_and_excluded_on_request(db, box, cfg):
    worker = make_worker(db)
    ledger = LedgerService(db, UP, box, cfg)
    mock = append(ledger, "m1", worker_id=worker.id, source_mode=SourceMode.MOCK,
                  verification_result=VerificationResult.ATTESTED, event_type=LedgerEventType.PAYMENT_SUCCESS).event
    real = append(ledger, "r1", worker_id=worker.id).event
    assert mock.is_synthetic and mock.verification_result == "unverified" and not real.is_synthetic
    assert [e.id for e in ledger.history(worker_id=worker.id, include_synthetic=False)] == [real.id]
    assert len(ledger.history(worker_id=worker.id)) == 2
    with pytest.raises(LedgerError, match="live source"):
        append(ledger, "r2", worker_id=worker.id, source_mode=SourceMode.FILE_IMPORT,
               verification_result=VerificationResult.SIGNATURE_VALID)
    # And the database refuses it even if the service were bypassed.
    common = dict(state_code="UP", worker_id=worker.id, external_system="x", event_type="payment_success",
                  source_payload_hash="a" * 64, actor_identity="a")
    rejected(db, lambda: add(db, models.PaymentEventLedger, idempotency_key="d1", source_mode="mock",
                             is_synthetic=False, **common))
    rejected(db, lambda: add(db, models.PaymentEventLedger, idempotency_key="d2", source_mode="mock",
                             is_synthetic=True, verification_result="attested", **common))


def test_ledger_needs_a_subject_and_a_known_event_type(db, box, cfg):
    ledger = LedgerService(db, UP, box, cfg)
    with pytest.raises(IntegrityError):
        append(ledger, "nosubject", external_reference=None)
        db.flush()
    db.rollback()
    with pytest.raises(ValueError):
        append(ledger, "badtype", event_type="made_up", external_reference="R")


def test_expired_raw_payloads_are_deleted_but_ledger_rows_remain(db, box, cfg):
    worker = make_worker(db)
    ledger = LedgerService(db, UP, box, cfg)
    event = append(ledger, "ret", worker_id=worker.id).event
    assert ledger.purge_expired_payloads(NOW + timedelta(days=1)) == 0
    assert BR is not None and LedgerService(db, BR, box, cfg).purge_expired_payloads(NOW + timedelta(days=365)) == 0
    assert ledger.purge_expired_payloads(NOW + timedelta(days=91)) == 1
    assert ledger.read_raw_payload(event) is None
    assert db.get(models.PaymentEventLedger, event.id).source_payload_hash == payload_hash({"k": "ret"})


def test_ledger_without_a_key_refuses_to_store_payload_in_clear(db, cfg):
    worker = make_worker(db)
    no_key = SecretBox(with_settings(cfg, integration_encryption_keys=""))
    with pytest.raises(CryptoUnavailable):
        append(LedgerService(db, UP, no_key, cfg), "nokey", worker_id=worker.id)


# --- other tables -------------------------------------------------------------------------------
def test_error_log_and_status_history_are_append_only_and_webhook_needs_signature(db):
    connector = make_live_connector(db)
    err = add(db, models.IntegrationErrorLog, state_code="UP", connector_id=connector.id,
              error_code="timeout", message="timed out", severity="error")
    hist = db.scalar(sa.select(models.ConnectorStatusHistory))
    db.commit()
    for row, column in ((err, "message"), (hist, "reason")):
        rejected(db, lambda r=row, c=column: setattr(r, c, "x"), errors=(DBAPIError,))
        rejected(db, lambda r=row: db.delete(r), errors=(DBAPIError,))
    rejected(db, lambda: add(db, models.IntegrationWebhookEvent, state_code="UP", connector_code="pfms",
                             replay_key="r1", signature_valid=False, status="verified", payload_hash="a" * 64))
    add(db, models.IntegrationWebhookEvent, state_code="UP", connector_code="pfms", replay_key="r1",
        signature_valid=True, status="verified", payload_hash="a" * 64)
    rejected(db, lambda: add(db, models.IntegrationWebhookEvent, state_code="UP", connector_code="pfms",
                             replay_key="r1", signature_valid=True, status="verified", payload_hash="a" * 64))
    rejected(db, lambda: add(db, models.IntegrationErrorLog, state_code="UP", error_code="e", message="m", severity="loud"))


def test_external_records_dedupe_by_payload_and_mock_records_are_synthetic(db):
    base = dict(state_code="UP", source_system="pfms", payload_hash="h" * 64, source_mode="live")
    add(db, models.ExternalClaimRecord, external_claim_ref="C1", amount_paise=100, **base)
    rejected(db, lambda: add(db, models.ExternalClaimRecord, external_claim_ref="C1", **base))
    add(db, models.ExternalClaimRecord, external_claim_ref="C1", **{**base, "payload_hash": "i" * 64})
    rejected(db, lambda: add(db, models.ExternalClaimRecord, external_claim_ref="C2", amount_paise=-1, **base))
    rejected(db, lambda: add(db, models.ExternalClaimRecord, external_claim_ref="C3", **{**base, "source_mode": "mock"}))
    add(db, models.ExternalActivityRecord, external_id="A1", **base)
    rejected(db, lambda: add(db, models.ExternalActivityRecord, external_id="A2", **{**base, "source_mode": "mock"}))
    add(db, models.ExternalSystemReference, state_code="UP", system_name="pfms", ref_type="claim",
        external_ref="X", entity_type="claim", entity_id=uuid.uuid4(), source_mode="live")
    rejected(db, lambda: add(db, models.ExternalSystemReference, state_code="UP", system_name="pfms",
                             ref_type="claim", external_ref="X", entity_type="claim", entity_id=uuid.uuid4(),
                             source_mode="live"))
    rejected(db, lambda: add(db, models.ExternalSystemReference, state_code="UP", system_name="pfms",
                             ref_type="claim", external_ref="Y", entity_type="alien", entity_id=uuid.uuid4(),
                             source_mode="live"))


def test_sync_run_cursor_and_reconciliation_tables(db):
    connector = make_live_connector(db)
    claim = make_claim(db)
    add(db, models.ConnectorSyncCursor, state_code="UP", connector_id=connector.id, stream="payments", cursor_value="c1")
    rejected(db, lambda: add(db, models.ConnectorSyncCursor, state_code="UP", connector_id=connector.id, stream="payments"))
    add(db, models.ConnectorSyncRun, state_code="UP", connector_id=connector.id, operation="sync",
        status="success", idempotency_key="run-1", started_at=NOW)
    rejected(db, lambda: add(db, models.ConnectorSyncRun, state_code="UP", connector_id=connector.id,
                             operation="sync", status="success", idempotency_key="run-1"))
    rejected(db, lambda: add(db, models.ConnectorSyncRun, state_code="UP", connector_id=connector.id,
                             operation="sync", status="success", attempt=0))
    add(db, models.PaymentReconciliationRecord, state_code="UP", claim_id=claim.id, status="amount_mismatch",
        expected_amount_paise=1000, observed_amount_paise=900, mismatch_note="short by 100")
    rejected(db, lambda: add(db, models.PaymentReconciliationRecord, state_code="UP", status="matched",
                             observed_amount_paise=-5))
    rejected(db, lambda: add(db, models.PaymentReconciliationRecord, state_code="UP", status="paid"))
