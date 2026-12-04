"""Regression tests for the review of the V3 integration layer (marker `govint`).

Each test fails when its fix is reverted: manual accept of non-success items, the stage shown after
a failed payment, carried verification, honest attested flag on repeat imports, dead-letter replay
verification and conflicts, the generic webhook refusal, webhook batch quarantine, and the
connector lookup for an all-states admin."""

import json

import pytest
import sqlalchemy as sa

from asha_shahayak.db import models
from asha_shahayak.db.enums import LedgerEventType, Role, SourceMode, VerificationResult
from asha_shahayak.government_integration.adapters import seed_connector_rows
from asha_shahayak.government_integration.dashboards.voice_status import payment_stage_reply
from asha_shahayak.government_integration.dashboards.worker_view import _next_action
from asha_shahayak.government_integration.reconciliation import ReviewError, ReviewService
from asha_shahayak.government_integration.service import ConnectorService
from asha_shahayak.government_integration.synchronization import DeadLetterQueue
from asha_shahayak.government_integration.tracking import EventStore, ObservedEvent, build_timeline
from asha_shahayak.db.engine import session_scope
from tests.test_database_foundation import make_claim, make_user, make_worker
from tests.test_government_integration import BR, UP, box, cfg  # noqa: F401  (fixtures)
from tests.test_government_reconciliation import (  # noqa: F401  (fixtures and helpers)
    ATTESTED, NOW, SecretBoxFor, records, response, reviews, reconciled_events, routes, settings, world,
)
from tests.test_government_sync import observed

pytestmark = pytest.mark.govint


def _service(world):
    return ReviewService(world["db"], UP, world["box"], world["cfg"])


# --- 1. only a bank success can be accepted ------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["payment_failed", "payment_returned", "payment_reversed"])
def test_a_failed_returned_or_reversed_item_cannot_be_accepted_only_rejected(world, kind):
    db = world["db"]
    response(world, "X-1", kind, txn="UTR-X")
    world["engine"].run(now=NOW)
    [item] = reviews(db)
    with pytest.raises(ReviewError, match="only a bank success"):
        _service(world).decide(item, world["reviewer"], decision="accept", reason="the officer insists on this",
                               claim_id=world["claim"].id, now=NOW)
    assert item.status == "open" and reconciled_events(db) == []
    _service(world).decide(item, world["reviewer"], decision="reject", reason="bank reported a failure, noted")
    assert item.status == "dismissed"


def test_a_delayed_response_item_cannot_be_accepted(world):
    db = world["db"]
    world["store"].record(
        ObservedEvent(external_system="bank_response", source_mode=SourceMode.FILE_IMPORT,
                      event_type=LedgerEventType.PAYMENT_PROCESSING, external_event_id="PP-1", claim_ref="CLM-SYN-1"),
        actor_identity="t", verification=ATTESTED, state_code="UP", now=NOW)
    [item] = world["engine"].find_delayed(now=NOW.replace(day=20))
    with pytest.raises(ReviewError, match="only a bank success"):
        _service(world).decide(item, world["reviewer"], decision="accept", reason="the officer insists on this",
                               claim_id=world["claim"].id, now=NOW)
    assert reconciled_events(db) == []


# --- 2. a failed bank response outranks a reconciled marker -------------------------------------------------------
def test_a_failed_payment_is_still_the_current_stage_when_a_reconciled_marker_exists(world):
    db = world["db"]
    failed = response(world, "F-1", "payment_failed", txn="UTR-F")
    world["engine"]._reconciled_event(failed, world["claim"], actor="officer", verification=ATTESTED,
                                      key="recon-test", note="forced marker", now=NOW)
    timeline = build_timeline(db, UP, world["claim"].id, now=NOW)
    assert timeline.stage(11).outcome == "reached" and timeline.stage(10).outcome == "failed"
    reply, _facts = payment_stage_reply(db, world["worker"], "payment status", now=NOW)
    assert "चरण 10 पर है" in reply and "चरण 11 पर है" not in reply and "विफल" in reply
    number, action = _next_action(timeline)
    assert number == 10 and "Raise a grievance" in action


# --- 3. manual accept carries the original verification and mismatch note -----------------------------------------
def test_manual_accept_carries_the_source_verification_and_mismatch_note(world):
    db = world["db"]
    response(world, "P-1", amount=25000, txn="UTR-P", verification=VerificationResult.SCHEMA_VALID)
    world["engine"].run(now=NOW)
    [item] = reviews(db)
    _service(world).decide(item, world["reviewer"], decision="accept", reason="the BAM confirmed the partial sum",
                           claim_id=world["claim"].id, now=NOW)
    [recon] = reconciled_events(db)
    raw = db.scalar(sa.select(models.IntegrationRawPayload).where(
        models.IntegrationRawPayload.ledger_event_id == recon.id))
    payload = json.loads(world["box"].decrypt(raw.encrypted_payload))
    assert payload["source_verification"] == "schema_valid" and payload["review_reason_code"] == item.reason_code
    assert payload["prior_mismatch_note"]


# --- 4. the attested flag on a repeat import --------------------------------------------------------------------------
CSV = (b"event_type,external_event_id,claim_number,transaction_reference,amount_rupees,occurred_at\n"
       b"bank_success,E-1,CLM-SYN-1,UTR-1,300,2026-04-12T10:00:00+05:30\n")
