"""The platform schema: migrations, and the constraints that protect payment data.

Runs on SQLite always, and on PostgreSQL too when ASHA_TEST_DATABASE_URL is set. Every
test goes through the real Alembic migrations, so the triggers are exercised as shipped.
"""

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from asha_shahayak.db import models
from asha_shahayak.db.base import Base
from asha_shahayak.db.engine import get_engine
from asha_shahayak.db.enums import (
    EXTERNALLY_EVIDENCED_CLAIM_STATUSES,
    INTERNAL_CLAIM_STATUSES,
    ClaimStatus,
)
from asha_shahayak.migrations import alembic_config

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
ALL_TABLES = {
    "users", "auth_sessions", "audit_events", "workers", "activities", "incentive_heads",
    "activity_head_mappings", "rate_card_versions", "claims", "claim_items",
    "verification_records", "approval_history", "integration_logs", "payment_batches",
    "payment_transactions", "payment_status_events", "reconciliation_records",
    "grievances", "grievance_events",
    # 0007: government integration layer
    "integration_connectors", "connector_status_history", "connector_credentials_metadata",
    "connector_sync_runs", "connector_sync_cursors", "external_system_references",
    "worker_identity_mappings", "facility_identity_mappings", "external_activity_records",
    "external_claim_records", "payment_event_ledger", "integration_webhook_events",
    "integration_raw_payloads", "payment_reconciliation_records", "integration_error_logs",
    "state_connector_configurations", "scheme_mappings", "data_provenance_records",
    # 0008: sync queue, dead letters, event details, reconciliation review
    "payment_event_details", "sync_jobs", "dead_letter_items", "reconciliation_review_items",
    # 0010: photo claims
    "photo_claim_submissions", "form_activity_aliases",
}


# --- factories -----------------------------------------------------------------------
def add(db: Session, model, **fields):
    row = model(**fields)
    db.add(row)
    db.flush()
    return row


def make_user(db, role="bcpm", **kw):
    kw.setdefault("username", f"u-{uuid.uuid4().hex[:10]}")
    return add(db, models.User, password_hash="x", role=role, **kw)


def make_worker(db, **kw):
    kw.setdefault("asha_id", f"ASHA-{uuid.uuid4().hex[:8]}")
    kw.setdefault("state_code", "UP")
    return add(db, models.Worker, full_name="Test Worker", **kw)


def make_audit(db):
    return add(db, models.AuditEvent, action="test.action", outcome="success")


def make_head(db, **kw):
    kw.setdefault("code", f"H-{uuid.uuid4().hex[:8]}")
    return add(db, models.IncentiveHead, name="Head", scheme_code="NHM", state_code="UP", **kw)


def make_rate(db, head, approver=None, **kw):
    fields = dict(
        incentive_head_id=head.id, version_no=1, rate_amount_paise=10000, rate_type="per_unit",
        effective_from=date(2026, 1, 1), source_type="sample_only", status="draft",
    )
    if kw.get("status", "draft") != "draft":
        fields.update(approved_by_user_id=(approver or make_user(db)).id, approved_at=NOW)
    fields.update(kw)
    return add(db, models.RateCardVersion, **fields)


def make_claim(db, worker=None, **kw):
    worker = worker or make_worker(db)
    fields = dict(claim_number=f"CLM-{uuid.uuid4().hex[:10]}", worker_id=worker.id, state_code="UP",
                  period_year=2026, period_month=3, claim_source="asha_submitted")
    fields.update(kw)
    return add(db, models.Claim, **fields)


def make_activity(db, worker=None, **kw):
    worker = worker or make_worker(db)
    fields = dict(worker_id=worker.id, activity_type="immunization", activity_date=date(2026, 3, 5),
                  period_year=2026, period_month=3, source_system="official_csv",
                  dedup_key=uuid.uuid4().hex)
    fields.update(kw)
    return add(db, models.Activity, **fields)


