"""FAMS, PFMS, eKavach, HFR and NPCI preparation, the mock government server, state profiles and
the integration console (marker `govint`). Nothing here contacts a real system: the only server is
the in-repo mock, and its answers are synthetic."""

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.config import get_settings
from asha_shahayak.connectors.base import LiveModeUnavailable
from asha_shahayak.db import models
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import ConnectorStatus, Role, SourceMode, SyncJobStatus
from asha_shahayak.government_integration.access import StateScope
from asha_shahayak.government_integration.adapters.government_systems import (
    ADAPTERS, SYSTEM_SPECS, EkavachAdapter, FamsAdapter, HfrAdapter, NpciStatusAdapter, PfmsAdapter,
    ResultStatus, seed_government_system_rows, validate_connector_settings,
)
from asha_shahayak.government_integration.console import SYNTHETIC_PREFIX, ConsoleService
from asha_shahayak.government_integration.console_routes import http_transport
from asha_shahayak.government_integration.contracts.operations import REQUIRED_OPERATIONS, execute_operation
from asha_shahayak.government_integration.core.integration_config import save_config
from asha_shahayak.government_integration.mock_server import MOCK_BASE_URL, MockGovernmentState, MockServerTransport
from asha_shahayak.government_integration.mock_server.app import CLIENT_ID, CLIENT_SECRET
from asha_shahayak.government_integration.service import ConnectorService
from asha_shahayak.government_integration.states import (
    SAMPLE, VERIFIED, IncentiveHeadEntry, ProfileError, StateConnectorRegistry, StateProfile,
    StateRegistryError, SystemEntry, default_registry,
)
from asha_shahayak.government_integration.status import StatusError
from asha_shahayak.government_integration.transports.rest_client import HttpResponse
from tests.conftest import TEST_PASSWORD, make_settings
from tests.test_database_foundation import make_user
from tests.test_government_integration import UP, box, cfg, with_settings  # noqa: F401  (fixtures)

pytestmark = pytest.mark.govint

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
SECRETS = {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}
SETTINGS = {
    "environment": "sandbox",
    "environments": {
        "sandbox": {
            "base_url": MOCK_BASE_URL, "auth_endpoint": "/oauth/token",
            "client_id_ref": "PFMS_SANDBOX_CLIENT_ID", "client_secret_ref": "PFMS_SANDBOX_CLIENT_SECRET",
            "ip_whitelist": ["203.0.113.10", "198.51.100.0/24"],
            "endpoints": {
                "submission_status": {"method": "GET", "path": "/api/submissions/{reference}", "purpose": "read"},
                "payment_response": {"method": "GET", "path": "/api/payment-responses/{reference}", "purpose": "read"},
                "beneficiary_validation": {"method": "POST", "path": "/api/beneficiary-validation", "purpose": "read"},
            },
        },
        "production": {"base_url": "https://pfms-production.example.invalid", "client_id_ref": "PFMS_PROD_CLIENT_ID",
                       "client_secret_ref": "PFMS_PROD_CLIENT_SECRET"},
    },
}


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def pfms(*, status=ConnectorStatus.CONFIGURED, settings=SETTINGS, state=None, **kw):
    state = state or MockGovernmentState()
    clock = kw.pop("clock", None) or Clock()
    state.now = clock
    transport = MockServerTransport(state)
    adapter = PfmsAdapter(settings, status=status, transport=transport, secret_provider=SECRETS.__getitem__,
                          clock=clock, **kw)
    return adapter, transport, state, clock


# --- configuration validation ----------------------------------------------------------------------
def test_a_good_configuration_validates_and_sandbox_and_production_are_separate_sections():
    assert validate_connector_settings(SETTINGS) == []
    assert validate_connector_settings({}) == []


@pytest.mark.parametrize("change,fragment", [
    ({"environments": {"sandbox": {"base_url": "http://plain.example"}}}, "https"),
    ({"environments": {"sandbox": {"base_url": "https://user:pw@host.example"}}}, "credentials"),
    ({"environments": {"sandbox": {"client_secret_ref": "hunter2 with spaces"}}}, "NAME of a stored secret"),
    ({"environments": {"sandbox": {"ip_whitelist": ["not-an-ip"]}}}, "ip_whitelist"),
    ({"environments": {"sandbox": {"sftp": {"host": "h", "port": 70000}}}}, "sftp.port"),
    ({"environments": {"sandbox": {"sftp": {"host": "h", "remote_dir": "/a/../b"}}}}, "remote_dir"),
    ({"environments": {"sandbox": {"endpoints": {"pay": {"path": "/x", "purpose": "write"}}}}}, "purpose"),
    ({"environments": {"sandbox": {"endpoints": {"x": {"path": "https://evil.example/x", "purpose": "read"}}}}}, "path"),
    ({"environments": {"staging": {}}}, "unknown environment"),
    ({"environment": "live"}, "environment"),
    ({"payment_initiation": True}, "does not initiate"),
    ({"poll_interval_minutes": 1}, "poll_interval_minutes"),
    ({"api_key": "abc"}, "looks like a secret"),
])
def test_bad_configuration_is_refused_with_a_reason(change, fragment):
    problems = validate_connector_settings({**SETTINGS, **change})
    assert any(fragment in p for p in problems), problems


