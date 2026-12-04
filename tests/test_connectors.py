"""Connectors: mock data is never real, a file proves nothing until a person attests it."""

from datetime import datetime, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from asha_shahayak.auth.permissions import ROLE_PERMISSIONS
from asha_shahayak.auth.principal import Principal
from asha_shahayak.connectors import (
    FilePaymentStatusConnector,
    InvalidFile,
    LiveModeUnavailable,
    MockPaymentConnector,
    NotSupported,
    get_connector,
)
from asha_shahayak.connectors.ingest import (
    IngestRefused,
    PaymentIngestService,
    confirmed_paid_paise,
    create_mock_payment_batch,
)
from asha_shahayak.db import models
from asha_shahayak.db.enums import PaymentEventType, Role, SourceMode

from .test_database_foundation import add, make_claim, make_user, make_worker

HEADER = "event_type,external_event_id,claim_number,transaction_reference,amount_rupees,occurred_at,failure_code,failure_reason\n"


def csv(*rows: str) -> bytes:
    return (HEADER + "\n".join(rows) + "\n").encode()


def principal_for(user: models.User, role: Role) -> Principal:
    return Principal(
        username=user.username, role=role, permissions=ROLE_PERMISSIONS[role],
        auth_method="bearer", user_id=user.id,
    )


@pytest.fixture
def world(db: Session):
    """An approved claim with one file-import payment created, plus officers who may act."""
    worker = make_worker(db)
    claim = make_claim(db, worker, approved_amount_paise=30000)
    transaction = add(
        db, models.PaymentTransaction, claim_id=claim.id, worker_id=worker.id, amount_paise=30000,
        source_mode="file_import", transaction_reference="UTR-1", status="submitted",
    )
    bam_user, bcpm_user = make_user(db, "bam"), make_user(db, "bcpm")
    db.commit()
    return dict(
        db=db, claim=claim, transaction=transaction,
        bam=principal_for(bam_user, Role.BAM), bcpm=principal_for(bcpm_user, Role.BCPM),
        bam_user=bam_user,
    )


def ingest(world, content, *, actor="bam", attest=False, key=None):
    connector = FilePaymentStatusConnector(content, filename="export.csv")
    return PaymentIngestService(world["db"], actor=world[actor]).ingest(
        connector, attest=attest, idempotency_key=key
    )


def reload(world, row):
    world["db"].expire_all()
    return world["db"].get(type(row), row.id)


# --- the factory ---------------------------------------------------------------------------
def test_live_mode_does_not_exist_and_says_so():
    with pytest.raises(LiveModeUnavailable, match="officially approved"):
        get_connector("live")
    assert isinstance(get_connector("mock"), MockPaymentConnector)
    assert isinstance(get_connector(SourceMode.FILE_IMPORT, content=b"x"), FilePaymentStatusConnector)


def test_no_connector_vouches_for_payments_by_itself():
    assert MockPaymentConnector.self_authenticating is False
    assert FilePaymentStatusConnector.self_authenticating is False


def test_unsupported_operations_say_so_instead_of_returning_nothing():
    mock = MockPaymentConnector()
    for call in (mock.fetch_workers, mock.fetch_activities, mock.fetch_claims, mock.fetch_approvals,
                 mock.reconcile_payments, lambda: mock.submit_authorized_records([])):
        with pytest.raises(NotSupported):
            call()
    assert "SYNTHETIC" in mock.health_check().detail


# --- file parsing ------------------------------------------------------------------------------
def test_a_valid_file_parses_to_normalised_records():
    connector = FilePaymentStatusConnector(
        csv("bank_success,e-1,CLM-1,UTR-1,300.50,2026-03-05T10:00:00+05:30,,"), filename="x.csv"
    )
    (record,) = connector.fetch_payment_status()
    assert record.event_type is PaymentEventType.BANK_SUCCESS
    assert record.amount_paise == 30050 and record.occurred_at.utcoffset().total_seconds() == 19800
    assert len(connector.checksum) == 64