def make_item(db, claim, head, rate, activity=None, **kw):
    fields = dict(claim_id=claim.id, incentive_head_id=head.id, rate_card_version_id=rate.id,
                  activity_id=activity.id if activity else None, quantity=1, unit_rate_paise=10000,
                  calculated_amount_paise=10000, is_official_rate=False,
                  calculation_evidence={"formula": "rate x quantity"})
    fields.update(kw)
    return add(db, models.ClaimItem, **fields)


def make_transaction(db, claim, **kw):
    fields = dict(claim_id=claim.id, worker_id=claim.worker_id, amount_paise=10000,
                  source_mode="file_import")
    fields.update(kw)
    return add(db, models.PaymentTransaction, **fields)


def rejected(db: Session, change, errors=(IntegrityError,)) -> None:
    """The database must refuse `change()`.

    Everything created so far is committed first, so the rollback after the refusal
    discards only the refused change and not the rows the test set up.
    """
    db.commit()
    with pytest.raises(errors):
        change()
        db.flush()
    db.rollback()


# --- migrations ---------------------------------------------------------------------------
def test_migrations_create_every_table_at_the_head_revision(db):
    inspector = sa.inspect(db.get_bind())
    assert set(inspector.get_table_names()) - {"alembic_version"} == ALL_TABLES
    assert db.scalar(sa.text("select version_num from alembic_version")) == "0010"


def test_models_and_migrations_have_not_drifted(db):
    """If a model changes without a migration (or the reverse), this reports the difference."""
    context = MigrationContext.configure(db.connection(), opts={"compare_type": True})
    assert compare_metadata(context, Base.metadata) == []


def test_downgrade_to_empty_and_upgrade_again(db_settings):
    from asha_shahayak.db.engine import ensure_schema

    ensure_schema(db_settings)
    config = alembic_config(db_settings)
    command.downgrade(config, "base")
    left = set(sa.inspect(get_engine(db_settings)).get_table_names()) - {"alembic_version"}
    assert left == set()
    command.upgrade(config, "head")
    assert ALL_TABLES <= set(sa.inspect(get_engine(db_settings)).get_table_names())


def test_migrating_twice_is_a_no_op(db_settings):
    from asha_shahayak.db.engine import run_migrations

    run_migrations(db_settings)
    run_migrations(db_settings)  # nothing to do, and no error


def test_existing_chatbot_tables_in_the_same_file_survive_migration(tmp_path):
    """The platform tables share the SQLite file the chatbot already uses."""
    import sqlite3

    from asha_shahayak.complaints import ComplaintStore
    from asha_shahayak.db.engine import run_migrations
    from asha_shahayak.ledger import Ledger
    from asha_shahayak.status import StatusStore
    from asha_shahayak.storage import IntakeStore

    from .conftest import make_settings

    settings = make_settings(tmp_path)
    IntakeStore(settings.database_path).save_or_get(source="sms", external_message_id="m1", payload_json="{}")
    Ledger(settings.database_path).append({"k": "v"})
    ComplaintStore(settings.database_path).create("c1", "r1", "draft")
    StatusStore(settings.database_path).import_csv(
        b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\nA-1,march,v,1,2,paid,\n"
    )
    run_migrations(settings)
    with sqlite3.connect(settings.database_path) as db:
        tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        assert {"intake_requests", "ledger_entries", "complaints", "officer_status"} <= tables
        assert ALL_TABLES <= tables
        assert db.execute("select count(*) from intake_requests").fetchone()[0] == 1
        assert db.execute("select count(*) from officer_status").fetchone()[0] == 1


def test_offline_sql_can_be_generated_for_postgresql(tmp_path, capsys):
    """`alembic upgrade head --sql` works without a server (for DBAs who review DDL)."""
    from .conftest import make_settings

    settings = make_settings(tmp_path, database_url="postgresql+psycopg://u:p@localhost/db")
    command.upgrade(alembic_config(settings), "head", sql=True)
    sql = capsys.readouterr().out
    assert "CREATE TABLE workers" in sql and "CREATE TRIGGER audit_events_append_only" in sql
    assert "UUID" in sql and "JSONB" in sql and "p@localhost" not in sql