def test_sandbox_and_production_may_not_share_a_url_or_a_secret_name():
    shared = {"environments": {"sandbox": {"base_url": "https://a.example", "client_secret_ref": "S"},
                               "production": {"base_url": "https://a.example", "client_secret_ref": "S"}}}
    problems = validate_connector_settings(shared)
    assert any("different base URLs" in p for p in problems) and any("client_secret_ref" in p for p in problems)


# --- the five adapters: honest pending status ------------------------------------------------------
@pytest.mark.parametrize("system", list(ADAPTERS))
def test_every_system_reports_documentation_pending_and_supports_nothing_undocumented(system):
    adapter = ADAPTERS[system]()
    assert SYSTEM_SPECS[system].status is ConnectorStatus.DOCUMENTATION_PENDING
    assert adapter.mode is SourceMode.LIVE
    health = adapter.health_check()
    assert not health.ok and "documentation_pending" in health.detail
    assert adapter.get_last_sync_status()["live_status"] == "documentation_pending"
    with pytest.raises(LiveModeUnavailable):
        adapter.authenticate()
    for operation in REQUIRED_OPERATIONS:
        if operation in ("health_check", "authenticate", "get_last_sync_status"):
            continue
        result = execute_operation(adapter, operation)
        assert result.status.value == "NOT_SUPPORTED", (system, operation)


def test_the_other_four_adapters_validate_configuration_only():
    for cls in (FamsAdapter, EkavachAdapter, HfrAdapter, NpciStatusAdapter):
        bad = cls({"environments": {"sandbox": {"base_url": "http://x"}}}, status=ConnectorStatus.CONFIGURED)
        assert not bad.health_check().ok and "invalid configuration" in bad.health_check().detail
        good = cls(SETTINGS, status=ConnectorStatus.CONFIGURED)
        assert good.health_check().ok  # configuration only; nothing was contacted
        with pytest.raises(LiveModeUnavailable):
            good.authenticate()


# --- PFMS against the mock server ------------------------------------------------------------------
def test_pfms_gets_a_token_without_returning_it_and_marks_everything_synthetic():
    adapter, transport, state, _ = pfms()
    result = adapter.get_access_token()
    assert result.ok and result.synthetic and not result.proves_connection
    assert set(result.data) == {"obtained", "expires_at"} and "Bearer" not in repr(result)
    assert state.token_requests == 1
    adapter.get_access_token()
    assert state.token_requests == 1  # the held token is reused
    refreshed = adapter.refresh_token()
    assert refreshed.ok and state.token_requests == 2


def test_an_expired_token_is_renewed_automatically_and_an_early_expiry_is_retried_once():
    adapter, _, state, clock = pfms()
    state.token_ttl_seconds = 60
    assert adapter.check_submission_status("SYN-SUB-001").ok
    clock.now += timedelta(seconds=120)
    assert adapter.check_submission_status("SYN-SUB-001").ok
    assert state.token_requests == 2
    # The server forgets every token before it expires on the client's clock.
    state.tokens.clear()
    assert adapter.check_submission_status("SYN-SUB-001").ok
    assert state.token_requests == 3


def test_pfms_status_response_and_beneficiary_operations_use_only_masked_data():
    adapter, _, _, _ = pfms()
    status = adapter.check_submission_status("SYN-SUB-002")
    assert status.ok and status.data["status"] == "REJECTED" and status.data["reason_code"] == "SYN-E01"
    response = adapter.fetch_payment_response("SYN-PAY-001")
    assert response.ok and response.synthetic
    assert response.data["masked_account"] == "XXXXXX4321" and response.data["amount_paise"] == 150000
    assert "account_number" not in response.data and "000011112222" not in repr(response)
    check = adapter.fetch_beneficiary_validation(["SYN-BEN-001", "SYN-BEN-002", "SYN-BEN-009"])
    assert [r["status"] for r in check.data["results"]] == ["VALID", "INVALID", "NOT_FOUND"]
    missing = adapter.check_submission_status("NO-SUCH")
    assert missing.status is ResultStatus.FAILED and missing.error_code == "request_rejected"