@pytest.mark.parametrize(
    "content, message",
    [
        (b"", "missing columns"),
        (b"event_type,external_event_id\n", "no data rows"),
        (b"event_type,external_event_id,surprise\nbank_success,e1,x\n", "unknown columns: surprise"),
        (csv("teleported,e-1,CLM-1,,,,,"), "unknown event_type"),
        (csv("bank_success,,CLM-1,,,,,"), "external_event_id is required"),
        (csv("bank_success,e-1,,,,,,"), "needs claim_number or transaction_reference"),
        (csv("bank_success,e-1,CLM-1,,12.345,,,"), "more than two decimal places"),
        (csv("bank_success,e-1,CLM-1,,-5,,,"), "zero or more"),
        (csv("bank_success,e-1,CLM-1,,abc,,,"), "not a number"),
        (csv("bank_success,e-1,CLM-1,,,2026-03-05T10:00:00,,"), "needs a UTC offset"),
        (csv("bank_success,e-1,CLM-1,,,yesterday,,"), "not an ISO date-time"),
        (csv("bank_success,e-1,CLM-1,,,,,", "bank_failure,e-1,CLM-1,,,,,"), "duplicate external_event_id"),
        (b"\xff\xfe\x00bad", "UTF-8"),
    ],
)
def test_bad_files_are_refused_with_a_clear_reason(content, message):
    connector = FilePaymentStatusConnector(content)
    with pytest.raises(InvalidFile, match=message):
        list(connector.fetch_payment_status())
    assert connector.health_check().ok is False


def test_one_bad_row_refuses_the_whole_file_and_lists_every_problem():
    connector = FilePaymentStatusConnector(
        csv("bank_success,e-1,CLM-1,,,,,", "teleported,e-2,CLM-1,,,,,", "bank_success,,CLM-1,,,,,")
    )
    with pytest.raises(InvalidFile) as error:
        list(connector.fetch_payment_status())
    assert "row 3" in str(error.value) and "row 4" in str(error.value)


def test_formula_cells_are_kept_as_text_not_executed():
    connector = FilePaymentStatusConnector(csv('bank_failure,e-1,CLM-1,UTR-1,,,F1,"=cmd|\'/c calc\'!A1"'))
    (record,) = connector.fetch_payment_status()
    assert record.failure_reason == "=cmd|'/c calc'!A1"  # inert data; never evaluated by us


# --- mock: simulated, never real ----------------------------------------------------------------------
def test_mock_payments_run_end_to_end_but_can_never_be_confirmed(db):
    worker = make_worker(db)
    claim = make_claim(db, worker, approved_amount_paise=20000)
    batch = create_mock_payment_batch(db, [claim])
    db.commit()
    result = PaymentIngestService(db, actor=None).ingest(MockPaymentConnector(claim_numbers=[claim.claim_number]))
    transaction = db.scalar(sa.select(models.PaymentTransaction).where(models.PaymentTransaction.claim_id == claim.id))
    db.refresh(claim)
    db.refresh(transaction)
    assert result.status == "success" and result.accepted == 6 and result.confirmed_payments == 0
    assert batch.source_mode == "mock" and transaction.source_mode == "mock"
    assert transaction.status == "processing"  # the simulated "success" is an event, not a payment
    assert transaction.confirmation_source == "none"
    assert claim.paid_amount_paise == 0  # approved and "paid" in a demo is still not paid
    events = list(db.scalars(sa.select(models.PaymentStatusEvent)))
    assert len(events) == 6 and not any(e.is_authoritative for e in events)
    assert all("SYNTHETIC" in str(e.payload) for e in events)


def test_a_mock_failure_is_shown_with_its_reason_and_replaying_changes_nothing(db):
    claim = make_claim(db, approved_amount_paise=20000)
    create_mock_payment_batch(db, [claim])
    db.commit()
    connector = MockPaymentConnector(outcome="failure", claim_numbers=[claim.claim_number])
    first = PaymentIngestService(db, actor=None).ingest(connector)
    second = PaymentIngestService(db, actor=None).ingest(connector)
    transaction = db.scalar(sa.select(models.PaymentTransaction))
    db.refresh(transaction)
    assert transaction.status == "failed" and transaction.failure_code == "MOCK_ACCOUNT_CLOSED"
    assert "SYNTHETIC" in transaction.failure_reason
    assert (first.accepted, first.duplicates) == (6, 0) and (second.accepted, second.duplicates) == (0, 6)


def test_mock_data_cannot_alter_a_real_payment(world):
    claim_number = world["claim"].claim_number
    # A mock feed that happens to name the same claim and reference as a real file-import payment.
    connector = MockPaymentConnector(claim_numbers=[claim_number])
    result = PaymentIngestService(world["db"], actor=None).ingest(connector)
    transaction = reload(world, world["transaction"])
    assert transaction.status == "submitted" and transaction.confirmation_source == "none"
    assert result.accepted == 4  # claim-level events (sent_to_fams ...) are recorded
    assert result.rejected == 2  # those that need a payment of the *mock* mode are refused
    assert reload(world, world["claim"]).paid_amount_paise == 0