def test_claim_status_vocabulary_separates_internal_from_externally_evidenced():
    assert INTERNAL_CLAIM_STATUSES | EXTERNALLY_EVIDENCED_CLAIM_STATUSES == set(ClaimStatus)
    assert not INTERNAL_CLAIM_STATUSES & EXTERNALLY_EVIDENCED_CLAIM_STATUSES
    # Approval states are internal. Only events from payment systems are not.
    assert ClaimStatus.MOIC_APPROVED in INTERNAL_CLAIM_STATUSES
    assert ClaimStatus.BANK_SUCCESS in EXTERNALLY_EVIDENCED_CLAIM_STATUSES


def test_no_table_stores_aadhaar_phone_or_full_account_numbers(db):
    banned = ("aadhaar", "aadhar", "phone", "mobile_number", "account_number", "ifsc", "pan")
    columns = {
        f"{table}.{column['name']}"
        for table in sa.inspect(db.get_bind()).get_table_names()
        for column in sa.inspect(db.get_bind()).get_columns(table)
    }
    # Only the legacy-style hashed/masked forms are allowed.
    allowed = {"workers.mobile_hash", "workers.mobile_masked", "workers.bank_account_masked"}
    offending = {c for c in columns if any(word in c.lower() for word in banned)} - allowed
    assert offending == set()


# --- types ------------------------------------------------------------------------------------
def test_datetimes_round_trip_as_aware_utc(db):
    user = make_user(db, locked_until=NOW)
    db.commit()
    db.expire_all()
    stored = db.get(models.User, user.id).locked_until
    assert stored == NOW and stored.tzinfo is not None and stored.utcoffset() == timedelta(0)


def test_naive_datetimes_are_refused(db):
    with pytest.raises(sa.exc.StatementError, match="naive datetime refused"):
        make_user(db, locked_until=datetime(2026, 1, 1))
    db.rollback()


def test_non_utc_input_is_stored_as_the_same_instant(db):
    ist = timezone(timedelta(hours=5, minutes=30))
    user = make_user(db, locked_until=datetime(2026, 12, 4, 15, 30, tzinfo=ist))
    db.commit()
    db.expire_all()
    assert db.get(models.User, user.id).locked_until == datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)


# --- users and workers --------------------------------------------------------------------------
def test_usernames_are_unique_lowercase_and_roles_are_a_closed_set(db):
    make_user(db, username="same-name")
    rejected(db, lambda: make_user(db, username="same-name"))
    rejected(db, lambda: make_user(db, username="MixedCase"))
    rejected(db, lambda: make_user(db, role="superuser"))
    rejected(db, lambda: make_user(db, role="asha"))  # an ASHA account must name her ASHA ID


def test_a_worker_is_unique_per_state_and_registration_status_is_validated(db):
    make_worker(db, asha_id="ASHA-1", state_code="UP")
    make_worker(db, asha_id="ASHA-1", state_code="RJ")  # same ID in another state is fine
    rejected(db, lambda: make_worker(db, asha_id="ASHA-1", state_code="UP"))
    rejected(db, lambda: make_worker(db, registration_status="approved"))
    rejected(db, lambda: make_worker(db, bank_verification_status="maybe"))


def test_worker_defaults_are_safe(db):
    worker = make_worker(db)
    assert worker.registration_status == "pending" and worker.bank_verification_status == "unverified"
    assert worker.is_active is True and isinstance(worker.id, uuid.UUID)