def test_beneficiary_validation_refuses_aadhaar_or_account_numbers():
    adapter, transport, _, _ = pfms()
    for bad in ("123456789012", "000011112222"):
        result = adapter.fetch_beneficiary_validation([bad])
        assert result.status is ResultStatus.FAILED and result.error_code == "bad_request"
    assert transport.requests == []


def test_payment_upload_is_never_supported_and_free_form_requests_are_refused():
    adapter, transport, _, _ = pfms()
    assert adapter.upload_payment_file(b"file").status is ResultStatus.NOT_SUPPORTED
    for name in ("https://evil.example/x", "../x", "not an endpoint"):
        assert adapter.submit_authorized_request(name).error_code == "bad_request"
    assert adapter.submit_authorized_request("unconfigured_one").status is ResultStatus.DOCUMENTATION_PENDING
    assert adapter.submit_authorized_request("submission_status", params={"reference": "SYN-SUB-001"}).ok
    assert adapter.submit_authorized_request("submission_status").error_code == "bad_request"
    assert all(path != "/oauth/token" or method == "POST" for method, path in transport.requests)


def test_failures_are_reported_as_results_and_retried_with_backoff():
    delays = []
    adapter, _, state, _ = pfms(max_retries=2, sleep=delays.append)
    state.mode = "error"
    result = adapter.get_access_token()
    assert result.status is ResultStatus.FAILED and result.error_code == "authentication_failed"
    state.mode = "ok"
    assert adapter.get_access_token().ok
    state.mode = "error"
    failed = adapter.check_submission_status("SYN-SUB-001")
    assert failed.status is ResultStatus.FAILED and failed.error_code == "unavailable" and len(delays) == 2
    state.mode = "timeout"
    timeout = adapter.check_submission_status("SYN-SUB-001")
    assert timeout.error_code == "unavailable" and "in time" in timeout.message
    state.mode = "unauthorized"
    assert adapter.check_submission_status("SYN-SUB-001").error_code == "authentication_failed"
    state.mode = "rate_limited"
    assert adapter.check_submission_status("SYN-SUB-001").error_code == "unavailable"


def test_wrong_client_credentials_fail_authentication_and_are_not_retried():
    state = MockGovernmentState()
    adapter = PfmsAdapter(SETTINGS, status=ConnectorStatus.CONFIGURED, transport=MockServerTransport(state),
                          secret_provider=lambda name: "wrong")
    result = adapter.get_access_token()
    assert result.error_code == "authentication_failed" and state.token_requests == 1


@pytest.mark.parametrize("status", [ConnectorStatus.NOT_CONFIGURED, ConnectorStatus.DOCUMENTATION_PENDING,
                                    ConnectorStatus.AUTHORIZATION_PENDING, ConnectorStatus.DISABLED])
def test_a_connector_that_may_not_contact_the_outside_makes_no_request(status):
    adapter, transport, _, _ = pfms(status=status)
    for result in (adapter.get_access_token(), adapter.check_submission_status("SYN-SUB-001"),
                   adapter.fetch_payment_response("SYN-PAY-001")):
        assert not result.ok and result.status.name == status.name
    assert transport.requests == []


def test_missing_configuration_gives_documentation_pending_not_a_guess():
    no_endpoints = {"environment": "sandbox", "environments": {"sandbox": {"base_url": MOCK_BASE_URL}}}
    adapter, transport, _, _ = pfms(settings=no_endpoints)
    assert adapter.get_access_token().status is ResultStatus.DOCUMENTATION_PENDING
    assert adapter.check_submission_status("X").status is ResultStatus.DOCUMENTATION_PENDING
    no_url = {"environment": "production", "environments": SETTINGS["environments"]}
    adapter, transport, _, _ = pfms(settings={"environment": "production", "environments": {"production": {}}})
    assert adapter.get_access_token().status is ResultStatus.NOT_CONFIGURED
    invalid = pfms(settings={**SETTINGS, "payment_initiation": True})[0]
    assert invalid.get_access_token().error_code == "invalid_configuration"
    assert transport.requests == [] and no_url


def test_the_mock_transport_only_serves_its_own_host():
    with pytest.raises(ValueError):
        MockServerTransport().send("GET", "https://real-government.example/x", {}, None, 1.0)