def test_mock_data_cannot_be_attested(world):
    with pytest.raises(IngestRefused, match="mock data never can"):
        PaymentIngestService(world["db"], actor=world["bam"]).ingest(MockPaymentConnector(), attest=True)


def test_a_mock_batch_needs_an_approved_amount(db):
    unapproved = make_claim(db)
    with pytest.raises(ValueError, match="no approved amount"):
        create_mock_payment_batch(db, [unapproved])


# --- files: evidence until a person attests ---------------------------------------------------------------------
def test_an_unattested_file_records_a_success_but_does_not_confirm_payment(world):
    result = ingest(world, csv(f"bank_success,e-1,{world['claim'].claim_number},UTR-1,300,,,"))
    assert result.accepted == 1 and result.confirmed_payments == 0
    transaction = reload(world, world["transaction"])
    assert transaction.status == "submitted" and transaction.confirmation_source == "none"
    assert reload(world, world["claim"]).paid_amount_paise == 0
    event = world["db"].scalar(sa.select(models.PaymentStatusEvent))
    assert event.event_type == "bank_success" and event.is_authoritative is False
    assert event.attested_by_user_id is None


def test_an_attested_file_confirms_the_payment_and_names_the_officer(world):
    result = ingest(world, csv(f"bank_success,e-1,{world['claim'].claim_number},UTR-1,300,2026-03-05T10:00:00+05:30,,"),
                    attest=True)
    assert result.confirmed_payments == 1
    transaction = reload(world, world["transaction"])
    assert transaction.status == "success"
    assert transaction.confirmation_source == "attested_file_import"
    assert transaction.confirmed_by_user_id == world["bam_user"].id and transaction.confirmed_at is not None
    assert reload(world, world["claim"]).paid_amount_paise == 30000
    event = world["db"].scalar(sa.select(models.PaymentStatusEvent))
    assert event.is_authoritative and event.attested_by_user_id == world["bam_user"].id


def test_importing_and_attesting_are_separate_permissions(world):
    from asha_shahayak.auth.permissions import Permission

    importer = Principal(
        username="importer", role=Role.BAM, auth_method="bearer", user_id=world["bam_user"].id,
        permissions=frozenset({Permission.AUTH_SELF, Permission.PAYMENTS_IMPORT}),  # no attest
    )
    world["importer"] = importer
    content = csv(f"bank_success,e-1,{world['claim'].claim_number},UTR-1,300,,,")
    with pytest.raises(IngestRefused, match="attest"):
        ingest(world, content, actor="importer", attest=True)
    # Without attesting they may import; it records evidence and confirms nothing.
    assert ingest(world, content, actor="importer").confirmed_payments == 0


def test_an_officer_without_the_import_permission_cannot_import_at_all(world):
    with pytest.raises(IngestRefused, match="permission to import"):
        ingest(world, csv("bank_success,e-1,x,UTR-1,,,,"), actor="bcpm")
    with pytest.raises(IngestRefused, match="permission to import"):
        ingest(world, csv("bank_success,e-1,x,UTR-1,,,,"), actor="bcpm", attest=True)
    assert world["db"].scalar(sa.select(sa.func.count()).select_from(models.IntegrationLog)) == 0


def test_a_real_file_import_needs_a_signed_in_person(world):
    connector = FilePaymentStatusConnector(csv("bank_success,e-1,x,UTR-1,,,,"))
    with pytest.raises(IngestRefused, match="signed-in person"):
        PaymentIngestService(world["db"], actor=None).ingest(connector)


def test_re_uploading_the_same_file_is_idempotent(world):
    content = csv(f"bank_success,e-1,{world['claim'].claim_number},UTR-1,300,,,")
    first = ingest(world, content, attest=True)
    again = ingest(world, content, attest=True)
    assert (first.accepted, first.duplicates) == (1, 0) and (again.accepted, again.duplicates) == (0, 1)
    assert reload(world, world["claim"]).paid_amount_paise == 30000  # not 60000
    assert world["db"].scalar(sa.select(sa.func.count()).select_from(models.PaymentStatusEvent)) == 1
    logs = list(world["db"].scalars(sa.select(models.IntegrationLog)))
    assert len(logs) == 2 and len({log.source_checksum for log in logs}) == 1  # same file recognised