# --- activities ----------------------------------------------------------------------------------
def test_one_canonical_activity_per_real_world_event_but_duplicates_keep_their_evidence(db):
    worker = make_worker(db)
    first = make_activity(db, worker, dedup_key="k1", source_system="official_csv")
    rejected(db, lambda: make_activity(db, worker, dedup_key="k1", source_system="manual_entry"))
    second_source = make_activity(
        db, worker, dedup_key="k1", source_system="manual_entry", duplicate_of_id=first.id
    )
    assert second_source.duplicate_of_id == first.id


def test_activity_checks(db):
    worker = make_worker(db)
    for year, month in ((2026, 0), (2026, 13), (1999, 3), (2101, 3)):
        rejected(db, lambda y=year, m=month: make_activity(db, worker, period_year=y, period_month=m))
    rejected(db, lambda: make_activity(db, worker, activity_type="shopping"))
    rejected(db, lambda: make_activity(db, worker, source_system="rumour"))
    make_activity(db, worker, source_system="official_api", external_ref="ek-1")
    rejected(db, lambda: make_activity(db, worker, source_system="official_api", external_ref="ek-1"))
    me = make_activity(db, worker)
    rejected(db, lambda: setattr(me, "duplicate_of_id", me.id))


def test_length_limits_are_enforced_by_postgresql_but_not_by_sqlite(db):
    """VARCHAR(n) is a real limit on PostgreSQL and only a hint on SQLite. Input length is
    therefore also bounded in the API's request models; this test records the difference."""
    worker = make_worker(db)
    long_ref = "x" * 300  # beneficiary_ref is VARCHAR(120)
    if db.get_bind().dialect.name == "postgresql":
        rejected(db, lambda: make_activity(db, worker, beneficiary_ref=long_ref), (DataError,))
    else:
        assert make_activity(db, worker, beneficiary_ref=long_ref).beneficiary_ref == long_ref


# --- incentive heads and rate cards -----------------------------------------------------------------
def test_an_active_mapping_must_be_approved_and_cite_authority(db):
    head = make_head(db)
    fields = dict(incentive_head_id=head.id, activity_type="immunization", authority_ref="GO 12/2026",
                  effective_from=date(2026, 1, 1))
    add(db, models.ActivityHeadMapping, status="draft", **fields)
    rejected(db, lambda: add(db, models.ActivityHeadMapping, status="active",
                             **{**fields, "effective_from": date(2026, 2, 1)}))
    approver = make_user(db)
    add(db, models.ActivityHeadMapping, status="active", approved_by_user_id=approver.id, approved_at=NOW,
        **{**fields, "effective_from": date(2026, 3, 1)})
    rejected(db, lambda: add(db, models.ActivityHeadMapping,
                             **{**fields, "authority_ref": None, "effective_from": date(2026, 4, 1)}))


def test_rate_card_rules(db):
    head = make_head(db)
    make_rate(db, head, version_no=1)
    rejected(db, lambda: make_rate(db, head, version_no=1))  # versions are unique per head
    rejected(db, lambda: make_rate(db, head, version_no=2, rate_amount_paise=-1))
    rejected(db, lambda: make_rate(db, head, version_no=3, rate_type="per_moon"))
    rejected(db, lambda: make_rate(db, head, version_no=4, effective_to=date(2025, 1, 1)))
    # An "official" rate must say where it came from; a sample must not pretend to.
    rejected(db, lambda: make_rate(db, head, version_no=5, source_type="official", source_ref=None))
    make_rate(db, head, version_no=6, source_type="official", source_ref="GO 12/2026 para 4")
    # Nothing becomes active without a named approver.
    rejected(db, lambda: add(db, models.RateCardVersion, incentive_head_id=head.id, version_no=7,
                             rate_amount_paise=1, rate_type="per_unit", effective_from=date(2026, 1, 1),
                             source_type="sample_only", status="active"))