def test_reconcile_transactions_is_a_local_comparison():
    adapter = PfmsAdapter()
    result = adapter.reconcile_transactions(
        [{"reference": "A", "amount_paise": 100}, {"reference": "B", "amount_paise": 200},
         {"reference": "C", "amount_paise": 300}],
        [{"reference": "A", "amount_paise": 100}, {"reference": "B", "amount_paise": 250},
         {"reference": "Z", "amount_paise": 1}])
    assert result.ok and result.data == {
        "matched": ["A"], "mismatched": [{"reference": "B", "expected_paise": 200, "observed_paise": 250}],
        "missing_in_response": ["C"], "unexpected_in_response": ["Z"]}


def test_pfms_in_the_generic_connector_contract_is_documented_not_pretended():
    adapter, _, _, _ = pfms()
    assert execute_operation(adapter, "fetch_payment_responses").status.value == "NOT_SUPPORTED"
    adapter.authenticate()
    pending = PfmsAdapter(SETTINGS)
    with pytest.raises(LiveModeUnavailable):
        pending.authenticate()


# --- a mock answer never makes a connector connected ------------------------------------------------
def test_database_and_status_rules_refuse_a_connected_status_after_a_synthetic_test(db):
    service = ConnectorService(db, UP)
    [row] = seed_government_system_rows(service, "UP", ("pfms",))
    assert row.status == "documentation_pending" and row.mode == "live"
    service.transition(row, ConnectorStatus.AUTHORIZATION_PENDING, reason="requested access")
    service.transition(row, ConnectorStatus.CONFIGURED, reason="settings saved")
    adapter, _, _, _ = pfms()
    assert adapter.get_access_token().synthetic
    with pytest.raises(StatusError):
        service.transition(row, ConnectorStatus.SANDBOX_CONNECTED, reason="mock answered")
    with pytest.raises(StatusError):
        service.transition(row, ConnectorStatus.PRODUCTION_CONNECTED, reason="mock answered")
    assert row.status == "configured"
    assert seed_government_system_rows(service, "UP", ("pfms",)) == []  # idempotent


# --- state profiles and the registry ----------------------------------------------------------------
def test_up_is_partly_verified_with_no_invented_scheme_identifiers():
    registry = default_registry()
    up = registry.profile("UP")
    assert up.approval_hierarchy == ("ASHA", "ANM", "BCPM", "MOIC", "BAM")
    assert not up.verified and "NOT verified" in up.notice
    assert up.incentive_heads and all(h.verification == SAMPLE for h in up.incentive_heads)
    assert all(h.scheme_code is None and h.external_scheme_code is None for h in up.incentive_heads)
    by_code = {s.code: s for s in up.government_systems}
    assert by_code["pfms"].verification == VERIFIED and by_code["pfms"].source
    assert by_code["fams"].verification == "not_verified" and by_code["ekavach"].verification == "not_verified"
    assert set(up.settings()) >= {
        "government_systems", "payment_application", "approval_hierarchy", "incentive_heads", "data_formats",
        "external_connector_types", "authentication_method", "payment_status_mappings", "regional_languages",
        "reporting_rules", "retention_policy"}
    assert "http" not in repr(up.settings())


def test_other_states_are_templates_marked_not_verified_with_no_systems_or_urls():
    registry = default_registry()
    assert registry.states() == ["GEN", "HR", "OD", "RJ", "UK", "UP"]
    for code in ("RJ", "OD", "HR", "UK", "GEN"):
        profile = registry.profile(code)
        assert not profile.verified and "NOT VERIFIED" in profile.notice
        assert profile.government_systems == () and profile.incentive_heads == ()
        assert "http" not in repr(profile.settings())
        with pytest.raises(StateRegistryError):
            registry.adapter(code, "bank_response", SourceMode.FILE_IMPORT)
        assert registry.adapter(code, "pfms", SourceMode.LIVE).health_check().ok is False


def test_up_adapters_come_from_the_registry_and_live_is_honest():
    registry = default_registry()
    assert registry.adapter("UP", "bank_response", SourceMode.MOCK).mode is SourceMode.MOCK
    assert registry.adapter("UP", "pfms", SourceMode.LIVE).get_last_sync_status()["live_status"] == "documentation_pending"
    with pytest.raises(StateRegistryError):
        registry.adapter("UP", "asha_incentive_app", SourceMode.LIVE)
    with pytest.raises(StateRegistryError):
        registry.profile("ZZ")