def test_an_idempotency_key_replays_the_earlier_result_without_reprocessing(world):
    content = csv(f"bank_success,e-1,{world['claim'].claim_number},UTR-1,300,,,")
    first = ingest(world, content, attest=True, key="batch-2026-03")
    replay = ingest(world, content, attest=True, key="batch-2026-03")
    assert replay.replayed is True and replay.log_id == first.log_id and replay.accepted == first.accepted
    assert world["db"].scalar(sa.select(sa.func.count()).select_from(models.IntegrationLog)) == 1


def test_failure_and_return_events_carry_their_reason_and_never_count_as_paid(world):
    claim_number = world["claim"].claim_number
    ingest(world, csv(f"bank_failure,e-1,{claim_number},UTR-1,,,ACC_CLOSED,Account closed"), attest=True)
    transaction = reload(world, world["transaction"])
    assert transaction.status == "failed" and transaction.failure_code == "ACC_CLOSED"
    assert transaction.failure_reason == "Account closed" and transaction.confirmation_source == "none"
    assert reload(world, world["claim"]).paid_amount_paise == 0


def test_a_reversal_takes_a_confirmed_payment_back_out_of_the_paid_total(world):
    claim_number = world["claim"].claim_number
    ingest(world, csv(f"bank_success,e-1,{claim_number},UTR-1,300,,,"), attest=True)
    assert reload(world, world["claim"]).paid_amount_paise == 30000
    ingest(world, csv(f"payment_reversed,e-2,{claim_number},UTR-1,300,,,"), attest=True)
    assert reload(world, world["transaction"]).status == "reversed"
    assert reload(world, world["claim"]).paid_amount_paise == 0


def test_partial_payments_add_up_only_when_confirmed(world):
    db, claim = world["db"], world["claim"]
    second = add(db, models.PaymentTransaction, claim_id=claim.id, worker_id=claim.worker_id, amount_paise=10000,
                 source_mode="file_import", transaction_reference="UTR-2", status="submitted")
    db.commit()
    ingest(world, csv(f"bank_success,e-1,{claim.claim_number},UTR-1,300,,,",
                      f"bank_success,e-2,{claim.claim_number},UTR-2,100,,,"), attest=True)
    assert reload(world, claim).paid_amount_paise == 40000  # 300 + 100 rupees
    assert confirmed_paid_paise(db, claim.id) == 40000 and reload(world, second).status == "success"


def test_rows_that_match_nothing_are_rejected_individually_and_the_rest_kept(world):
    claim_number = world["claim"].claim_number
    result = ingest(world, csv(
        f"bank_success,e-1,{claim_number},UTR-1,300,,,",
        "bank_success,e-2,CLM-DOES-NOT-EXIST,UTR-9,,,,",
        f"bank_success,e-3,{claim_number},NO-SUCH-REF,,,,",
        f"bank_failure,e-4,{claim_number},UTR-1,,,,",  # fine: the same payment, reported again
    ), attest=True)
    assert result.status == "partial" and (result.accepted, result.rejected) == (2, 2)
    assert any("CLM-DOES-NOT-EXIST" in e for e in result.errors)
    assert any("NO-SUCH-REF" in e for e in result.errors)
    assert reload(world, world["claim"]).paid_amount_paise in (0, 30000)


def test_a_reference_belonging_to_another_claim_is_refused(world):
    other = make_claim(world["db"], approved_amount_paise=5000)
    world["db"].commit()
    result = ingest(world, csv(f"bank_success,e-1,{other.claim_number},UTR-1,,,,"), attest=True)
    assert result.rejected == 1 and "different claim" in result.errors[0]
    assert reload(world, world["transaction"]).confirmation_source == "none"


def test_a_malformed_file_is_logged_as_failed_and_changes_nothing(world):
    result = ingest(world, b"event_type\nbank_success\n")
    assert result.status == "failed" and "missing columns" in result.errors[0]
    log = world["db"].scalar(sa.select(models.IntegrationLog))
    assert log.status == "failed" and log.error_code == "invalid_file" and log.finished_at is not None
    assert world["db"].scalar(sa.select(sa.func.count()).select_from(models.PaymentStatusEvent)) == 0


def test_every_import_is_logged_and_audited_without_the_file_contents(world):
    ingest(world, csv(f"bank_success,e-1,{world['claim'].claim_number},UTR-1,300,,,"), attest=True)
    log = world["db"].scalar(sa.select(models.IntegrationLog))
    assert (log.connector, log.mode, log.direction, log.status) == (
        "file_payment_status", "file_import", "inbound", "success")
    assert (log.records_received, log.records_accepted, log.records_rejected) == (1, 1, 0)
    assert log.actor_user_id == world["bam_user"].id and log.detail["attested"] is True
    audit = world["db"].scalar(sa.select(models.AuditEvent).where(models.AuditEvent.action == "payments.import"))
    assert audit.actor_user_id == world["bam_user"].id
    assert "UTR-1" not in str(audit.detail) and "UTR-1" not in str(log.detail)


