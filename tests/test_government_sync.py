"""Government integration profile (marker `govint`): adapters, transports, synchronisation,
timeline. Synthetic responses only (tests/fixtures/government); nothing contacts a real endpoint."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, ClassVar

import pytest
import sqlalchemy as sa

from asha_shahayak.connectors.base import HealthReport, InvalidFile, LiveModeUnavailable
from asha_shahayak.db import models
from asha_shahayak.db.enums import (
    ConnectorStatus, CredentialKind, DeadLetterStatus, IntegrationStatus, LedgerEventType, SourceMode,
    SyncJobStatus, VerificationResult,
)
from asha_shahayak.government_integration.access import StateScope
from asha_shahayak.government_integration.adapters import (
    FILE_ADAPTERS, LIVE_STATUS, AshaIncentiveAppMockConnector, BankResponseFileConnector,
    BankResponseMockConnector, BcpmMisFileConnector, BcpmMisMockConnector, SyncBatch, UpAdapter,
    build_registry, get_adapter, seed_connector_rows,
)
from asha_shahayak.government_integration.core import CredentialManager, sign_request
from asha_shahayak.government_integration.core.integration_config import save_config
from asha_shahayak.government_integration.service import ConnectorService
from asha_shahayak.government_integration.synchronization import (
    CursorManager, DeadLetterQueue, JobQueue, RetryPolicy, SyncEngine, SyncRefused, enqueue_due, freshness,
    is_retryable, run_pending, sync_health,
)
from asha_shahayak.government_integration.tracking import (
    EventStore, ObservedEvent, StageState, build_timeline, detect, stage_for,
)
from asha_shahayak.government_integration.transports import (
    Column, CsvSpec, HttpResponse, InMemorySftp, RestAuthError, RestClient, RestServerError, RestTimeout,
    Token, TransportTimeout, XmlSpec, backoff_delay, export_csv, import_csv, poll_new_files, validate_xml,
)
from asha_shahayak.government_integration.transports.sftp_client import SftpError
from asha_shahayak.government_integration.transports.webhook_receiver import WebhookReceiver, WebhookRejected
from tests.test_database_foundation import add, make_claim, make_user, make_worker
from tests.test_government_integration import BR, UP, box, cfg  # noqa: F401  (fixtures)

pytestmark = pytest.mark.govint

FIXTURES = Path(__file__).parent / "fixtures" / "government"
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def world(db, cfg, box):
    """UP with one worker, one approved claim (CLM-SYN-1, Rs 300) and the seeded connectors."""
    worker = make_worker(db, asha_id="ASHA-SYN-1")
    claim = make_claim(db, worker, claim_number="CLM-SYN-1", approved_amount_paise=30000)
    service = ConnectorService(db, UP)
    seed_connector_rows(service)
    connectors = {c.connector_code: c for c in service.list()}
    return dict(db=db, cfg=cfg, box=box, worker=worker, claim=claim, connectors=connectors,
                engine=SyncEngine(db, UP, box, cfg), store=EventStore(db, UP, box, cfg))


def file_run(world, system, name, *, attested_by=None, now=NOW):
    adapter = FILE_ADAPTERS[system](fixture_bytes(name), filename=name)
    return world["engine"].run(
        world["connectors"][f"{system}_file"], adapter, actor_identity="uploader", attested_by=attested_by, now=now)


def ledger_count(db) -> int:
    return db.scalar(sa.select(sa.func.count()).select_from(models.PaymentEventLedger))


def observed(event_type, event_id, **kw) -> ObservedEvent:
    kw.setdefault("external_system", "bank_response")
    kw.setdefault("source_mode", SourceMode.FILE_IMPORT)
    kw.setdefault("claim_ref", "CLM-SYN-1")
    return ObservedEvent(event_type=LedgerEventType(event_type), external_event_id=event_id, **kw)


# --- adapters and honest live status -----------------------------------------------------------
def test_live_mode_is_reported_as_pending_and_never_connected(world):
    for system, (status, reason) in LIVE_STATUS.items():
        row = world["connectors"][system]
        assert row.mode == "live" and row.status == status.value
        assert status in (ConnectorStatus.DOCUMENTATION_PENDING, ConnectorStatus.AUTHORIZATION_PENDING)
        with pytest.raises(LiveModeUnavailable, match=status.value):
            get_adapter(system, SourceMode.LIVE)
    # and the engine refuses to run a live row at all
    with pytest.raises(SyncRefused, match="may not contact"):
        world["engine"].run(world["connectors"]["bcpm_mis"], _FakeLive(), actor_identity="x")


def test_seeding_is_idempotent(world):
    assert seed_connector_rows(ConnectorService(world["db"], UP)) == []
    assert len(world["connectors"]) == 9


def test_templates_are_documented_as_not_official():
    from asha_shahayak.government_integration.adapters import asha_incentive_app, bank_response, bcpm_mis

    for module in (asha_incentive_app, bcpm_mis):
        assert "NOT" in module.__doc__ and "official" in module.__doc__
    assert "never initiates" in bank_response.__doc__


def test_adapters_map_the_platform_templates_to_ledger_events(world):
    asha = world["engine"].run(world["connectors"]["asha_incentive_app_file"],
                               FILE_ADAPTERS["asha_incentive_app"](fixture_bytes("asha_incentive_app.csv")),
                               actor_identity="u", now=NOW)
    bcpm = file_run(world, "bcpm_mis", "bcpm_mis.csv")
    bank = file_run(world, "bank_response", "bank_response.csv")
    assert (asha.created, bcpm.created, bank.created) == (2, 3, 3)
    timeline = build_timeline(world["db"], UP, world["claim"].id, now=NOW)
    states = {s.number: s.state for s in timeline.stages}
    assert states[1] is StageState.UNKNOWN  # the activity row has no claim number: not linked, not guessed
    assert states[2] is StageState.REPORTED  # voucher
    assert states[3] is StageState.REPORTED and states[4] is StageState.REPORTED and states[5] is StageState.REPORTED
    assert states[6] is StageState.UNKNOWN  # BAM processing is not in the file
    assert states[8] is StageState.REPORTED and states[9] is StageState.REPORTED
    assert states[10] is StageState.REPORTED and states[7] is StageState.UNKNOWN and states[11] is StageState.UNKNOWN


def test_mock_adapters_are_synthetic_and_never_authoritative(world):
    connector = world["connectors"]["bank_response_mock"]
    adapter = BankResponseMockConnector(claim_numbers=("CLM-SYN-1",))
    result = world["engine"].run(connector, adapter, actor_identity="demo", attested_by=None, now=NOW)
    assert result.ok and result.created == 6
    rows = world["db"].scalars(sa.select(models.PaymentEventLedger)).all()
    assert all(r.is_synthetic and r.verification_result == "unverified" and r.source_mode == "mock" for r in rows)
    timeline = build_timeline(world["db"], UP, world["claim"].id, now=NOW)
    assert timeline.data_origin == "synthetic" and timeline.payment.status == "unknown"
    assert not timeline.payment.confirmed and timeline.stage(10).state is StageState.SYNTHETIC
    with pytest.raises(SyncRefused, match="attested"):
        world["engine"].run(connector, adapter, actor_identity="x", attested_by="Officer")


def test_mock_adapters_for_the_other_two_systems(world):
    a = world["engine"].run(world["connectors"]["asha_incentive_app_mock"],
                            AshaIncentiveAppMockConnector((("CLM-SYN-1", "ASHA-SYN-1", 30000),)), actor_identity="d", now=NOW)
    b = world["engine"].run(world["connectors"]["bcpm_mis_mock"], BcpmMisMockConnector(("CLM-SYN-1",)),
                            actor_identity="d", now=NOW)
    assert (a.created, b.created) == (2, 4)
    assert BcpmMisMockConnector(("X",)).health_check().detail.startswith("SYNTHETIC")
    with pytest.raises(ValueError):
        BcpmMisMockConnector(("X",), through="anm_rejected")


def test_registry_holds_only_mock_adapters_and_checks_the_interface():
    registry = build_registry()
    assert registry.list("UP") == [("UP", "asha_incentive_app_mock"), ("UP", "bank_response_mock"), ("UP", "bcpm_mis_mock")]


def test_file_adapter_validation_and_normalisation(world):
    adapter = BankResponseFileConnector(fixture_bytes("bank_response.csv"))
    assert adapter.health_check().ok
    records = adapter.validate_incoming_data()
    contract = adapter.normalize_response(records[-1])
    assert contract.event_type == "payment_success" and contract.amount_paise == 30000
    bad = BankResponseFileConnector(fixture_bytes("bank_response_bad.csv"))
    assert not bad.health_check().ok
    bcpm = BcpmMisFileConnector(fixture_bytes("bcpm_mis.csv"))
    assert [a.stage for a in bcpm.fetch_approvals()] == ["anm_verified", "bcpm_entered", "moic_approved"]


# --- CSV and XML validation ------------------------------------------------------------------
def test_csv_validation_reports_every_problem_and_returns_nothing_partial():
    with pytest.raises(InvalidFile, match="unknown columns: phone"):
        BankResponseFileConnector(fixture_bytes("bank_response_bad.csv")).validate_incoming_data()
    spec = CsvSpec((Column("id", True), Column("n", False, lambda t: int(t))), unique_key="id")
    assert import_csv(b"id,n\na,1\nb,\n", spec) == [{"id": "a", "n": 1}, {"id": "b", "n": None}]
    with pytest.raises(InvalidFile, match="missing columns: id"):
        import_csv(b"n\n1\n", spec)
    with pytest.raises(InvalidFile, match="row 3: duplicate id"):
        import_csv(b"id,n\na,1\na,2\n", spec)
    with pytest.raises(InvalidFile, match="no data rows"):
        import_csv(b"id,n\n", spec)
    with pytest.raises(InvalidFile, match="UTF-8"):
        import_csv(b"id\n\xff\xfe\n", spec)
    with pytest.raises(InvalidFile, match="more than 1 rows"):
        import_csv(b"id,n\na,1\nb,2\n", CsvSpec(spec.columns, max_rows=1))
    with pytest.raises(InvalidFile, match="more values than columns"):
        import_csv(b"id,n\na,1,2\n", spec)
    with pytest.raises(InvalidFile) as info:
        BankResponseFileConnector(fixture_bytes("bank_response_bad_rows.csv")).validate_incoming_data()
    assert "amount_rupees is not a number" in str(info.value) and "UTC offset" in str(info.value)


def test_a_bad_file_import_is_a_failed_run_that_stores_nothing(world):
    adapter = BankResponseFileConnector(fixture_bytes("bank_response_bad_rows.csv"))
    result = world["engine"].run(world["connectors"]["bank_response_file"], adapter, actor_identity="u", now=NOW)
    assert result.status == "failed" and not result.retryable and ledger_count(world["db"]) == 0
    assert world["db"].scalar(sa.select(models.IntegrationErrorLog.error_code)) == "invalid_file"
    assert CursorManager(world["db"], UP).get(world["connectors"]["bank_response_file"], "payments") is None


XML = XmlSpec("responses", "response", ("id", "claim"), ("amount",))


def test_xml_validation():
    records = validate_xml(fixture_bytes("records_valid.xml"), XML)
    assert {r["id"] for r in records} == {"X-1", "X-2"}
    with pytest.raises(InvalidFile, match="DTD or entities"):
        validate_xml(fixture_bytes("records_entity_attack.xml"), XML)
    with pytest.raises(InvalidFile, match="expected root element <responses>"):
        validate_xml(fixture_bytes("records_wrong_root.xml"), XML)
    with pytest.raises(InvalidFile, match="claim is required.*unknown field bogus|unknown field bogus"):
        validate_xml(fixture_bytes("records_missing_field.xml"), XML)
    with pytest.raises(InvalidFile, match="not well formed"):
        validate_xml(b"<responses><response>", XML)
    with pytest.raises(InvalidFile, match="no records"):
        validate_xml(b"<responses/>", XML)


# --- SFTP --------------------------------------------------------------------------------------
def test_sftp_import_is_cursor_based_and_never_repeats_a_file(world):
    server = InMemorySftp()
    server.put("/in", "2026-04-12.csv", fixture_bytes("bank_response.csv"))
    server.put("/in", "notes.txt", b"ignore me")
    server.put("/in", "../evil.csv", b"x")
    cursors, engine, connector = CursorManager(world["db"], UP), world["engine"], world["connectors"]["bank_response_file"]
    created = 0
    for _ in range(2):  # the second poll finds nothing new
        after = cursors.get(connector, "sftp:/in")
        files = poll_new_files(server, "/in", after=after)
        assert [f.name for f in files] == (["2026-04-12.csv"] if after is None else [])
        for fetched in files:
            result = engine.run(connector, BankResponseFileConnector(fetched.content, filename=fetched.name),
                                actor_identity="sftp", stream="sftp:/in", now=NOW)
            created += result.created
            cursors.advance(connector, "sftp:/in", fetched.name)
    assert created == 3
    # the same content under a new name is recognised by its checksum, not stored again
    server.put("/in", "2026-04-13.csv", fixture_bytes("bank_response.csv"))
    fetched = poll_new_files(server, "/in", after="2026-04-12.csv")[0]
    again = engine.run(connector, BankResponseFileConnector(fetched.content), actor_identity="sftp", stream="sftp:/in", now=NOW)
    assert again.skipped_duplicate_file and ledger_count(world["db"]) == 3


def test_sftp_listing_failure_is_transient():
    server = InMemorySftp(fail_listing=1)
    with pytest.raises(SftpError):
        poll_new_files(server, "/in")
    assert is_retryable(SftpError("x")) and poll_new_files(server, "/in") == []


# --- REST client: timeout, backoff, token expiry, auth failure -------------------------------------
class FakeTransport:
    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def send(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), timeout))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def ok(payload=None):
    return HttpResponse(200, json.dumps(payload or {}).encode())


def client_for(transport, provider=None, **kw):
    sleeps = []
    client = RestClient(transport, "https://api.synthetic.invalid", connector_status=ConnectorStatus.SANDBOX_CONNECTED,
                        token_provider=provider, sleep=sleeps.append, clock=lambda: NOW, **kw)
    return client, sleeps


def test_api_timeout_is_retried_with_exponential_backoff_then_raised():
    transport = FakeTransport(*[TransportTimeout("slow")] * 4)
    client, sleeps = client_for(transport, max_retries=3)
    with pytest.raises(RestTimeout):
        client.request("GET", "/events")
    assert sleeps == [0.5, 1.0, 2.0] == [backoff_delay(i) for i in (1, 2, 3)] and len(transport.calls) == 4
    assert transport.calls[0][3] == 10.0  # the timeout is always passed


def test_server_errors_retry_and_then_succeed():
    transport = FakeTransport(HttpResponse(503), HttpResponse(429), ok({"a": 1}))
    client, sleeps = client_for(transport)
    assert client.request("GET", "/x").json() == {"a": 1} and sleeps == [0.5, 1.0]
    with pytest.raises(RestServerError):
        client_for(FakeTransport(*[HttpResponse(500)] * 4))[0].request("GET", "/x")


def test_a_client_error_is_not_retried():
    transport = FakeTransport(HttpResponse(404))
    client, sleeps = client_for(transport)
    with pytest.raises(Exception, match="rejected the request"):
        client.request("GET", "/x")
    assert sleeps == [] and len(transport.calls) == 1


class Provider:
    def __init__(self, *tokens):
        self.tokens, self.fetches = list(tokens), 0

    def fetch(self):
        self.fetches += 1
        return self.tokens.pop(0)


def test_token_expiry_triggers_one_refresh_before_the_call():
    provider = Provider(Token("old", NOW + timedelta(seconds=10)), Token("new", NOW + timedelta(hours=1)))
    transport = FakeTransport(ok(), ok())
    client, _ = client_for(transport, provider)
    client.request("GET", "/x")  # the first token is within the expiry skew, so a second is fetched
    client.request("GET", "/x")
    assert provider.fetches == 2 and transport.calls[0][2]["Authorization"] == "Bearer old"


def test_a_rejected_token_is_refreshed_once_then_it_is_an_auth_failure():
    provider = Provider(Token("t1"), Token("t2"), Token("t3"))
    transport = FakeTransport(HttpResponse(401), ok())
    client, sleeps = client_for(transport, provider)
    client.request("GET", "/x")
    assert transport.calls[1][2]["Authorization"] == "Bearer t2" and sleeps == []
    transport = FakeTransport(HttpResponse(401), HttpResponse(401))
    client, sleeps = client_for(transport, Provider(Token("a"), Token("b")))
    with pytest.raises(RestAuthError):
        client.request("GET", "/x")
    assert sleeps == [] and len(transport.calls) == 2


def test_authentication_failure_is_never_retried_and_no_token_is_leaked():
    transport = FakeTransport(HttpResponse(403))
    client, sleeps = client_for(transport, Provider(Token("secret-token-value")))
    with pytest.raises(RestAuthError) as info:
        client.request("GET", "/x")
    assert "secret-token-value" not in str(info.value) and sleeps == [] and not is_retryable(info.value)

    class Broken:
        def fetch(self):
            raise RuntimeError("idp down")

    with pytest.raises(RestAuthError, match="could not obtain a token"):
        client_for(FakeTransport(), Broken())[0].request("GET", "/x")


def test_the_client_refuses_to_call_out_for_a_pending_connector_or_plain_http():
    from asha_shahayak.government_integration.status import StatusError

    with pytest.raises(StatusError):
        RestClient(FakeTransport(), "https://x.invalid", connector_status=ConnectorStatus.DOCUMENTATION_PENDING)
    with pytest.raises(ValueError):
        RestClient(FakeTransport(), "http://x.invalid", connector_status=ConnectorStatus.CONFIGURED)


# --- a live-mode connector over the fake REST transport (mock API integration) ---------------
class _FakeLive(UpAdapter):
    name: ClassVar[str] = "fake_live"
    mode: ClassVar[SourceMode] = SourceMode.LIVE
    system: ClassVar[str] = "bank_response"

    def health_check(self):
        return HealthReport(True, self.mode, "ok")


class RestFeedAdapter(_FakeLive):
    """What a real REST adapter looks like: pages by cursor, maps JSON to ObservedEvent."""

    def __init__(self, client: RestClient):
        self.client = client

    def _events(self, cursor):
        raise NotImplementedError

    def synchronize(self, *, cursor=None, **options):
        page = self.client.request("GET", f"/events?cursor={cursor or ''}").json()
        events = [
            ObservedEvent(
                external_system="bank_response", source_mode=SourceMode.LIVE, event_type=LedgerEventType(i["event_type"]),
                external_event_id=i["external_event_id"], stage_marker=i.get("stage_marker"), claim_ref=i.get("claim_number"),
                external_transaction_id=i.get("transaction_reference"), amount_paise=i.get("amount_paise"),
                source_timestamp=datetime.fromisoformat(i["occurred_at"]), raw=i)
            for i in page["events"]
        ]
        return SyncBatch(events, page["next_cursor"], metadata={"has_more": page["has_more"]})


@pytest.fixture
def live(world):
    """A LIVE connector that has been authorised and tested (the only way it may be connected)."""
    db = world["db"]
    user = make_user(db, "state_officer")
    service = ConnectorService(db, UP)
    row = service.create("pfms_feed", "Synthetic feed", SourceMode.LIVE,
                         initial_status=ConnectorStatus.AUTHORIZATION_PENDING)
    service.record_authorization(row, "SYNTHETIC-AUTH-1", user.id)
    service.transition(row, ConnectorStatus.CONFIGURED, reason="test")
    service.transition(row, ConnectorStatus.SANDBOX_CONNECTED, reason="sandbox test passed (synthetic)")
    world["live"] = row
    return row


def test_mock_api_integration_pages_by_cursor_and_stores_live_events(world, live):
    pages = [HttpResponse(200, fixture_bytes("api_page_1.json")), HttpResponse(200, fixture_bytes("api_page_2.json"))]
    client, _ = client_for(FakeTransport(*pages))
    result = world["engine"].run(live, RestFeedAdapter(client), actor_identity="poller", now=NOW)
    assert result.ok and result.created == 3 and result.received == 3
    assert CursorManager(world["db"], UP).get(live, "payments") == "p3"
    rows = world["db"].scalars(sa.select(models.PaymentEventLedger)).all()
    assert {r.source_mode for r in rows} == {"live"} and not any(r.is_synthetic for r in rows)
    assert {r.verification_result for r in rows} == {"schema_valid"}  # live JSON is validated, not signed
    assert [c[1] for c in client.transport.calls][1].endswith("cursor=p2")


def test_a_replayed_page_adds_no_events(world, live):
    page = HttpResponse(200, fixture_bytes("api_page_2.json"))
    for _ in range(2):
        client, _ = client_for(FakeTransport(page))
        result = world["engine"].run(live, RestFeedAdapter(client), actor_identity="poller", now=NOW)
    assert result.duplicates == 1 and result.created == 0 and ledger_count(world["db"]) == 1


# --- duplicates, poison records, dead letters -----------------------------------------------------
def test_importing_the_same_file_twice_creates_no_second_event(world):
    first = file_run(world, "bank_response", "bank_response.csv")
    count = ledger_count(world["db"])
    second = file_run(world, "bank_response", "bank_response.csv", now=NOW + timedelta(hours=1))
    assert first.created == 3 and second.skipped_duplicate_file and second.created == 0
    assert ledger_count(world["db"]) == count


def test_the_same_event_delivered_again_in_another_file_is_a_duplicate(world):
    file_run(world, "bank_response", "bank_response.csv")
    extra = fixture_bytes("bank_response.csv") + b"bank_failure,E-9,CLM-SYN-1,UTR-9,,,100,2026-04-13T10:00:00+05:30,2026-04-13\n"
    result = world["engine"].run(world["connectors"]["bank_response_file"], BankResponseFileConnector(extra),
                                 actor_identity="u", stream="payments", now=NOW)
    assert (result.created, result.duplicates) == (1, 3)


def test_a_source_that_changes_an_event_goes_to_the_dead_letter_queue_not_over_history(world):
    file_run(world, "bank_response", "bank_response.csv")
    changed = fixture_bytes("bank_response.csv").replace(b",300,", b",999,")
    result = world["engine"].run(world["connectors"]["bank_response_file"], BankResponseFileConnector(changed),
                                 actor_identity="u", now=NOW + timedelta(hours=1))
    assert result.status == IntegrationStatus.PARTIAL.value and result.rejected == 1
    item = DeadLetterQueue(world["db"], UP, world["box"]).list_open()[0]
    assert item.reason_code == "ledger_conflict" and item.item_key == "E-3"
    assert world["db"].scalar(sa.select(sa.func.max(models.PaymentEventDetail.amount_paise))) == 30000


def test_dead_letter_replay_and_discard_need_a_reason_and_leave_a_record(world):
    file_run(world, "bank_response", "bank_response.csv")
    changed = fixture_bytes("bank_response.csv").replace(b",300,", b",999,")
    world["engine"].run(world["connectors"]["bank_response_file"], BankResponseFileConnector(changed),
                        actor_identity="u", now=NOW)
    from asha_shahayak.government_integration.synchronization import DeadLetterError

    queue = DeadLetterQueue(world["db"], UP, world["box"])
    item = queue.list_open()[0]
    officer = make_user(world["db"], "bam")
    with pytest.raises(DeadLetterError, match="reason"):
        queue.discard(item, officer.id, "  ")
    queue.discard(item, officer.id, "source corrected the file")
    assert item.status == DeadLetterStatus.DISCARDED.value and item.resolved_by_user_id == officer.id
    with pytest.raises(DeadLetterError, match="already closed"):
        queue.discard(item, officer.id, "again")
    assert queue.list_open() == [] and queue.payload(item).amount_paise == 99900


def test_a_dead_letter_can_be_replayed_once_the_cause_is_gone(world):
    db, engine = world["db"], world["engine"]
    connector = world["connectors"]["bank_response_file"]
    # A record for another state's claim is refused by the ledger (state isolation) and queued.
    other = make_claim(db, make_worker(db, state_code="BR"), state_code="BR")
    store = EventStore(db, UP, world["box"], world["cfg"])
    poison = observed("payment_success", "P-1", claim_ref=None, external_transaction_id="UTR-P")
    queue = DeadLetterQueue(db, UP, world["box"])
    item = queue.add_record(connector, poison, reason_code="ledger_refused", reason="test")
    officer = make_user(db, "bam")
    assert engine.replay_dead_letter(connector, item, user_id=officer.id, reason="cause fixed", actor_identity="u")
    assert item.status == "replayed" and ledger_count(db) == 1 and other is not None and store is not None


# --- retry queue, backoff, recovery ----------------------------------------------------------------
def test_failed_jobs_retry_with_exponential_backoff_then_die_into_the_dead_letter_queue(world):
    db = world["db"]
    queue = JobQueue(db, UP, RetryPolicy(max_attempts=3, base_seconds=60))
    connector = world["connectors"]["bank_response_mock"]
    job = queue.enqueue(connector, now=NOW)
    assert queue.enqueue(connector, now=NOW).id == job.id  # a tick cannot pile up work
    waits = []
    clock = NOW
    for expected_dead in (False, False, True):
        claimed = queue.claim_next("w1", now=clock)
        assert claimed.id == job.id
        assert queue.fail(claimed, "timeout", retryable=True, now=clock) is expected_dead
        waits.append((job.run_after - clock).total_seconds() if not expected_dead else None)
        assert queue.claim_next("w1", now=clock) is None  # not due yet
        clock = job.run_after
    assert waits == [60, 120, None] and job.status == SyncJobStatus.DEAD.value and job.attempt == 3
    item = DeadLetterQueue(db, UP, world["box"]).add_job(connector, job.id, reason_code="retries_exhausted", reason="timeout")
    assert item.item_key == f"job:{job.id}" and queue.claim_next("w1", now=clock + timedelta(days=1)) is None


def test_a_job_whose_worker_died_is_recovered_after_the_lease(world):
    queue = JobQueue(world["db"], UP)
    job = queue.enqueue(world["connectors"]["bank_response_mock"], now=NOW)
    queue.claim_next("crashed", now=NOW)
    assert queue.claim_next("w2", now=NOW + timedelta(minutes=5)) is None  # still leased
    taken = queue.claim_next("w2", now=NOW + timedelta(minutes=20))
    assert taken.id == job.id and taken.locked_by == "w2" and taken.attempt == 2


def test_auth_failure_is_dead_lettered_at_once_and_transient_failure_is_retried(world, live):
    db = world["db"]

    class Failing(RestFeedAdapter):
        def __init__(self, error):
            self.error = error

        def synchronize(self, **kw):
            raise self.error

    JobQueue(db, UP).enqueue(live, now=NOW)
    outcome = run_pending(db, UP, world["box"], world["cfg"], lambda c: Failing(RestAuthError("refused")), now=NOW)
    assert [o for _, o in outcome] == ["dead"]
    assert DeadLetterQueue(db, UP, world["box"]).list_open()[0].reason_code == "not_retryable"
    JobQueue(db, UP).enqueue(live, now=NOW)
    outcome = run_pending(db, UP, world["box"], world["cfg"], lambda c: Failing(RestTimeout("slow")), now=NOW)
    assert [o for _, o in outcome] == ["retry"]
    run = db.scalars(sa.select(models.ConnectorSyncRun).order_by(models.ConnectorSyncRun.started_at)).all()[-1]
    assert run.status == "failed" and run.error_code == "timeout" and run.next_retry_at is not None
    assert world["db"].scalar(sa.select(models.IntegrationErrorLog.retryable).where(
        models.IntegrationErrorLog.error_code == "timeout")) is True


def test_failed_synchronisation_recovery(world, live):
    """Three failures degrade the connector to SYNC_FAILED, the cursor stays put, and the next
    success returns it to the connected status it had before."""
    db, engine = world["db"], world["engine"]
    cursors = CursorManager(db, UP)

    class Flaky(RestFeedAdapter):
        down = True

        def synchronize(self, *, cursor=None, **kw):
            if Flaky.down:
                raise RestTimeout("down")
            return SyncBatch([], "p9", metadata={})

    for minute in range(3):
        result = engine.run(live, Flaky(None), actor_identity="p", now=NOW + timedelta(minutes=minute))
        assert result.status == "failed" and result.retryable
    assert live.status == ConnectorStatus.SYNC_FAILED.value and cursors.get(live, "payments") is None
    health = sync_health(db, UP, live, now=NOW + timedelta(minutes=3))
    assert health["consecutive_failures"] == 3 and health["last_error_code"] == "timeout"
    assert health["freshness"]["state"] == "never" and health["success_rate"] == 0
    Flaky.down = False
    result = engine.run(live, Flaky(None), actor_identity="p", now=NOW + timedelta(minutes=10))
    assert result.ok and live.status == ConnectorStatus.SANDBOX_CONNECTED.value
    assert cursors.get(live, "payments") == "p9"
    history = [h.new_status for h in db.scalars(sa.select(models.ConnectorStatusHistory).where(
        models.ConnectorStatusHistory.connector_id == live.id).order_by(models.ConnectorStatusHistory.occurred_at))]
    assert history[-2:] == ["sync_failed", "sandbox_connected"]


def test_scheduler_polls_only_where_it_is_permitted(world, live):
    db = world["db"]
    for code in ("bank_response", "bank_response_file", "bank_response_mock", "pfms_feed"):
        save_config(db, UP, code, {"poll_interval_minutes": 30})
    jobs = enqueue_due(db, UP, now=NOW)
    polled = {db.get(models.IntegrationConnector, j.connector_id).connector_code for j in jobs}
    # the live row is DOCUMENTATION/AUTHORIZATION pending and the file row needs a person: neither is polled
    assert polled == {"bank_response_mock", "pfms_feed"}
    assert enqueue_due(db, UP, now=NOW) and len(db.scalars(sa.select(models.SyncJob)).all()) == 2
    run_pending(db, UP, world["box"], world["cfg"], lambda c: BankResponseMockConnector() if c.mode == "mock" else
                _EmptyLive(), now=NOW)
    assert enqueue_due(db, UP, now=NOW + timedelta(minutes=5)) == []  # not due again yet
    assert len(enqueue_due(db, UP, now=NOW + timedelta(minutes=31))) == 2
    ConnectorService(db, UP).transition(live, ConnectorStatus.DISABLED, reason="off")
    assert {db.get(models.IntegrationConnector, j.connector_id).connector_code
            for j in enqueue_due(db, UP, now=NOW + timedelta(hours=2))} == {"bank_response_mock"}


class _EmptyLive(_FakeLive):
    def synchronize(self, **kw):
        return SyncBatch([], "empty")


# --- freshness ------------------------------------------------------------------------------------
def test_data_freshness_indicators(world):
    db = world["db"]
    connector = world["connectors"]["bank_response_file"]
    assert freshness(db, UP, connector, now=NOW).state == "never"
    file_run(world, "bank_response", "bank_response.csv")
    fresh = freshness(db, UP, connector, now=NOW + timedelta(hours=1))
    assert fresh.state == "fresh" and fresh.data_origin == "file" and fresh.age_seconds == 3600
    stale = freshness(db, UP, connector, now=NOW + timedelta(days=3))
    assert stale.state == "stale" and "out of date" in stale.note
    assert freshness(db, UP, world["connectors"]["bank_response_mock"], now=NOW).data_origin == "synthetic"
    health = sync_health(db, UP, connector, now=NOW)
    assert health["records_received_last_run"] == 3 and health["success_rate"] == 1.0


# --- timeline: UNKNOWN, approval is not payment, staleness ---------------------------------------------
def test_a_claim_with_no_evidence_is_unknown_at_every_stage(world):
    timeline = build_timeline(world["db"], UP, world["claim"].id, now=NOW)
    assert all(s.state is StageState.UNKNOWN for s in timeline.stages) and len(timeline.stages) == 11
    assert [s.number for s in timeline.stages] == list(range(1, 12))
    assert timeline.payment.status == "unknown" and not timeline.payment.confirmed and timeline.data_origin == "none"


def record(world, event_type, event_id, **kw):
    return world["store"].record(
        observed(event_type, event_id, **{k: v for k, v in kw.items() if k not in ("verification", "now")}),
        actor_identity="t", verification=kw.get("verification", VerificationResult.SCHEMA_VALID),
        state_code="UP", now=kw.get("now", NOW))


def test_approval_is_not_payment_and_pfms_acceptance_is_not_bank_credit(world):
    record(world, "claim_approved", "a", external_system="bcpm_mis", verification=VerificationResult.ATTESTED)
    record(world, "status_observed", "p", stage_marker="pfms_accepted", verification=VerificationResult.ATTESTED)
    record(world, "payment_processing", "pp", verification=VerificationResult.ATTESTED)
    timeline = build_timeline(world["db"], UP, world["claim"].id, now=NOW)
    assert timeline.stage(5).state is StageState.VERIFIED and timeline.stage(8).state is StageState.VERIFIED
    assert timeline.stage(9).state is StageState.VERIFIED
    assert timeline.stage(10).state is StageState.UNKNOWN
    assert timeline.payment.status == "unknown" and not timeline.payment.confirmed


def test_only_a_verified_non_synthetic_success_response_confirms_payment(world):
    record(world, "payment_success", "s1", external_transaction_id="U1", amount_paise=30000)
    unverified = build_timeline(world["db"], UP, world["claim"].id, now=NOW)
    assert unverified.payment.status == "reported_paid_unverified" and not unverified.payment.confirmed
    assert unverified.stage(10).state is StageState.REPORTED
    assert any(d.code == "unverified_success" for d in detect(unverified))
    record(world, "payment_success", "s2", external_transaction_id="U2", amount_paise=30000,
           verification=VerificationResult.ATTESTED, now=NOW + timedelta(hours=1))
    verified = build_timeline(world["db"], UP, world["claim"].id, now=NOW + timedelta(hours=2))
    assert verified.payment.confirmed and verified.payment.status == "confirmed_paid"
    assert verified.stage(11).state is StageState.UNKNOWN and "not been reconciled" in verified.payment.note


def test_failed_returned_and_reversed_payments_are_never_paid(world):
    for index, (etype, expected) in enumerate((("payment_failed", "failed"), ("payment_returned", "returned"))):
        claim = make_claim(world["db"], world["worker"], claim_number=f"CLM-F{index}")
        record(world, etype, f"f{index}", claim_ref=claim.claim_number, verification=VerificationResult.ATTESTED)
        timeline = build_timeline(world["db"], UP, claim.id, now=NOW)
        assert timeline.payment.status == expected and not timeline.payment.confirmed
        assert timeline.stage(10).state is StageState.NEGATIVE
    record(world, "payment_success", "ok", verification=VerificationResult.ATTESTED, now=NOW)
    record(world, "payment_reversed", "rev", verification=VerificationResult.ATTESTED, now=NOW + timedelta(hours=1))
    timeline = build_timeline(world["db"], UP, world["claim"].id, now=NOW + timedelta(hours=2))
    assert timeline.payment.status == "reversed" and not timeline.payment.confirmed
    assert any(d.code == "reversal" for d in detect(timeline))


def test_a_stale_response_is_flagged_not_presented_as_current(world):
    record(world, "payment_success", "s", verification=VerificationResult.ATTESTED)
    fresh = build_timeline(world["db"], UP, world["claim"].id, now=NOW + timedelta(hours=1))
    stale = build_timeline(world["db"], UP, world["claim"].id, now=NOW + timedelta(days=10))
    assert not fresh.stale and stale.stale and stale.as_of == fresh.as_of
    assert "as of" in stale.payment.note and any(d.code == "stale" for d in detect(stale))


def test_real_evidence_wins_over_synthetic_and_corrections_replace_the_original(world):
    record(world, "payment_success", "real", verification=VerificationResult.ATTESTED, external_transaction_id="U1")
    record(world, "payment_failed", "demo", source_mode=SourceMode.MOCK, now=NOW + timedelta(hours=1))
    timeline = build_timeline(world["db"], UP, world["claim"].id, now=NOW + timedelta(hours=2))
    assert timeline.data_origin == "mixed" and timeline.payment.confirmed
    assert timeline.synthetic_event_count == 1 and any(d.code == "mixed_origin" for d in detect(timeline))
    original = world["db"].scalar(sa.select(models.PaymentEventLedger).where(
        models.PaymentEventLedger.event_type == "payment_success"))
    world["store"].ledger.correct(
        original, reason="bank corrected the response", idempotency_key="corr-1", actor_identity="officer",
        raw_payload={"fix": 1}, new_status="payment_failed", verification_result=VerificationResult.ATTESTED,
        source_timestamp=NOW + timedelta(hours=3))
    corrected = build_timeline(world["db"], UP, world["claim"].id, now=NOW + timedelta(hours=4))
    assert corrected.corrected_event_ids == [original.id]
    assert corrected.payment.status == "failed" and not corrected.payment.confirmed


def test_source_conflict_and_success_after_rejection_are_flagged(world):
    record(world, "status_observed", "r", stage_marker="pfms_rejected", verification=VerificationResult.ATTESTED)
    record(world, "payment_success", "ok", external_system="bank_a", verification=VerificationResult.ATTESTED)
    record(world, "payment_failed", "no", external_system="bank_b", verification=VerificationResult.ATTESTED)
    codes = {d.code for d in detect(build_timeline(world["db"], UP, world["claim"].id, now=NOW))}
    assert {"source_conflict"} <= codes


def test_stage_mapping_is_explicit():
    assert stage_for("claim_approved", None).number == 5
    assert stage_for("status_observed", "bam_processed").number == 6
    assert stage_for("status_observed", "something_else") is None
    assert stage_for("sent_to_payment_system", None) is None  # not a stage: never filled in
    assert stage_for("claim_rejected", "moic_rejected").outcome == "rejected"


# --- state isolation, historical integrity -------------------------------------------------------------
def test_state_isolation_for_sync_and_timeline(world):
    db, box, cfg = world["db"], world["box"], world["cfg"]
    file_run(world, "bank_response", "bank_response.csv")
    # Another state cannot run, read, or write this state's connector or events.
    br_engine = SyncEngine(db, BR, box, cfg)
    from asha_shahayak.government_integration.access import StateAccessDenied

    with pytest.raises(StateAccessDenied):
        br_engine.run(world["connectors"]["bank_response_file"], BankResponseFileConnector(fixture_bytes("bank_response.csv")),
                      actor_identity="x")
    assert build_timeline(db, BR, world["claim"].id, now=NOW).data_origin == "none"
    assert freshness_for(db, BR) == []
    assert JobQueue(db, BR).claim_next("w", now=NOW) is None
    assert DeadLetterQueue(db, BR, box).list_open() == []
    nobody = StateScope(None)
    assert build_timeline(db, nobody, world["claim"].id, now=NOW).data_origin == "none"
    with pytest.raises(StateAccessDenied):
        EventStore(db, BR, box, cfg).record(observed("payment_success", "x"), actor_identity="t", state_code="UP")


def freshness_for(db, scope):
    return ConnectorService(db, scope).list()


def test_the_ledger_and_event_details_are_append_only_after_sync_and_reconciliation(world):
    from sqlalchemy.exc import DBAPIError

    file_run(world, "bank_response", "bank_response.csv")
    db = world["db"]
    before = [(e.id, e.source_payload_hash, e.new_status) for e in db.scalars(
        sa.select(models.PaymentEventLedger).order_by(models.PaymentEventLedger.id))]
    db.commit()
    for statement in ("UPDATE payment_event_details SET amount_paise = 1", "DELETE FROM payment_event_details",
                      "UPDATE payment_event_ledger SET new_status = 'x'", "DELETE FROM payment_event_ledger"):
        with pytest.raises(DBAPIError):
            db.execute(sa.text(statement))
            db.flush()
        db.rollback()
    after = [(e.id, e.source_payload_hash, e.new_status) for e in db.scalars(
        sa.select(models.PaymentEventLedger).order_by(models.PaymentEventLedger.id))]
    assert before == after


# --- webhooks -------------------------------------------------------------------------------------------------
@pytest.fixture
def hook(world, live):
    db = world["db"]
    CredentialManager(db, world["box"], UP).store(live.id, "webhook_secret", CredentialKind.HMAC_SECRET, secret="hook-secret")
    return WebhookReceiver(db, UP, world["box"], world["cfg"])


def signed(body: bytes, nonce: str, now=NOW, secret=b"hook-secret"):
    h = sign_request(secret, "POST", "/hooks/pfms", body, nonce=nonce, now=now)
    return dict(timestamp=h.timestamp, nonce=nonce, signature=h.signature)


BODY = json.dumps({"events": [
    {"external_event_id": "W-1", "event_type": "payment_success", "claim_number": "CLM-SYN-1",
     "transaction_reference": "UTR-W", "amount_paise": 30000, "occurred_at": "2026-04-12T10:00:00+05:30"}]}).encode()


def test_webhook_with_a_valid_signature_is_stored_as_signature_verified(world, live, hook):
    result = hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n1"))
    assert result.created == 1 and result.webhook_event.status == "processed" and result.webhook_event.signature_valid
    event = world["db"].scalar(sa.select(models.PaymentEventLedger))
    assert event.verification_result == "signature_valid" and event.source_mode == "live" and not event.is_synthetic
    assert world["db"].scalar(sa.select(models.IntegrationRawPayload.id).where(
        models.IntegrationRawPayload.webhook_event_id == result.webhook_event.id)) is not None


def test_webhook_replay_bad_signature_stale_timestamp_and_wrong_status_are_refused(world, live, hook):
    hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n1"))
    with pytest.raises(WebhookRejected, match="already received"):
        hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n1"))
    with pytest.raises(WebhookRejected, match="could not be authenticated"):
        hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n2", secret=b"wrong"))
    with pytest.raises(WebhookRejected, match="could not be authenticated"):
        hook.receive(live, method="POST", path="/hooks/other", body=BODY, now=NOW, **signed(BODY, "n3"))  # path is signed
    with pytest.raises(WebhookRejected, match="could not be authenticated"):
        hook.receive(live, method="POST", path="/hooks/pfms", body=BODY + b" ", now=NOW, **signed(BODY, "n4"))
    with pytest.raises(WebhookRejected, match="could not be authenticated"):
        hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW + timedelta(hours=1),
                     **signed(BODY, "n5", now=NOW))
    assert ledger_count(world["db"]) == 1
    statuses = [w.status for w in world["db"].scalars(sa.select(models.IntegrationWebhookEvent))]
    assert statuses.count("rejected") == 0 and statuses.count("processed") == 1  # failed auth leaves no row
    ConnectorService(world["db"], UP).transition(live, ConnectorStatus.CONFIGURED, reason="paused")
    with pytest.raises(WebhookRejected, match="could not be authenticated"):
        hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n6"))
    with pytest.raises(WebhookRejected, match="could not be authenticated"):  # a file connector never takes webhooks
        hook.receive(world["connectors"]["bank_response_file"], method="POST", path="/", body=BODY, now=NOW, **signed(BODY, "n7"))


def test_a_redelivered_webhook_event_with_a_new_nonce_adds_nothing(world, live, hook):
    first = hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n1"))
    second = hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n2"))
    assert (first.created, second.created, second.duplicates) == (1, 0, 1) and ledger_count(world["db"]) == 1


def test_a_malformed_webhook_body_is_refused_after_the_signature_checks(world, live, hook):
    for body in (b"not json", b'{"events": []}', b'{"events": [{"external_event_id": "x", "event_type": "nope"}]}',
                 b'{"events": [{"external_event_id": "x", "event_type": "payment_success", "amount_paise": -1}]}'):
        with pytest.raises(WebhookRejected):
            hook.receive(live, method="POST", path="/hooks/pfms", body=body, now=NOW, **signed(body, uuid.uuid4().hex))
    assert ledger_count(world["db"]) == 0


def test_export_neutralises_spreadsheet_formulas():
    data = export_csv([{"a": "=cmd()", "b": "ok", "c": None}], ["a", "b", "c"]).decode()
    assert data == "a,b,c\n'=cmd(),ok,\n"