def test_persisting_up_stores_config_connectors_and_no_scheme_mapping_from_samples(db):
    registry = default_registry()
    scope = StateScope.for_state("UP")
    first = registry.persist(db, scope, "UP")
    assert first["config_version"] == 1 and first["scheme_mappings_added"] == 0
    assert set(first["connectors_created"]) == {s.code for s in registry.profile("UP").government_systems}
    second = registry.persist(db, scope, "UP")
    assert second["config_version"] == 2 and second["connectors_created"] == []
    rows = {c.connector_code: c for c in ConnectorService(db, scope).list()}
    assert rows["pfms"].status == "documentation_pending" and rows["bank_response"].status == "authorization_pending"
    assert all(c.mode == "live" for c in rows.values())
    assert db.scalar(sa.select(sa.func.count()).select_from(models.SchemeMapping)) == 0
    with pytest.raises(Exception):
        registry.persist(db, StateScope.for_state("BR"), "UP")  # a scope cannot write another state


def test_a_new_state_is_onboarded_by_configuration_and_an_adapter_without_touching_core(db):
    """A fictional state 'ZZ'. Only a profile and one adapter factory are supplied."""
    from asha_shahayak.connectors.base import HealthReport
    from asha_shahayak.government_integration.adapters.base import SyncBatch, UpAdapter

    class ZzPortalFileAdapter(UpAdapter):
        name = "zz_portal_file"
        mode = SourceMode.FILE_IMPORT
        system = "zz_portal"

        def health_check(self):
            return HealthReport(True, self.mode, "ok")

        def synchronize(self, **kw):
            return SyncBatch(events=[], next_cursor=None, source_description="zz")

    zz = StateProfile(
        state_code="ZZ", state_name="Fictional", verified=True, notice="test", fact_sources=("test fixture",),
        government_systems=(SystemEntry("zz_portal", "ZZ Portal", "payments", "file_import", VERIFIED, "fixture"),),
        approval_hierarchy=("ASHA", "SUPERVISOR"),
        incentive_heads=(IncentiveHeadEntry("head_a", "Head A", VERIFIED, scheme_code="S1", external_scheme_code="ZZ-S1",
                                            external_head_code="H1", valid_from=date(2026, 4, 1), source_system="zz_portal"),
                         IncentiveHeadEntry("head_b", "Head B (sample)", SAMPLE)),
        payment_status_mappings={"PAID": "payment_success"}, regional_languages=("en",))
    registry = default_registry()
    registry.register_state(zz, {("zz_portal", SourceMode.FILE_IMPORT): ZzPortalFileAdapter})
    scope = StateScope.for_state("ZZ")
    result = registry.persist(db, scope, "ZZ")
    assert result["scheme_mappings_added"] == 1 and result["connectors_created"] == ["zz_portal"]
    assert registry.persist(db, scope, "ZZ")["scheme_mappings_added"] == 0
    mapping = db.scalar(sa.select(models.SchemeMapping))
    assert (mapping.state_code, mapping.external_scheme_code, mapping.incentive_head_code) == ("ZZ", "ZZ-S1", "head_a")
    assert registry.adapter("ZZ", "zz_portal", SourceMode.FILE_IMPORT).synchronize().events == []
    with pytest.raises(StateRegistryError):
        registry.adapter("UP", "zz_portal", SourceMode.FILE_IMPORT)  # no sharing between states
    # The state-neutral engine pieces accept the new state's rows with no change.
    from asha_shahayak.government_integration.synchronization import freshness
    row = ConnectorService(db, scope).list()[0]
    assert freshness(db, scope, row).state == "never"
    with pytest.raises(StateRegistryError):
        registry.register_state(zz)


def test_profile_rules_refuse_unverifiable_claims():
    with pytest.raises(ProfileError):
        StateProfile("XX", "X", verified=True, notice="n")  # verified without sources
    with pytest.raises(ProfileError):
        StateProfile("xx", "X", verified=False, notice="n")
    registry = StateConnectorRegistry()
    bad_head = StateProfile("XX", "X", verified=False, notice="n",
                            incentive_heads=(IncentiveHeadEntry("h", "H", SAMPLE, external_scheme_code="INVENTED"),))
    with pytest.raises(StateRegistryError, match="only verified heads"):
        registry.register_state(bad_head)
    unsourced = StateProfile("XX", "X", verified=False, notice="n",
                             government_systems=(SystemEntry("s", "S", "r", "file_import", VERIFIED, ""),))
    with pytest.raises(StateRegistryError, match="without a source"):
        registry.register_state(unsourced)
    with pytest.raises(StateRegistryError):
        registry.register_state(StateProfile("XX", "X", verified=False, notice=""))