def test_an_active_rate_cannot_be_edited_only_retired(db):
    head = make_head(db)
    rate = make_rate(db, head, status="active")
    db.commit()
    for column, value in (
        ("rate_amount_paise", 99999), ("effective_from", date(2025, 1, 1)),
        ("rate_type", "flat_monthly"), ("source_type", "official"), ("version_no", 9),
    ):
        rejected(db, lambda c=column, v=value: setattr(rate, c, v))
    rejected(db, lambda: setattr(rate, "status", "draft"))  # cannot be un-approved
    db.refresh(rate)
    assert rate.rate_amount_paise == 10000 and rate.status == "active"

    rate.effective_to = date(2026, 12, 31)  # ending a rate is allowed
    rate.status = "retired"
    db.flush()
    assert db.get(models.RateCardVersion, rate.id).status == "retired"


def test_a_draft_rate_can_still_be_edited_and_deleted_but_an_active_one_cannot_be_deleted(db):
    head = make_head(db)
    draft = make_rate(db, head, version_no=1)
    draft.rate_amount_paise = 12345
    db.flush()
    db.delete(draft)
    db.flush()
    active = make_rate(db, head, version_no=2, status="active")
    rejected(db, lambda: db.delete(active))


# --- claims ---------------------------------------------------------------------------------------------
def test_claim_checks_and_idempotency_key(db):
    make_claim(db, idempotency_key="submit-1")
    rejected(db, lambda: make_claim(db, idempotency_key="submit-1"))
    rejected(db, lambda: make_claim(db, status="paid"))  # not a known state
    rejected(db, lambda: make_claim(db, period_month=13))
    rejected(db, lambda: make_claim(db, approved_amount_paise=-5))
    rejected(db, lambda: make_claim(db, claim_source="vibes"))
    fresh = make_claim(db)
    assert fresh.status == "claim_created" and fresh.paid_amount_paise == 0
    assert fresh.approved_amount_paise is None  # "not decided" is not "zero"


def test_two_claims_for_one_worker_and_month_are_allowed(db):
    worker = make_worker(db)
    make_claim(db, worker)
    make_claim(db, worker)  # e.g. a supplementary claim; duplicates are stopped at item level


def test_stale_claim_updates_fail_instead_of_overwriting(db_settings, db):
    claim = make_claim(db)
    db.commit()
    other = Session(get_engine(db_settings))
    try:
        mine = db.get(models.Claim, claim.id)
        theirs = other.get(models.Claim, claim.id)
        mine.approved_amount_paise = 100
        db.commit()
        theirs.approved_amount_paise = 999
        with pytest.raises(StaleDataError):
            other.commit()
    finally:
        other.rollback()
        other.close()


def test_the_same_activity_cannot_be_paid_twice_under_one_head(db):
    head, worker = make_head(db), make_worker(db)
    rate = make_rate(db, head)
    activity = make_activity(db, worker)
    claim_a, claim_b = make_claim(db, worker), make_claim(db, worker)
    first = make_item(db, claim_a, head, rate, activity)
    rejected(db, lambda: make_item(db, claim_b, head, rate, activity))
    first.status = "cancelled"
    db.flush()
    make_item(db, claim_b, head, rate, activity)  # fine once the first was cancelled
    other_head = make_head(db)
    make_item(db, claim_a, other_head, make_rate(db, other_head), activity)  # different head: allowed


def test_claim_items_need_evidence_and_valid_numbers(db):
    head = make_head(db)
    rate, claim = make_rate(db, head), make_claim(db)
    for empty in (None, {}, []):  # no evidence, an empty object, an empty list
        rejected(db, lambda e=empty: make_item(db, claim, head, rate, calculation_evidence=e))
    rejected(db, lambda: make_item(db, claim, head, rate, quantity=0))
    rejected(db, lambda: make_item(db, claim, head, rate, calculated_amount_paise=-1))
    rejected(db, lambda: make_item(db, claim, head, rate, status="maybe"))