def test_a_database_constraint_still_stops_a_mistaken_confirmation(db):
    """Belt and braces: even if ingest had a bug, the schema refuses mock-as-real."""
    claim = make_claim(db, approved_amount_paise=1000)
    db.commit()
    with pytest.raises(sa.exc.IntegrityError):
        add(db, models.PaymentTransaction, claim_id=claim.id, worker_id=claim.worker_id, amount_paise=1000,
            source_mode="mock", status="success", confirmation_source="reconciliation",
            confirmed_at=datetime.now(timezone.utc))
    db.rollback()


# --- the HTTP endpoint ----------------------------------------------------------------------------------------
@pytest.fixture
async def api(settings, make_user):
    from httpx import ASGITransport, AsyncClient

    from asha_shahayak.api import app
    from asha_shahayak.config import get_settings
    from asha_shahayak.db.engine import session_scope

    from .conftest import TEST_PASSWORD

    users = {"bam": make_user(Role.BAM), "bcpm": make_user(Role.BCPM), "asha": make_user(Role.ASHA, asha_id="A-1")}
    with session_scope(settings) as db:
        worker = make_worker(db)
        claim = make_claim(db, worker, approved_amount_paise=30000)
        add(db, models.PaymentTransaction, claim_id=claim.id, worker_id=worker.id, amount_paise=30000,
            source_mode="file_import", transaction_reference="UTR-1", status="submitted")
        number = claim.claim_number
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            headers = {}
            for role, username in users.items():
                token = (await client.post("/api/v1/auth/login",
                         json={"username": username, "password": TEST_PASSWORD})).json()["access_token"]
                headers[role] = {"authorization": f"Bearer {token}"}
            yield client, headers, number
    finally:
        app.dependency_overrides.clear()


async def test_endpoint_imports_and_attests_for_an_authorised_officer(api, settings):
    client, headers, number = api
    body = csv(f"bank_success,e-1,{number},UTR-1,300,,,")
    response = await client.post("/api/v1/payments/import", headers=headers["bam"],
                                 data={"attest": "true"}, files={"file": ("e.csv", body, "text/csv")})
    assert response.status_code == 200, response.text
    assert response.json()["confirmed_payments"] == 1 and response.json()["status"] == "success"
    again = await client.post("/api/v1/payments/import", headers=headers["bam"],
                              data={"attest": "true"}, files={"file": ("e.csv", body, "text/csv")})
    assert again.json()["duplicates"] == 1 and again.json()["confirmed_payments"] == 0


async def test_endpoint_without_attest_does_not_confirm(api, settings):
    client, headers, number = api
    response = await client.post("/api/v1/payments/import", headers=headers["bam"],
                                 files={"file": ("e.csv", csv(f"bank_success,e-1,{number},UTR-1,300,,,"), "text/csv")})
    assert response.status_code == 200 and response.json()["confirmed_payments"] == 0


async def test_endpoint_permissions(api):
    client, headers, number = api
    body = {"file": ("e.csv", csv(f"bank_success,e-1,{number},UTR-1,300,,,"), "text/csv")}
    assert (await client.post("/api/v1/payments/import", files=body)).status_code == 401
    assert (await client.post("/api/v1/payments/import", headers=headers["asha"], files=body)).status_code == 403
    assert (await client.post("/api/v1/payments/import", headers=headers["bcpm"], files=body)).status_code == 403
    assert (await client.post("/api/v1/payments/import", headers=headers["bam"], data={"attest": "true"},
                              files=body)).status_code == 200


async def test_endpoint_reports_a_bad_file_as_422_with_the_reason(api):
    client, headers, _ = api
    response = await client.post("/api/v1/payments/import", headers=headers["bam"],
                                 files={"file": ("e.csv", b"event_type\nx\n", "text/csv")})
    assert response.status_code == 422 and "missing columns" in str(response.json()["detail"])
    assert (await client.post("/api/v1/payments/import", headers=headers["bam"], data={"x": "1"})).status_code == 422
    huge = b"a" * (5 * 1024 * 1024 + 1)
    assert (await client.post("/api/v1/payments/import", headers=headers["bam"],
                              files={"file": ("e.csv", huge, "text/csv")})).status_code == 413