# --- the console ------------------------------------------------------------------------------------
@pytest.fixture
def console(tmp_path):
    settings = make_settings(tmp_path, integration_encryption_keys=Fernet.generate_key().decode(),
                             integration_hash_key="test-hash-key")
    return settings


@pytest.fixture
async def api(console):
    state = MockGovernmentState()
    transport = MockServerTransport(state)
    app.dependency_overrides[get_settings] = lambda: console
    app.dependency_overrides[http_transport] = lambda: transport
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, state, transport
    finally:
        app.dependency_overrides.clear()


async def sign_in(client, settings, role, **fields):
    from asha_shahayak.auth.service import AuthService

    username = f"u-{uuid.uuid4().hex[:8]}"
    with session_scope(settings) as db:
        AuthService(db, settings).create_user(username=username, password=TEST_PASSWORD, role=role, **fields)
    response = await client.post("/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}"}


def seed(settings):
    with session_scope(settings) as db:
        service = ConnectorService(db, UP)
        seed_government_system_rows(service, "UP")
        from asha_shahayak.government_integration.adapters import seed_connector_rows
        seed_connector_rows(service, "UP")


def certificate_pem(private=False):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-test")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(datetime(2026, 1, 1, tzinfo=timezone.utc))
            .not_valid_after(datetime(2030, 1, 1, tzinfo=timezone.utc)).sign(key, hashes.SHA256()))
    if private:
        return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption()).decode()
    return cert.public_bytes(serialization.Encoding.PEM).decode()


BASE = "/api/v1/integration/console"


async def test_only_administrators_reach_the_console(api, console):
    client, _, _ = api
    seed(console)
    for role in (Role.STATE_OFFICER, Role.BAM, Role.ASHA, Role.DISTRICT_OFFICER):
        fields = {"asha_id": "A1"} if role is Role.ASHA else {"state_code": "UP"}
        headers = await sign_in(client, console, role, **fields)
        assert (await client.get(f"{BASE}/connectors", headers=headers)).status_code == 403
        assert (await client.post(f"{BASE}/connectors/pfms/disable", headers=headers,
                                  json={"reason": "no permission here"})).status_code == 403
        assert (await client.get("/dashboard/integration", headers=headers)).status_code == 403
    assert (await client.get(f"{BASE}/connectors")).status_code in (401, 403)


async def test_the_console_lists_the_twelve_fields_and_a_page(api, console):
    client, _, _ = api
    seed(console)
    headers = await sign_in(client, console, Role.ADMIN)
    rows = (await client.get(f"{BASE}/connectors", headers=headers)).json()
    pfms_row = next(r for r in rows if r["external_system"] == "pfms")
    assert {"connector_name", "state", "external_system", "integration_mode", "environment", "connection_status",
            "authentication_status", "last_successful_sync", "last_failure", "records_imported",
            "records_rejected", "pending_jobs", "error_rate"} <= set(pfms_row)
    assert pfms_row["connection_status"] == "documentation_pending" and pfms_row["authentication_status"] == "no_credentials"
    assert {r["external_system"] for r in rows} >= {"fams", "pfms", "ekavach", "hfr", "npci", "bank_response_mock"}
    assert next(r for r in rows if r["external_system"] == "bank_response_mock")["is_synthetic"] is True
    page = await client.get("/dashboard/integration", headers=headers)
    assert page.status_code == 200 and "Authentication Status" in page.text and "pfms" in page.text