# --- verification and approval -----------------------------------------------------------------------------
def test_a_rejection_or_return_must_carry_a_reason(db):
    claim, approver, audit = make_claim(db), make_user(db, "moic"), make_audit(db)
    base = dict(claim_id=claim.id, workflow_stage="moic_approval", approver_user_id=approver.id,
                approver_role="moic", previous_status="moic_approval_pending", audit_event_id=audit.id)
    rejected(db, lambda: add(db, models.ApprovalHistory, decision="reject", new_status="rejected", **base))
    rejected(db, lambda: add(db, models.ApprovalHistory, decision="return_for_correction",
                             new_status="returned_for_correction", **base))
    add(db, models.ApprovalHistory, decision="reject", new_status="rejected", reason="Voucher unsigned", **base)
    add(db, models.ApprovalHistory, decision="approve", new_status="moic_approved", **base)


def test_approval_history_needs_an_audit_event_and_known_statuses(db):
    claim, approver = make_claim(db), make_user(db, "moic")
    base = dict(claim_id=claim.id, workflow_stage="s", approver_user_id=approver.id, approver_role="moic",
                decision="approve", previous_status="moic_approval_pending", new_status="moic_approved")
    rejected(db, lambda: add(db, models.ApprovalHistory, audit_event_id=None, **base))
    rejected(db, lambda: add(db, models.ApprovalHistory, audit_event_id=uuid.uuid4(), **base))  # dangling
    audit = make_audit(db)
    rejected(db, lambda: add(db, models.ApprovalHistory, audit_event_id=audit.id, **{**base, "new_status": "paid"}))


def test_verification_record_needs_a_subject(db):
    verifier, audit = make_user(db, "anm"), make_audit(db)
    base = dict(verifier_user_id=verifier.id, verifier_role="anm", verification_type="voucher",
                decision="verified", audit_event_id=audit.id)
    rejected(db, lambda: add(db, models.VerificationRecord, **base))
    add(db, models.VerificationRecord, claim_id=make_claim(db).id, **base)


# --- append-only evidence ---------------------------------------------------------------------------------------
def test_evidence_tables_refuse_update_and_delete(db):
    claim, approver, audit = make_claim(db), make_user(db, "moic"), make_audit(db)
    history = add(db, models.ApprovalHistory, claim_id=claim.id, workflow_stage="s", approver_user_id=approver.id,
                  approver_role="moic", decision="approve", previous_status="moic_approval_pending",
                  new_status="moic_approved", audit_event_id=audit.id)
    verification = add(db, models.VerificationRecord, claim_id=claim.id, verifier_user_id=approver.id,
                       verifier_role="moic", verification_type="voucher", decision="verified",
                       audit_event_id=audit.id)
    event = add(db, models.PaymentStatusEvent, claim_id=claim.id, event_type="batch_created",
                source="test", source_mode="mock")
    grievance = add(db, models.Grievance, grievance_number="G-1", worker_id=claim.worker_id,
                    category="other", channel="web", description="d")
    gevent = add(db, models.GrievanceEvent, grievance_id=grievance.id, event_type="created")
    for row, column, value in (
        (audit, "action", "tampered"), (history, "decision", "reject"),
        (verification, "decision", "rejected"), (event, "source", "forged"),
        (gevent, "event_type", "closed"),
    ):
        rejected(db, lambda r=row, c=column, v=value: setattr(r, c, v))
        rejected(db, lambda r=row: db.delete(r))
        db.expire_all()
        assert db.get(type(row), row.id) is not None, f"{type(row).__name__} was deleted"


# --- payments: approved is not paid ---------------------------------------------------------------------------------
def test_a_mock_payment_can_never_be_confirmed(db):
    claim = make_claim(db)
    make_transaction(db, claim, source_mode="mock")  # created, unconfirmed: fine
    rejected(db, lambda: make_transaction(db, claim, source_mode="mock", status="success"))
    rejected(db, lambda: make_transaction(
        db, claim, source_mode="mock", confirmation_source="reconciliation", confirmed_at=NOW))
    rejected(db, lambda: make_transaction(
        db, claim, source_mode="mock", confirmation_source="attested_file_import",
        confirmed_by_user_id=make_user(db).id, confirmed_at=NOW))