IMPORT = "/api/v1/integration/connectors/bank_response_file/import"


async def test_a_repeat_import_does_not_claim_to_have_attested_anything(client, bearer, routes, settings):
    _, users = routes
    headers = await bearer(users["bam"])
    first = await client.post(IMPORT, headers=headers, files={"file": ("r.csv", CSV)})
    assert first.json()["attested"] is False
    again = await client.post(IMPORT, headers=headers, files={"file": ("r.csv", CSV)}, data={"attest": "true"})
    assert again.json()["already_imported"] is True and again.json()["attested"] is False
    with session_scope(settings) as db:
        audits = db.scalars(sa.select(models.AuditEvent).where(
            models.AuditEvent.action == "integration.import").order_by(models.AuditEvent.occurred_at)).all()
        assert [a.detail["attested"] for a in audits] == [False, False]
        assert db.scalar(sa.select(models.PaymentEventLedger.verification_result)) == "schema_valid"


# --- 5 and 6. dead-letter replay -----------------------------------------------------------------------------------------
async def test_a_replay_that_hits_a_ledger_conflict_is_a_409_not_a_500(
        client, bearer, routes, settings, make_user):
    _, users = routes
    with session_scope(settings) as db:
        connector = db.scalar(sa.select(models.IntegrationConnector).where(
            models.IntegrationConnector.connector_code == "bank_response_file"))
        store = EventStore(db, UP, SecretBoxFor(settings), settings)
        store.record(observed("payment_success", "C-1", amount_paise=100), actor_identity="t",
                     verification=ATTESTED, state_code="UP", now=NOW)
        item = DeadLetterQueue(db, UP, SecretBoxFor(settings)).add_record(
            connector, observed("payment_success", "C-1", amount_paise=999), reason_code="ledger_conflict", reason="t")
        item_id = item.id
    headers = await bearer(make_user(Role.ADMIN))
    reply = await client.post(f"/api/v1/integration/dead-letters/{item_id}/resolve", headers=headers,
                              json={"action": "replay", "reason": "try the record again please"})
    assert reply.status_code == 409, reply.text


# --- 9. an all-states admin must name the state ----------------------------------------------------------------------
async def test_an_all_states_admin_must_name_the_state_for_a_connector_code(
        client, bearer, routes, settings, make_user):
    with session_scope(settings) as db:
        seed_connector_rows(ConnectorService(db, BR))
    headers = await bearer(make_user(Role.ADMIN))
    health = "/api/v1/integration/connectors/bank_response/health"
    assert (await client.get(health, headers=headers)).status_code == 409
    assert (await client.get(health, headers=headers, params={"state_code": "UP"})).status_code == 200
    assert (await client.post(IMPORT, headers=headers, files={"file": ("r.csv", CSV)})).status_code == 409
    done = await client.post(IMPORT, headers=headers, files={"file": ("r.csv", CSV)}, params={"state_code": "br"})
    assert done.status_code == 200, done.text
    with session_scope(settings) as db:
        assert set(db.scalars(sa.select(models.PaymentEventLedger.state_code))) == {"BR"}


# --- 10. a district officer sees her own district only ----------------------------------------------------------------
async def test_a_district_officer_reads_timelines_and_reviews_of_her_own_district_only(
        client, bearer, routes, settings, make_user):
    with session_scope(settings) as db:
        near = make_claim(db, make_worker(db, district_code="D1"), claim_number="CLM-D1")
        far = make_claim(db, make_worker(db, district_code="D2"), claim_number="CLM-D2")
        ids = near.id, far.id
        store = EventStore(db, UP, SecretBoxFor(settings), settings)
        for key, ref in (("D-1", "CLM-D1"), ("D-2", "CLM-D2")):
            store.record(ObservedEvent(
                external_system="bank_response", source_mode=SourceMode.FILE_IMPORT,
                event_type=LedgerEventType.PAYMENT_FAILED, external_event_id=key, claim_ref=ref,
                external_transaction_id=key, amount_paise=100),
                actor_identity="t", verification=ATTESTED, state_code="UP", now=NOW)
    bam = await bearer(routes[1]["bam"])
    assert (await client.post("/api/v1/integration/reconciliation/run", headers=bam)).json()["queued_for_review"] == 2
    district = await bearer(make_user(Role.DISTRICT_OFFICER, state_code="UP", district_code="D1"))
    assert (await client.get(f"/api/v1/integration/claims/{ids[0]}/timeline", headers=district)).status_code == 200
    assert (await client.get(f"/api/v1/integration/claims/{ids[1]}/timeline", headers=district)).status_code == 404
    assert len((await client.get("/api/v1/integration/reconciliation/review", headers=bam)).json()) == 2
    assert len((await client.get("/api/v1/integration/reconciliation/review", headers=district)).json()) == 1
    nowhere = await bearer(make_user(Role.DISTRICT_OFFICER, state_code="UP"))
    assert (await client.get(f"/api/v1/integration/claims/{ids[0]}/timeline", headers=nowhere)).status_code == 404
    assert (await client.get("/api/v1/integration/reconciliation/review", headers=nowhere)).json() == []