async def test_configure_schedule_credentials_certificate_test_and_diagnostics_never_leak_secrets(api, console):
    client, state, transport = api
    seed(console)
    headers = await sign_in(client, console, Role.ADMIN)
    # configuration is validated, saved by version, and a secret-looking key is refused
    refused = await client.put(f"{BASE}/connectors/pfms/configuration", headers=headers,
                               json={"state_code": "UP", "settings": {**SETTINGS, "client_secret": "leak"}})
    assert refused.status_code == 409 and "leak" not in refused.text
    saved = await client.put(f"{BASE}/connectors/pfms/configuration", headers=headers,
                             json={"state_code": "UP", "settings": SETTINGS})
    assert saved.status_code == 200 and saved.json()["version"] == 1
    assert (await client.put(f"{BASE}/connectors/pfms/schedule", headers=headers,
                             json={"state_code": "UP", "interval_minutes": 30})).json()["interval_minutes"] == 30
    assert (await client.put(f"{BASE}/connectors/pfms/schedule", headers=headers,
                             json={"state_code": "UP", "interval_minutes": 1})).status_code == 422
    # credentials go in and only metadata comes back
    for name, value in (("client_id", CLIENT_ID), ("client_secret", CLIENT_SECRET)):
        stored = await client.post(f"{BASE}/connectors/pfms/credentials", headers=headers,
                                   json={"state_code": "UP", "name": name, "kind": "oauth_client", "secret": value})
        assert stored.status_code == 201 and value not in stored.text and stored.json()["storage"] == "encrypted"
    ref = await client.post(f"{BASE}/connectors/pfms/credentials", headers=headers,
                            json={"state_code": "UP", "name": "sftp_key", "kind": "api_key", "secret_ref": "PFMS_SFTP_KEY"})
    assert ref.json()["storage"] == "reference"
    both = await client.post(f"{BASE}/connectors/pfms/credentials", headers=headers,
                             json={"state_code": "UP", "name": "bad", "kind": "api_key", "secret": "a", "secret_ref": "B"})
    assert both.status_code == 409
    pem = certificate_pem()
    cert = await client.post(f"{BASE}/connectors/pfms/certificate", headers=headers,
                             json={"state_code": "UP", "name": "client_cert", "pem": pem})
    assert cert.status_code == 201 and cert.json()["kind"] == "certificate" and "BEGIN" not in cert.text
    for bad in (certificate_pem(private=True), "not a certificate"):
        assert (await client.post(f"{BASE}/connectors/pfms/certificate", headers=headers,
                                  json={"state_code": "UP", "name": "c2", "pem": bad})).status_code == 409
    # a test while the status is documentation_pending contacts nothing
    pending = await client.post(f"{BASE}/connectors/pfms/test", headers=headers, json={"state_code": "UP"})
    assert pending.json()["contacted"] is False and pending.json()["result"] == "DOCUMENTATION_PENDING"
    assert transport.requests == []
    with session_scope(console) as db:
        service = ConnectorService(db, UP)
        row = next(c for c in service.list() if c.connector_code == "pfms")
        service.transition(row, ConnectorStatus.AUTHORIZATION_PENDING, reason="requested")
        service.transition(row, ConnectorStatus.CONFIGURED, reason="settings saved")
    tested = (await client.post(f"{BASE}/connectors/pfms/test", headers=headers, json={"state_code": "UP"})).json()
    assert tested["contacted"] is True and tested["result"] == "ok" and tested["synthetic"] is True
    assert tested["counts_as_connection"] is False and tested["message"].startswith(SYNTHETIC_PREFIX)
    rows = (await client.get(f"{BASE}/connectors", headers=headers)).json()
    pfms_row = next(r for r in rows if r["external_system"] == "pfms")
    assert pfms_row["connection_status"] == "configured"  # a mock answer never connects
    assert pfms_row["authentication_status"] == "tested_against_mock_only" and pfms_row["environment"] == "sandbox"
    # failure path
    state.mode = "error"
    failed = (await client.post(f"{BASE}/connectors/pfms/test", headers=headers, json={"state_code": "UP"})).json()
    assert failed["result"] == "failed" and failed["error_code"] == "authentication_failed"
    state.mode = "ok"
    report = await client.get(f"{BASE}/connectors/pfms/diagnostics", params={"state_code": "UP"}, headers=headers)
    assert report.status_code == 200 and report.json()["configuration_version"] == 2
    assert {c["name"] for c in report.json()["credentials"]} == {"client_id", "client_secret", "sftp_key", "client_cert"}
    # nothing anywhere carries a secret value or the certificate body
    everything = report.text + (await client.get(f"{BASE}/connectors/pfms/logs", params={"state_code": "UP"},
                                                 headers=headers)).text + (await client.get(f"{BASE}/connectors", headers=headers)).text
    for secret in (CLIENT_SECRET, "BEGIN CERTIFICATE", "leak"):
        assert secret not in everything
    with session_scope(console) as db:
        audit = db.scalars(sa.select(models.AuditEvent).where(models.AuditEvent.action.like("integration.console.%"))).all()
        actions = {a.action for a in audit}
        assert {"integration.console.configure", "integration.console.credential_stored",
                "integration.console.certificate_uploaded", "integration.console.test_connectivity",
                "integration.console.schedule", "integration.console.export_diagnostics"} <= actions
        assert CLIENT_SECRET not in repr([a.detail for a in audit])
        stored = db.scalars(sa.select(models.ConnectorCredentialMetadata)).all()
        assert all(CLIENT_SECRET.encode() not in (c.encrypted_secret or b"") for c in stored)