def test_success_needs_someone_to_vouch_for_it(db):
    claim = make_claim(db)
    rejected(db, lambda: make_transaction(db, claim, status="success"))  # nobody vouches
    rejected(db, lambda: make_transaction(db, claim, status="success", confirmation_source="none"))


def test_a_file_import_is_confirmed_only_when_a_named_person_attests_it(db):
    claim, officer = make_claim(db), make_user(db, "bam")
    confirmed = dict(status="success", confirmation_source="attested_file_import", confirmed_at=NOW)
    rejected(db, lambda: make_transaction(db, claim, **confirmed))  # no attester
    rejected(db, lambda: make_transaction(db, claim, confirmed_by_user_id=officer.id,
                                          **{**confirmed, "confirmed_at": None}))  # no time
    ok = make_transaction(db, claim, confirmed_by_user_id=officer.id, **confirmed)
    assert ok.status == "success"
    # Attestation only makes sense for an imported file, never for a live or mock source.
    rejected(db, lambda: make_transaction(db, claim, source_mode="live", confirmed_by_user_id=officer.id, **confirmed))


def test_a_bank_or_pfms_response_is_only_possible_from_a_live_connector(db):
    claim = make_claim(db)
    for source in ("bank_response", "pfms_response"):
        rejected(db, lambda: make_transaction(db, claim, source_mode="file_import", status="success",
                                              confirmation_source=source, confirmed_at=NOW))
        make_transaction(db, claim, source_mode="live", status="success",
                         confirmation_source=source, confirmed_at=NOW)


def test_partial_payments_failures_and_reversals(db):
    claim = make_claim(db, approved_amount_paise=30000)
    officer = make_user(db, "bam")
    paid = dict(status="success", confirmation_source="attested_file_import", confirmed_at=NOW,
                confirmed_by_user_id=officer.id)
    first = make_transaction(db, claim, amount_paise=10000, transaction_reference="UTR-1", **paid)
    make_transaction(db, claim, amount_paise=10000, transaction_reference="UTR-2", **paid)
    make_transaction(db, claim, amount_paise=10000, status="failed", failure_code="ACC_CLOSED",
                     failure_reason="Account closed")
    reversal = make_transaction(db, claim, kind="reversal", reverses_transaction_id=first.id, amount_paise=10000)
    assert reversal.reverses_transaction_id == first.id
    rejected(db, lambda: make_transaction(db, claim, kind="reversal"))  # must name what it reverses
    rejected(db, lambda: make_transaction(db, claim, reverses_transaction_id=first.id))  # a payment can't
    rejected(db, lambda: make_transaction(db, claim, amount_paise=0))
    rejected(db, lambda: make_transaction(db, claim, transaction_reference="UTR-1", **paid))  # reused ref
    count = db.scalar(sa.select(sa.func.count()).select_from(models.PaymentTransaction)
                      .where(models.PaymentTransaction.claim_id == claim.id))
    assert count == 4


def test_the_same_reference_is_allowed_in_different_modes(db):
    claim = make_claim(db)
    make_transaction(db, claim, source_mode="mock", transaction_reference="REF-1")
    make_transaction(db, claim, source_mode="file_import", transaction_reference="REF-1")


