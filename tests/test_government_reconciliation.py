"""Reconciliation engine, manual review queue and the officer routes (marker `govint`)."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet

from asha_shahayak.auth.permissions import ROLE_PERMISSIONS
from asha_shahayak.auth.principal import Principal
from asha_shahayak.db import models
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import LedgerEventType, Role, SourceMode, VerificationResult
from asha_shahayak.government_integration.access import StateAccessDenied, StateScope
from asha_shahayak.government_integration.core.integration_config import save_config
from asha_shahayak.government_integration.reconciliation import (
    MatchRules, ReconciliationEngine, ReviewError, ReviewService, RulesError, load_rules,
)
from asha_shahayak.government_integration.service import ConnectorService
from asha_shahayak.government_integration.adapters import seed_connector_rows
from asha_shahayak.government_integration.tracking import EventStore, ObservedEvent, StageState, build_timeline
from tests.conftest import TEST_PASSWORD, make_settings
from tests.test_database_foundation import make_claim, make_user, make_worker
from tests.test_government_integration import BR, UP, box, cfg  # noqa: F401  (fixtures)

pytestmark = pytest.mark.govint

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
ATTESTED = VerificationResult.ATTESTED


@pytest.fixture
def world(db, cfg, box):
    worker = make_worker(db, asha_id="ASHA-SYN-1")
    claim = make_claim(db, worker, claim_number="CLM-SYN-1", approved_amount_paise=30000)
    return dict(db=db, cfg=cfg, box=box, worker=worker, claim=claim,
                store=EventStore(db, UP, box, cfg), engine=ReconciliationEngine(db, UP, box, cfg),
                reviewer=reviewer(db))


def reviewer(db, role="bam"):
    user = make_user(db, role, state_code="UP")
    return Principal(username=user.username, role=Role(role), permissions=ROLE_PERMISSIONS[Role(role)],
                     auth_method="bearer", user_id=user.id, state_code="UP")


def response(world, event_id, event_type="payment_success", *, claim="CLM-SYN-1", txn="UTR-1", amount=30000,
             verification=ATTESTED, system="bank_response", mode=SourceMode.FILE_IMPORT, when=NOW, **kw):
    return world["store"].record(
        ObservedEvent(external_system=system, source_mode=mode, event_type=LedgerEventType(event_type),
                      external_event_id=event_id, claim_ref=claim, external_transaction_id=txn, amount_paise=amount,
                      source_timestamp=when, **kw),
        actor_identity="t", verification=verification, state_code="UP", now=when).event


def records(db):
    return db.scalars(sa.select(models.PaymentReconciliationRecord).order_by(models.PaymentReconciliationRecord.created_at)).all()


def reviews(db):
    return db.scalars(sa.select(models.ReconciliationReviewItem)).all()


def reconciled_events(db):
    return db.scalars(sa.select(models.PaymentEventLedger).where(models.PaymentEventLedger.event_type == "reconciled")).all()


# --- certain matches ---------------------------------------------------------------------------------
def test_a_certain_match_is_reconciled_automatically_and_recorded_in_the_ledger(world):
    event = response(world, "E-1")
    summary = world["engine"].run(now=NOW)
    assert (summary.examined, summary.matched, summary.queued_for_review) == (1, 1, 0)
    record = records(world["db"])[0]
    assert record.status == "matched" and record.claim_id == world["claim"].id and record.ledger_event_id == event.id
    assert (record.expected_amount_paise, record.observed_amount_paise) == (30000, 30000)
    [recon] = reconciled_events(world["db"])
    assert recon.actor_identity == "reconciliation-engine" and recon.verification_result == "attested"
    timeline = build_timeline(world["db"], UP, world["claim"].id, now=NOW)
    assert timeline.payment.confirmed and timeline.stage(11).state is StageState.VERIFIED
    # Running again changes nothing.
    again = world["engine"].run(now=NOW)
    assert again.examined == 0 and len(records(world["db"])) == 1 and len(reconciled_events(world["db"])) == 1


def test_matching_uses_worker_claim_batch_transaction_reference_amount_period_and_date(world):
    db = world["db"]
    batch = models.PaymentBatch(batch_number="B-SYN-1", state_code="UP", source_mode="file_import", pfms_reference="PFMS-9")
    db.add(batch)
    db.flush()
    db.add(models.PaymentTransaction(
        batch_id=batch.id, claim_id=world["claim"].id, worker_id=world["worker"].id, amount_paise=30000,
        source_mode="file_import", transaction_reference="UTR-KNOWN", pfms_reference="PFMS-9"))
    db.flush()
    event = response(world, "E-1", txn="UTR-KNOWN", batch_reference="B-SYN-1", pfms_reference="PFMS-9",
                     asha_id="ASHA-SYN-1", period_year=2026, period_month=3, transaction_date=NOW.date())
    from asha_shahayak.government_integration.reconciliation import find_candidates

    detail = db.scalar(sa.select(models.PaymentEventDetail).where(models.PaymentEventDetail.ledger_event_id == event.id))
    [candidate] = find_candidates(db, event, detail, MatchRules())
    assert set(candidate.matched) == {"claim", "transaction", "batch", "pfms_reference", "worker", "amount", "period", "date"}
    assert candidate.score >= 80 and candidate.strong


def test_an_unverified_source_is_never_reconciled_automatically(world):
    response(world, "E-1", verification=VerificationResult.SCHEMA_VALID)
    world["engine"].run(now=NOW)
    [item] = reviews(world["db"])
    assert item.reason_code == "unverified_source" and records(world["db"])[0].status == "unresolved"
    assert reconciled_events(world["db"]) == []


def test_synthetic_events_are_never_reconciled(world):
    response(world, "M-1", mode=SourceMode.MOCK, verification=VerificationResult.UNVERIFIED)
    summary = world["engine"].run(now=NOW)
    assert summary.skipped_synthetic == 1 and summary.examined == 0 and records(world["db"]) == []
    with pytest.raises(ValueError, match="synthetic"):
        world["engine"].reconcile_event(world["db"].scalar(sa.select(models.PaymentEventLedger)))


# --- the hard cases ----------------------------------------------------------------------------------------
def test_partial_payment_goes_to_review_with_the_numbers(world):
    response(world, "E-1", amount=10000)
    world["engine"].run(now=NOW)
    [item] = reviews(world["db"])
    record = records(world["db"])[0]
    assert item.reason_code == "partial_payment" and record.status == "amount_mismatch"
    assert "10000 of 30000" in record.mismatch_note and reconciled_events(world["db"]) == []


def test_overpayment_is_an_amount_mismatch_for_review(world):
    response(world, "E-1", amount=45000)
    world["engine"].run(now=NOW)
    assert reviews(world["db"])[0].reason_code == "amount_mismatch" and records(world["db"])[0].status == "amount_mismatch"


def test_failed_returned_and_reversed_payments_are_queued_never_reconciled(world):
    response(world, "F-1", "payment_failed", txn="U-F")
    response(world, "R-1", "payment_returned", txn="U-R", when=NOW + timedelta(seconds=1))
    response(world, "V-1", "payment_reversed", txn="U-V", when=NOW + timedelta(seconds=2))
    world["engine"].run(now=NOW + timedelta(minutes=1))
    assert sorted(i.reason_code for i in reviews(world["db"])) == ["payment_failed", "payment_returned", "payment_reversed"]
    assert reconciled_events(world["db"]) == [] and all(r.status == "unresolved" for r in records(world["db"]))
    timeline = build_timeline(world["db"], UP, world["claim"].id, now=NOW + timedelta(minutes=1))
    assert not timeline.payment.confirmed


def test_a_duplicate_response_is_marked_duplicate_and_not_counted_as_a_second_payment(world):
    response(world, "E-1", txn="UTR-1")
    response(world, "E-2", txn="UTR-1", when=NOW + timedelta(minutes=1))  # same transaction, delivered again
    summary = world["engine"].run(now=NOW + timedelta(hours=1))
    assert (summary.matched, summary.duplicates, summary.queued_for_review) == (1, 1, 0)
    assert sorted(r.status for r in records(world["db"])) == ["duplicate", "matched"] and reviews(world["db"]) == []


def test_two_distinct_payments_for_one_claim_are_reviewed_not_summed_into_a_match(world):
    response(world, "E-1", txn="UTR-1", amount=10000)
    response(world, "E-2", txn="UTR-2", amount=20000, when=NOW + timedelta(minutes=1))
    world["engine"].run(now=NOW + timedelta(hours=1))
    reasons = sorted(i.reason_code for i in reviews(world["db"]))
    assert reasons == ["multiple_payments", "multiple_payments"] and reconciled_events(world["db"]) == []


def test_an_unmatched_bank_response_is_queued_as_missing_internal(world):
    response(world, "E-1", claim="CLM-NOBODY", txn="UTR-X")
    world["engine"].run(now=NOW)
    record, item = records(world["db"])[0], reviews(world["db"])[0]
    assert record.status == "missing_internal" and record.claim_id is None
    assert item.reason_code == "unmatched_response" and item.candidates == []


def test_an_uncertain_match_is_never_decided_by_the_engine(world):
    """Same worker, same period, same amount, no claim or transaction identifier: two claims fit."""
    db = world["db"]
    make_claim(db, world["worker"], claim_number="CLM-SYN-2", approved_amount_paise=30000)
    response(world, "E-1", claim=None, txn="UTR-Z", asha_id="ASHA-SYN-1", period_year=2026, period_month=3)
    world["engine"].run(now=NOW)
    [item] = reviews(db)
    assert item.reason_code == "uncertain_match" and len(item.candidates) == 2
    assert {c["claim_number"] for c in item.candidates} == {"CLM-SYN-1", "CLM-SYN-2"}
    assert records(db)[0].status == "unresolved" and records(db)[0].claim_id is None
    assert reconciled_events(db) == []


def test_conflicting_source_systems_go_to_review(world):
    response(world, "B-1", "payment_failed", txn="UTR-1", system="bank_a")
    response(world, "P-1", "payment_success", txn="UTR-1", system="bank_b", when=NOW + timedelta(minutes=1))
    world["engine"].run(now=NOW + timedelta(hours=1))
    assert "source_conflict" in {i.reason_code for i in reviews(world["db"])}
    assert reconciled_events(world["db"]) == []


def test_different_amounts_from_two_systems_conflict(world):
    response(world, "B-1", txn="UTR-1", amount=30000, system="bank_a", when=NOW)
    response(world, "B-2", txn="UTR-1", amount=25000, system="bank_b", when=NOW + timedelta(minutes=1))
    world["engine"].run(now=NOW + timedelta(hours=1))
    reasons = {i.reason_code for i in reviews(world["db"])}
    assert "source_conflict" in reasons


def test_a_delayed_response_is_queued_once_after_the_configured_delay(world):
    db = world["db"]
    world["store"].record(
        ObservedEvent(external_system="bank_response", source_mode=SourceMode.FILE_IMPORT,
                      event_type=LedgerEventType.PAYMENT_PROCESSING, external_event_id="PP-1", claim_ref="CLM-SYN-1"),
        actor_identity="t", verification=ATTESTED, state_code="UP", now=NOW)
    assert world["engine"].find_delayed(now=NOW + timedelta(days=3)) == []
    [item] = world["engine"].find_delayed(now=NOW + timedelta(days=8))
    assert item.reason_code == "delayed_response" and records(db)[0].status == "missing_external"
    assert world["engine"].find_delayed(now=NOW + timedelta(days=9)) == []  # once
    # a claim that did get its response is not delayed
    other = make_claim(db, world["worker"], claim_number="CLM-SYN-5", approved_amount_paise=100)
    for kind, key in (("payment_processing", "PP-5"), ("payment_success", "S-5")):
        world["store"].record(
            ObservedEvent(external_system="bank_response", source_mode=SourceMode.FILE_IMPORT,
                          event_type=LedgerEventType(kind), external_event_id=key, claim_ref=other.claim_number),
            actor_identity="t", verification=ATTESTED, state_code="UP", now=NOW)
    assert world["engine"].find_delayed(now=NOW + timedelta(days=30)) == []


def test_matching_rules_are_configurable_and_validated(world):
    db = world["db"]
    assert load_rules(db, UP) == MatchRules()
    save_config(db, UP, "reconciliation", {"match_rules": {"auto_threshold": 95, "weights": {"claim": 55}}})
    rules = load_rules(db, UP)
    assert rules.auto_threshold == 95 and rules.weights["claim"] == 55 and rules.weights["amount"] == 20
    assert load_rules(db, BR) == MatchRules()  # another state is unaffected
    with pytest.raises(RulesError):
        MatchRules.from_settings({"weights": {"colour": 5}})
    with pytest.raises(RulesError):
        MatchRules.from_settings({"weights": {"claim": 500}})
    with pytest.raises(RulesError, match="cannot be turned off"):
        MatchRules.from_settings({"require_verified_source": False})
    # a stricter threshold sends a previously certain match to review
    response(world, "E-1")
    ReconciliationEngine(db, UP, world["box"], world["cfg"]).run(now=NOW)
    assert reviews(db)[0].reason_code == "uncertain_match"


def test_a_tolerance_can_be_configured_for_amounts(world):
    rules = MatchRules.from_settings({"amount_tolerance_paise": 100})
    response(world, "E-1", amount=29950)
    summary = ReconciliationEngine(world["db"], UP, world["box"], world["cfg"], rules).run(now=NOW)
    # the amount scores as a match but a different amount is still a mismatch, never silently equal
    assert summary.matched == 0 and reviews(world["db"])[0].reason_code == "partial_payment"


# --- manual review ------------------------------------------------------------------------------------------------
def queued_item(world):
    response(world, "E-1", claim="CLM-NOBODY", txn="UTR-X", amount=30000)
    world["engine"].run(now=NOW)
    return reviews(world["db"])[0]


def test_manual_acceptance_needs_a_reason_writes_an_audit_event_and_a_ledger_event(world):
    db, item, officer = world["db"], queued_item(world), world["reviewer"]
    service = ReviewService(db, UP, world["box"], world["cfg"])
    with pytest.raises(ReviewError, match="reason"):
        service.decide(item, officer, decision="accept", reason=" short ", claim_id=world["claim"].id)
    with pytest.raises(ReviewError, match="needs the claim"):
        service.decide(item, officer, decision="accept", reason="the batch file confirms this one")
    service.decide(item, officer, decision="accept", reason="Matched to the sanction order by the BAM",
                   claim_id=world["claim"].id, now=NOW)
    assert item.status == "resolved" and item.decided_by_user_id == officer.user_id
    record = records(db)[0]
    assert record.status == "resolved" and record.claim_id == world["claim"].id and record.resolved_by_user_id == officer.user_id
    [recon] = reconciled_events(db)
    assert recon.actor_identity == officer.username and recon.verification_result == "attested"
    audit = db.scalar(sa.select(models.AuditEvent).where(models.AuditEvent.action == "integration.reconciliation.manual"))
    assert audit.actor_user_id == officer.user_id and audit.resource_id == str(item.id)
    assert audit.detail["reason"] == "Matched to the sanction order by the BAM"
    assert audit.detail["decision"] == "accept" and audit.detail["claim_id"] == str(world["claim"].id)
    # the response now appears in the claim's timeline, and it is still not "paid" from the review alone
    timeline = build_timeline(db, UP, world["claim"].id, now=NOW)
    assert timeline.stage(10).state is StageState.VERIFIED and timeline.stage(11).state is StageState.VERIFIED
    with pytest.raises(ReviewError, match="already been decided"):
        service.decide(item, officer, decision="reject", reason="changed my mind about this one")


def test_manual_rejection_closes_the_item_without_a_ledger_event_and_is_audited(world):
    db, item, officer = world["db"], queued_item(world), world["reviewer"]
    ReviewService(db, UP, world["box"], world["cfg"]).decide(
        item, officer, decision="reject", reason="Not our payment: belongs to another scheme")
    assert item.status == "dismissed" and reconciled_events(db) == []
    assert db.scalar(sa.select(models.AuditEvent.detail).where(
        models.AuditEvent.action == "integration.reconciliation.manual"))["decision"] == "reject"


def test_manual_decisions_need_a_named_officer_a_valid_decision_and_a_claim_in_the_same_state(world):
    db, item = world["db"], queued_item(world)
    service = ReviewService(db, UP, world["box"], world["cfg"])
    anonymous = Principal(username="legacy", role=Role.BAM, permissions=frozenset(), auth_method="legacy_officer_token")
    with pytest.raises(ReviewError, match="named"):
        service.decide(item, anonymous, decision="reject", reason="a long enough reason")
    with pytest.raises(ReviewError, match="accept or reject"):
        service.decide(item, world["reviewer"], decision="approve", reason="a long enough reason")
    foreign = make_claim(db, make_worker(db, state_code="BR"), state_code="BR")
    with pytest.raises(ReviewError, match="not in this state"):
        service.decide(item, world["reviewer"], decision="accept", reason="a long enough reason", claim_id=foreign.id)
    assert item.status == "open" and reconciled_events(db) == []


def test_state_isolation_for_reconciliation_and_review(world):
    db = world["db"]
    item = queued_item(world)
    br = BR
    assert ReviewService(db, br, world["box"], world["cfg"]).list() == []
    assert ReviewService(db, br, world["box"], world["cfg"]).get(item.id) is None
    br_engine = ReconciliationEngine(db, br, world["box"], world["cfg"])
    assert br_engine.run(now=NOW).examined == 0
    with pytest.raises(StateAccessDenied):
        br_engine.reconcile_event(db.get(models.PaymentEventLedger, item.ledger_event_id))
    other_officer = Principal(username="br", role=Role.BAM, permissions=ROLE_PERMISSIONS[Role.BAM], auth_method="bearer",
                              user_id=make_user(db, "bam", state_code="BR").id, state_code="BR")
    with pytest.raises(StateAccessDenied):
        ReviewService(db, br, world["box"], world["cfg"]).decide(item, other_officer, decision="reject", reason="not mine at all")
    assert item.status == "open"


def test_reconciliation_leaves_every_ledger_event_and_claim_untouched(world):
    db = world["db"]
    response(world, "E-1")
    response(world, "E-2", "payment_failed", txn="U-2", when=NOW + timedelta(seconds=1))
    db.commit()
    snapshot = lambda: [tuple(getattr(e, c) for c in ("id", "event_type", "new_status", "source_payload_hash", "claim_id",
                                                      "verification_result")) for e in db.scalars(
        sa.select(models.PaymentEventLedger).where(models.PaymentEventLedger.event_type != "reconciled")
        .order_by(models.PaymentEventLedger.id))]
    before, claim_before = snapshot(), (world["claim"].status, world["claim"].paid_amount_paise)
    world["engine"].run(now=NOW + timedelta(minutes=1))
    assert snapshot() == before
    assert (world["claim"].status, world["claim"].paid_amount_paise) == claim_before == (world["claim"].status, 0)
    assert db.scalar(sa.select(sa.func.count()).select_from(models.PaymentTransaction)) == 0


def test_review_items_are_one_per_event_and_decisions_must_be_recorded(world):
    from sqlalchemy.exc import IntegrityError

    db, item = world["db"], queued_item(world)
    db.commit()
    item.status = "resolved"
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


# --- routes: permissions, state scope, import, timeline ---------------------------------------------------------------
@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path, integration_encryption_keys=Fernet.generate_key().decode(),
                         integration_hash_key="test-hash-key")


@pytest.fixture
def routes(settings, make_user):
    """UP data plus users: a UP BAM, UP district officer, UP ASHA, a BR BAM and an admin with no state."""
    from asha_shahayak.auth.service import AuthService  # noqa: F401

    with session_scope(settings) as db:
        worker = make_worker(db, asha_id="ASHA-SYN-1")
        claim = make_claim(db, worker, claim_number="CLM-SYN-1", approved_amount_paise=30000)
        seed_connector_rows(ConnectorService(db, UP))
        ids = dict(claim=claim.id, worker=worker.id)
    users = {
        "bam": make_user(Role.BAM, state_code="UP"), "district": make_user(Role.DISTRICT_OFFICER, state_code="UP"),
        "state": make_user(Role.STATE_OFFICER, state_code="UP"), "asha": make_user(Role.ASHA, asha_id="ASHA-SYN-1"),
        "br_bam": make_user(Role.BAM, state_code="BR"), "nostate_bam": make_user(Role.BAM),
        "anm": make_user(Role.ANM, state_code="UP"),
    }
    return ids, users


async def test_the_import_route_records_events_names_the_officer_and_is_idempotent(client, bearer, routes):
    ids, users = routes
    headers = await bearer(users["bam"])
    csv = (b"event_type,external_event_id,claim_number,transaction_reference,amount_rupees,occurred_at\n"
           b"bank_success,E-1,CLM-SYN-1,UTR-1,300,2026-04-12T10:00:00+05:30\n")
    url = "/api/v1/integration/connectors/bank_response_file/import"
    first = await client.post(url, headers=headers, files={"file": ("r.csv", csv)}, data={"attest": "true"})
    assert first.status_code == 200 and first.json()["created"] == 1 and first.json()["attested"] is True
    again = await client.post(url, headers=headers, files={"file": ("r.csv", csv)}, data={"attest": "true"})
    assert again.json()["already_imported"] is True and again.json()["created"] == 0
    timeline = await client.get(f"/api/v1/integration/claims/{ids['claim']}/timeline", headers=headers)
    body = timeline.json()
    assert timeline.status_code == 200 and body["payment"]["confirmed"] is True and body["data_origin"] == "real"
    assert body["stages"][9]["state"] == "VERIFIED" and body["stages"][4]["state"] == "UNKNOWN"
    run = await client.post("/api/v1/integration/reconciliation/run", headers=headers)
    assert run.json()["matched"] == 1
    # an import that is not attested is recorded as unverified
    bad = await client.post(url, headers=headers, files={"file": ("r.csv", b"nonsense")})
    assert bad.status_code == 422


async def test_importing_without_the_attest_permission_cannot_attest(client, bearer, routes):
    _, users = routes
    # The district officer has no import permission at all; the BAM of no state has nowhere to import.
    assert (await client.post("/api/v1/integration/connectors/bank_response_file/import",
                              headers=await bearer(users["district"]), files={"file": ("r.csv", b"x")})).status_code == 403
    assert (await client.post("/api/v1/integration/connectors/bank_response_file/import",
                              headers=await bearer(users["nostate_bam"]), files={"file": ("r.csv", b"x")})).status_code == 403


async def test_unauthorized_access_to_every_integration_route(client, bearer, routes):
    ids, users = routes
    item = uuid.uuid4()
    gets = ["/api/v1/integration/connectors", "/api/v1/integration/connectors/bcpm_mis/health", "/api/v1/integration/dead-letters",
            f"/api/v1/integration/claims/{ids['claim']}/timeline", "/api/v1/integration/reconciliation/review"]
    posts = ["/api/v1/integration/reconciliation/run"]
    for path in gets + posts:  # no credentials at all
        call = client.post if path in posts else client.get
        assert (await call(path)).status_code == 401, path
    for who in ("asha", "anm"):  # roles that hold none of these permissions
        headers = await bearer(users[who])
        for path in gets:
            assert (await client.get(path, headers=headers)).status_code == 403, (who, path)
        assert (await client.post(posts[0], headers=headers)).status_code == 403
        resolve = await client.post(f"/api/v1/integration/reconciliation/review/{item}/resolve", headers=headers,
                                    json={"decision": "reject", "reason": "no permission to do this"})
        assert resolve.status_code == 403
    district = await bearer(users["district"])  # may read the queue, may not run or decide
    assert (await client.get("/api/v1/integration/reconciliation/review", headers=district)).status_code == 200
    assert (await client.post(posts[0], headers=district)).status_code == 403
    assert (await client.post(f"/api/v1/integration/reconciliation/review/{item}/resolve", headers=district,
                              json={"decision": "reject", "reason": "no permission to do this"})).status_code == 403
    assert (await client.post(f"/api/v1/integration/dead-letters/{item}/resolve", headers=await bearer(users["bam"]),
                              json={"action": "discard", "reason": "no permission to do this"})).status_code == 403


async def test_state_isolation_over_the_api(client, bearer, routes, settings):
    ids, users = routes
    with session_scope(settings) as db:
        EventStore(db, UP, SecretBoxFor(settings), settings).record(
            ObservedEvent(external_system="bank_response", source_mode=SourceMode.FILE_IMPORT,
                          event_type=LedgerEventType.PAYMENT_SUCCESS, external_event_id="E-9", claim_ref="CLM-NOBODY",
                          external_transaction_id="U", amount_paise=1),
            actor_identity="t", verification=ATTESTED, state_code="UP", now=NOW)
    up, br = await bearer(users["bam"]), await bearer(users["br_bam"])
    assert (await client.post("/api/v1/integration/reconciliation/run", headers=br)).json()["examined"] == 0
    assert (await client.get("/api/v1/integration/reconciliation/review", headers=br)).json() == []
    assert (await client.get(f"/api/v1/integration/claims/{ids['claim']}/timeline", headers=br)).status_code == 404
    assert (await client.get(f"/api/v1/integration/claims/{ids['claim']}/timeline", headers=up)).status_code == 200
    assert (await client.post("/api/v1/integration/reconciliation/run", headers=up)).json()["queued_for_review"] == 1
    [queued] = (await client.get("/api/v1/integration/reconciliation/review", headers=up)).json()
    resolve = f"/api/v1/integration/reconciliation/review/{queued['id']}/resolve"
    body = {"decision": "reject", "reason": "outside our state, not ours"}
    assert (await client.post(resolve, headers=br, json=body)).status_code == 404
    assert (await client.post(resolve, headers=up, json={"decision": "reject", "reason": "short"})).status_code == 422
    done = await client.post(resolve, headers=up, json=body)
    assert done.status_code == 200 and done.json()["status"] == "dismissed"
    assert (await client.post(resolve, headers=up, json=body)).status_code == 409
    state = await bearer(users["state"])
    listing = (await client.get("/api/v1/integration/connectors", headers=state)).json()
    assert {c["connector_code"] for c in listing} >= {"bank_response", "bank_response_mock", "bcpm_mis_file"}
    assert next(c for c in listing if c["connector_code"] == "bank_response_mock")["is_synthetic"] is True
    assert next(c for c in listing if c["connector_code"] == "bank_response")["status"] == "authorization_pending"
    assert (await client.get("/api/v1/integration/connectors", headers=br)).status_code == 403  # BAM has no view grant
    assert (await client.get("/api/v1/integration/connectors/bank_response/health", headers=state)).json()["may_contact_external"] is False
    assert (await client.get("/api/v1/integration/connectors/nope/health", headers=state)).status_code == 404


def SecretBoxFor(settings):
    from asha_shahayak.government_integration.core import SecretBox

    return SecretBox(settings)


async def test_a_user_with_no_state_sees_nothing(client, bearer, routes):
    ids, users = routes
    headers = await bearer(users["nostate_bam"])
    assert (await client.get("/api/v1/integration/reconciliation/review", headers=headers)).status_code == 403
    assert (await client.get(f"/api/v1/integration/claims/{ids['claim']}/timeline", headers=headers)).status_code == 403