async def test_retry_failed_jobs_and_disable_are_audited_and_respect_status(api, console):
    client, _, _ = api
    seed(console)
    headers = await sign_in(client, console, Role.ADMIN)
    with session_scope(console) as db:
        mock = next(c for c in ConnectorService(db, UP).list() if c.connector_code == "bank_response_mock")
        for status in (SyncJobStatus.FAILED, SyncJobStatus.DEAD, SyncJobStatus.SUCCEEDED):
            db.add(models.SyncJob(state_code="UP", connector_id=mock.id, job_type="poll", stream=status.value,
                                  status=status.value, attempt=5, max_attempts=5, run_after=NOW))
    retried = await client.post(f"{BASE}/connectors/bank_response_mock/retry-failed", headers=headers, json={"state_code": "UP"})
    assert retried.json() == {"requeued": 2}
    with session_scope(console) as db:
        statuses = sorted(j.status for j in db.scalars(sa.select(models.SyncJob)))
        assert statuses == ["queued", "queued", "succeeded"]
    # a live connector in a pending status cannot have jobs retried
    assert (await client.post(f"{BASE}/connectors/pfms/retry-failed", headers=headers,
                              json={"state_code": "UP"})).status_code == 409
    short = await client.post(f"{BASE}/connectors/pfms/disable", headers=headers, json={"state_code": "UP", "reason": "short"})
    assert short.status_code == 422
    done = await client.post(f"{BASE}/connectors/pfms/disable", headers=headers,
                             json={"state_code": "UP", "reason": "pausing while access is arranged"})
    assert done.json() == {"status": "disabled", "enabled": False}
    again = await client.post(f"{BASE}/connectors/pfms/disable", headers=headers,
                              json={"state_code": "UP", "reason": "pausing while access is arranged"})
    assert again.status_code == 409
    logs = (await client.get(f"{BASE}/connectors/pfms/logs", params={"state_code": "UP"}, headers=headers)).json()
    assert [h["to"] for h in logs["status_history"]][:1] == ["disabled"]
    assert (await client.get(f"{BASE}/connectors/nope/logs", headers=headers)).status_code == 404
    with session_scope(console) as db:
        assert db.scalar(sa.select(models.AuditEvent).where(models.AuditEvent.action == "integration.console.disable"))
        assert db.scalar(sa.select(models.AuditEvent).where(models.AuditEvent.action == "integration.console.retry_failed"))


async def test_a_state_scoped_admin_cannot_reach_another_states_connector(api, console):
    client, _, _ = api
    seed(console)
    with session_scope(console) as db:
        seed_government_system_rows(ConnectorService(db, StateScope.for_state("BR")), "BR", ("pfms",))
    everyone = await sign_in(client, console, Role.ADMIN)
    assert len([r for r in (await client.get(f"{BASE}/connectors", headers=everyone)).json()
                if r["external_system"] == "pfms"]) == 2
    ambiguous = await client.post(f"{BASE}/connectors/pfms/retry-failed", headers=everyone, json={})
    assert ambiguous.status_code == 409 and "state_code" in ambiguous.text
    scoped = await sign_in(client, console, Role.ADMIN, state_code="BR")
    rows = (await client.get(f"{BASE}/connectors", headers=scoped)).json()
    assert {r["state"] for r in rows} == {"BR"}
    assert (await client.get(f"{BASE}/connectors/fams/logs", headers=scoped)).status_code == 404


def test_console_service_refuses_endpoint_configuration_on_a_mock_connector(cfg, db, box):
    service = ConnectorService(db, UP)
    mock = service.create("bank_response_mock", "Bank", SourceMode.MOCK)
    from asha_shahayak.government_integration.console import ConsoleError
    with pytest.raises(ConsoleError):
        ConsoleService(db, UP, box, cfg).configure(mock, SETTINGS, actor_user_id=None)
    assert ConsoleService(db, UP, box, cfg).authentication_status(mock) == "not_applicable"


def test_the_mock_server_controls_and_synthetic_notice():
    transport = MockServerTransport()
    response = transport.send("POST", f"{MOCK_BASE_URL}/_control", {"Content-Type": "application/json"},
                              b'{"mode": "error"}', 1.0)
    assert response.status == 200 and transport.state.mode == "error"
    bad = transport.send("POST", f"{MOCK_BASE_URL}/_control", {"Content-Type": "application/json"}, b'{"mode": "x"}', 1.0)
    assert bad.status == 422
    transport.state.mode = "ok"
    assert isinstance(transport.send("GET", f"{MOCK_BASE_URL}/api/submissions/SYN-SUB-001", {}, None, 1.0), HttpResponse)
    assert transport.send("GET", f"{MOCK_BASE_URL}/api/submissions/SYN-SUB-001", {}, None, 1.0).status == 401