def test_status_events_are_idempotent_per_source_and_mock_is_never_authoritative(db):
    claim, officer = make_claim(db), make_user(db, "bam")
    base = dict(claim_id=claim.id, event_type="bank_success", source="pfms_export")
    add(db, models.PaymentStatusEvent, source_mode="file_import", external_event_id="e-1", **base)
    rejected(db, lambda: add(db, models.PaymentStatusEvent, source_mode="file_import",
                             external_event_id="e-1", **base))  # replayed event
    add(db, models.PaymentStatusEvent, source_mode="file_import", external_event_id="e-1",
        **{**base, "source": "other_export"})  # same ID, different source: fine
    rejected(db, lambda: add(db, models.PaymentStatusEvent, source_mode="mock", is_authoritative=True, **base))
    rejected(db, lambda: add(db, models.PaymentStatusEvent, source_mode="file_import", is_authoritative=True, **base))
    add(db, models.PaymentStatusEvent, source_mode="file_import", is_authoritative=True,
        attested_by_user_id=officer.id, external_event_id="e-2", **base)
    add(db, models.PaymentStatusEvent, source_mode="live", is_authoritative=True, external_event_id="e-3", **base)
    rejected(db, lambda: add(db, models.PaymentStatusEvent, source_mode="mock", event_type="bank_success"))  # no subject
    rejected(db, lambda: add(db, models.PaymentStatusEvent, claim_id=claim.id, source="x",
                             source_mode="mock", event_type="paid_in_full"))


def test_batches_and_reconciliation_records(db):
    add(db, models.PaymentBatch, batch_number="B-1", state_code="UP", source_mode="mock")
    rejected(db, lambda: add(db, models.PaymentBatch, batch_number="B-1", state_code="UP", source_mode="mock"))
    rejected(db, lambda: add(db, models.PaymentBatch, batch_number="B-2", state_code="UP", source_mode="telepathy"))
    rejected(db, lambda: add(db, models.PaymentBatch, batch_number="B-3", state_code="UP",
                             source_mode="mock", total_amount_paise=-1))
    rejected(db, lambda: add(db, models.ReconciliationRecord, source="file"))  # nothing to reconcile
    claim = make_claim(db)
    record = add(db, models.ReconciliationRecord, claim_id=claim.id, source="file",
                 expected_amount_paise=10000, observed_amount_paise=9000, difference_paise=-1000,
                 status="amount_mismatch")
    assert record.difference_paise == -1000


# --- grievances and integration logs ------------------------------------------------------------------------------------
def test_grievance_rules(db):
    worker = make_worker(db)
    base = dict(worker_id=worker.id, category="missing_payment", channel="whatsapp_voice", description="d")
    add(db, models.Grievance, grievance_number="G-1", legacy_complaint_id="complaint-ASHA-1", **base)
    rejected(db, lambda: add(db, models.Grievance, grievance_number="G-2",
                             legacy_complaint_id="complaint-ASHA-1", **base))
    rejected(db, lambda: add(db, models.Grievance, grievance_number="G-3", status="resolved", **base))
    rejected(db, lambda: add(db, models.Grievance, grievance_number="G-4", feedback_rating=6, **base))
    rejected(db, lambda: add(db, models.Grievance, grievance_number="G-5", category="vibes",
                             **{k: v for k, v in base.items() if k != "category"}))
    add(db, models.Grievance, grievance_number="G-6", status="resolved", resolved_at=NOW,
        resolution_summary="Payment released on 3 March by the BAM", **base)
    grievance = add(db, models.Grievance, grievance_number="G-7", **base)
    rejected(db, lambda: add(db, models.GrievanceEvent, grievance_id=grievance.id, event_type="comment"))
    add(db, models.GrievanceEvent, grievance_id=grievance.id, event_type="comment", comment="Checking with ANM")


def test_integration_log_rules(db):
    base = dict(connector="mock_payment", operation="fetch_payment_status", mode="mock",
                direction="inbound", status="started", started_at=NOW)
    add(db, models.IntegrationLog, **base)
    rejected(db, lambda: add(db, models.IntegrationLog, **{**base, "finished_at": NOW - timedelta(seconds=1)}))
    rejected(db, lambda: add(db, models.IntegrationLog, **{**base, "records_rejected": -1}))
    rejected(db, lambda: add(db, models.IntegrationLog, **{**base, "mode": "quantum"}))
    add(db, models.IntegrationLog, idempotency_key="sync-1", **base)
    rejected(db, lambda: add(db, models.IntegrationLog, idempotency_key="sync-1", **base))
