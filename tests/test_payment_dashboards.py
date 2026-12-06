"""Phase 6: ASHA payment dashboard, claim-level grievance, Hindi voice answer, officer tracking views."""

import itertools
import re
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.auth.service import AuthService
from asha_shahayak.config import get_settings
from asha_shahayak.db import models
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import LedgerEventType, Role, SourceMode, VerificationResult
from asha_shahayak.factset import EvidenceState, Fact, FactSet
from asha_shahayak.government_integration.dashboards.voice_status import (
    NOT_SHOWN, payment_stage_reply, whatsapp_payment_stage_reply,
)
from asha_shahayak.government_integration.dashboards.worker_access import (
    worker_for_principal, worker_for_registered_asha_id,
)
from asha_shahayak.government_integration.tracking import EventStore, ObservedEvent
from asha_shahayak.intent import classify_intent
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.validator import validate_reply
from asha_shahayak.whatsapp import reply_context_for_text
from tests.conftest import TEST_PASSWORD
from tests.test_database_foundation import make_claim, make_user, make_worker
from tests.test_government_integration import BR, UP, box, cfg  # noqa: F401  (fixtures)

pytestmark = pytest.mark.govint

NOW = datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc)
ATTESTED = VerificationResult.ATTESTED
HINDI_QUERY = "मेरा पिछले महीने का पैसा किस स्टेज पर है?"


def event(world, claim, event_id, kind, *, marker=None, mode=SourceMode.FILE_IMPORT, system="up_bank_response",
          amount=None, verification=ATTESTED, when=NOW, store="up", **kw):
    store = world["store" if store == "up" else "store_br"]
    return store.record(
        ObservedEvent(external_system=system, source_mode=mode, event_type=LedgerEventType(kind),
                      external_event_id=event_id, stage_marker=marker, claim_ref=claim.claim_number,
                      amount_paise=amount, source_timestamp=when, **kw),
        actor_identity="t", verification=verification, state_code=claim.state_code, now=when).event


@pytest.fixture
def world(db, cfg, box):
    anm = make_user(db, "anm", state_code="UP")
    a = make_worker(db, asha_id="ASHA-A", district_code="D1", block_code="B1", assigned_anm_user_id=anm.id)
    b = make_worker(db, asha_id="ASHA-B", district_code="D1", block_code="B2")
    c = make_worker(db, asha_id="ASHA-C", state_code="BR", district_code="D9", block_code="B9")
    claim_a = make_claim(db, a, claim_number="CLM-A", period_month=3, approved_amount_paise=30000,
                         status="moic_approved")
    claim_b = make_claim(db, b, claim_number="CLM-B", period_month=3, approved_amount_paise=50000,
                         status="moic_approval_pending")
    claim_c = make_claim(db, c, claim_number="CLM-C", state_code="BR", period_month=3,
                         approved_amount_paise=70000, status="moic_approval_pending")
    w = dict(db=db, a=a, b=b, c=c, anm=anm, claim_a=claim_a, claim_b=claim_b, claim_c=claim_c,
             store=EventStore(db, UP, box, cfg), store_br=EventStore(db, BR, box, cfg))
    event(w, claim_a, "A-1", "claim_approved", marker="moic_approved", system="up_bcpm_mis",
          verification=VerificationResult.SCHEMA_VALID, when=NOW - timedelta(days=2))
    event(w, claim_b, "B-1", "claim_approved", marker="moic_approved", system="up_bcpm_mis",
          verification=VerificationResult.SCHEMA_VALID)
    event(w, claim_c, "C-1", "payment_success", amount=70000, store="br")
    db.commit()
    return w


def confirm_payment(world, claim=None, amount=30000, when=NOW):
    return event(world, claim or world["claim_a"], "A-PAY", "payment_success", amount=amount, when=when)


# --- worker identity -------------------------------------------------------------------------
def principal_for(db, **fields):
    from asha_shahayak.auth.permissions import ROLE_PERMISSIONS
    from asha_shahayak.auth.principal import Principal

    role = fields.pop("role", Role.ASHA)
    return Principal(username="u", role=role, permissions=ROLE_PERMISSIONS[role], auth_method="bearer",
                     user_id=fields.pop("user_id", None), **fields)


def test_an_asha_user_resolves_only_to_the_worker_with_her_own_asha_id(world):
    db = world["db"]
    assert worker_for_principal(db, principal_for(db, asha_id="ASHA-A", state_code="UP")).id == world["a"].id
    assert worker_for_principal(db, principal_for(db, asha_id="ASHA-A", state_code="BR")) is None
    assert worker_for_principal(db, principal_for(db, asha_id="ASHA-X", state_code="UP")) is None
    assert worker_for_principal(db, principal_for(db, role=Role.BCPM, asha_id="ASHA-A", state_code="UP")) is None


def test_an_asha_id_held_by_two_workers_resolves_to_nobody(world):
    db = world["db"]
    make_worker(db, asha_id="ASHA-A", state_code="BR")
    assert worker_for_registered_asha_id(db, "ASHA-A") is None
    assert worker_for_principal(db, principal_for(db, asha_id="ASHA-A", state_code="UP")).id == world["a"].id


def test_a_suspended_worker_is_not_resolved(world):
    db = world["db"]
    world["a"].registration_status = "suspended"
    db.flush()
    assert worker_for_registered_asha_id(db, "asha-a") is None


# --- API fixtures ----------------------------------------------------------------------------
@pytest.fixture
async def api(db_settings, world):
    app.dependency_overrides[get_settings] = lambda: db_settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


_names = itertools.count()


def new_user(settings, role, **fields):
    username = f"user-{role}-{next(_names)}".lower()
    with session_scope(settings) as db:
        AuthService(db, settings).create_user(username=username, password=TEST_PASSWORD, role=role, **fields)
    return username


async def sign_in(api, username):
    response = await api.post("/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def asha_a(db_settings):
    return new_user(db_settings, Role.ASHA, asha_id="ASHA-A", state_code="UP")


# --- worker dashboard ------------------------------------------------------------------------
STAGE_FIELDS = {"status_name", "source_system", "source_timestamp", "last_sync_at", "evidence_reference",
                "responsible_role", "next_action", "error_reason"}


async def test_worker_dashboard_shows_every_required_field_and_unknown_for_missing_evidence(api, asha_a, world):
    headers = await sign_in(api, asha_a)
    body = (await api.get("/api/v1/worker/dashboard", params={"period": "2026-03"}, headers=headers)).json()
    assert body["profile"]["asha_id"] == "ASHA-A" and body["facility"]["block_code"] == "B1"
    assert body["period"] == "2026-03"
    [claim] = body["claims_for_period"]
    assert claim["claim_number"] == "CLM-A" and claim["voucher"]["status"] == "moic_approved"
    stages = {s["number"]: s for s in claim["stages"]}
    assert len(stages) == 11 and all(STAGE_FIELDS <= set(s) for s in stages.values())
    assert stages[5]["status_name"] == "REPORTED" and stages[5]["source_system"] == "up_bcpm_mis"
    assert stages[5]["evidence_reference"] and stages[5]["responsible_role"] == "moic"
    assert stages[6]["status_name"] == "UNKNOWN" and stages[6]["source_system"] is None
    assert stages[6]["next_action"].startswith("bam to process")
    assert stages[10]["status_name"] == "UNKNOWN"
    assert claim["payment"] == {"confirmed": False, "status": "unknown", "note": claim["payment"]["note"]}
    assert claim["amounts"]["paid_rupees"] is None
    assert "ledger_event_id" in stages[5] and body["statement"][0]["payment_confirmed"] is False


async def test_confirmed_payment_failure_partial_and_synthetic_are_distinguished(api, asha_a, world, db_settings):
    db = world["db"]
    headers = await sign_in(api, asha_a)
    pay = confirm_payment(world)
    failed_claim = make_claim(db, world["a"], claim_number="CLM-A2", period_month=2, approved_amount_paise=1000)
    event(world, failed_claim, "A2-F", "payment_failed", when=NOW)
    mock_claim = make_claim(db, world["a"], claim_number="CLM-A3", period_month=1, approved_amount_paise=1000)
    event(world, mock_claim, "A3-M", "payment_success", mode=SourceMode.MOCK, system="up_bank_response",
          verification=VerificationResult.UNVERIFIED, amount=1000)
    db.add(models.PaymentReconciliationRecord(
        state_code="UP", claim_id=failed_claim.id, worker_id=world["a"].id, expected_amount_paise=1000,
        observed_amount_paise=400, status="amount_mismatch", mismatch_note="400 of 1000"))
    db.commit()
    body = (await api.get("/api/v1/worker/dashboard", headers=headers)).json()
    cards = {c["claim_number"]: c for c in body["claims"]}
    assert cards["CLM-A"]["payment"]["confirmed"] and cards["CLM-A"]["amounts"]["paid_rupees"] == "300"
    assert cards["CLM-A"]["stages"][9]["ledger_event_id"] == str(pay.id)
    assert cards["CLM-A2"]["payment"]["status"] == "failed" and not cards["CLM-A2"]["payment"]["confirmed"]
    assert {"failed_payment", "partial_payment"} <= set(cards["CLM-A2"]["flags"])
    assert cards["CLM-A2"]["stages"][9]["error_reason"] and cards["CLM-A2"]["partial_payment"]["observed_rupees"] == "4"
    synthetic = cards["CLM-A3"]
    assert synthetic["is_synthetic"] and synthetic["data_origin"] == "synthetic"
    assert not synthetic["payment"]["confirmed"] and synthetic["amounts"]["paid_rupees"] is None
    assert synthetic["stages"][9]["status_name"] == "SYNTHETIC" and synthetic["stages"][9]["is_synthetic"]
    assert body["has_synthetic_data"]


def test_missing_and_delayed_records_are_flagged(world):
    from asha_shahayak.government_integration.dashboards.worker_view import build_worker_dashboard

    db = world["db"]
    make_claim(db, world["a"], claim_number="CLM-MISSING", period_month=1, status="submitted")
    world["claim_a"].status_changed_at = NOW - timedelta(days=40)
    db.commit()
    fresh = {c["claim_number"]: c for c in build_worker_dashboard(db, world["a"], now=NOW)["claims"]}
    assert "missing_record" in fresh["CLM-MISSING"]["flags"]
    assert fresh["CLM-MISSING"]["stages"][0]["status_name"] == "UNKNOWN"
    assert "delayed_processing" not in fresh["CLM-A"]["flags"] and not fresh["CLM-A"]["stale"]
    later = {c["claim_number"]: c for c in build_worker_dashboard(db, world["a"], now=NOW + timedelta(days=20))["claims"]}
    assert "delayed_processing" in later["CLM-A"]["flags"] and later["CLM-A"]["stale"]


async def test_an_asha_cannot_see_another_workers_timeline(api, asha_a, world):
    headers = await sign_in(api, asha_a)
    text = (await api.get("/api/v1/worker/dashboard", headers=headers)).text
    assert "CLM-A" in text and "CLM-B" not in text and "CLM-C" not in text and "ASHA-B" not in text
    statement = (await api.get("/api/v1/worker/statement", headers=headers)).text
    assert "CLM-B" not in statement and "CLM-C" not in statement


async def test_an_asha_user_with_no_matching_worker_gets_nothing(api, db_settings, world):
    ghost = new_user(db_settings, Role.ASHA, asha_id="ASHA-NOBODY", state_code="UP")
    headers = await sign_in(api, ghost)
    assert (await api.get("/api/v1/worker/dashboard", headers=headers)).status_code == 404
    assert (await api.get("/api/v1/worker/dashboard", params={"period": "nope"}, headers=headers)).status_code in (404, 422)


async def test_authentication_and_permissions_guard_the_worker_endpoints(api, db_settings, world):
    assert (await api.get("/api/v1/worker/dashboard")).status_code == 401
    officer = await sign_in(api, new_user(db_settings, Role.BCPM, state_code="UP", block_code="B1"))
    assert (await api.get("/api/v1/worker/dashboard", headers=officer)).status_code == 403
    assert (await api.post("/api/v1/worker/grievances", headers=officer,
                           json={"claim_id": str(world["claim_a"].id), "category": "other",
                                 "description": "officer cannot"})).status_code == 403


# --- grievances ------------------------------------------------------------------------------
async def test_grievance_links_to_the_claim_and_to_the_payment_event(api, asha_a, world, db_settings):
    headers = await sign_in(api, asha_a)
    stage_event = world["db"].scalar(sa.select(models.PaymentEventLedger).where(
        models.PaymentEventLedger.claim_id == world["claim_a"].id))
    response = await api.post("/api/v1/worker/grievances", headers=headers, json={
        "ledger_event_id": str(stage_event.id), "category": "delayed_approval",
        "description": "Approved weeks ago but no payment.", "idempotency_key": "k1"})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["claim_id"] == str(world["claim_a"].id) and body["ledger_event_id"] == str(stage_event.id)
    again = await api.post("/api/v1/worker/grievances", headers=headers, json={
        "ledger_event_id": str(stage_event.id), "category": "delayed_approval",
        "description": "Approved weeks ago but no payment.", "idempotency_key": "k1"})
    assert again.json()["grievance_number"] == body["grievance_number"]
    with session_scope(db_settings) as db:
        [g] = db.scalars(sa.select(models.Grievance)).all()
        assert g.worker_id == world["a"].id and g.claim_id == world["claim_a"].id and g.status == "open"
        assert g.ledger_event_id == stage_event.id and g.channel == "web"
        [created] = db.scalars(sa.select(models.GrievanceEvent).where(models.GrievanceEvent.grievance_id == g.id)).all()
        assert created.event_type == "created" and created.audit_event_id is not None
        assert db.scalar(sa.select(sa.func.count()).select_from(models.AuditEvent).where(
            models.AuditEvent.action == "grievance.raise")) == 1
        assert world["claim_a"].status == "moic_approved"  # a grievance changes nothing about the claim
    listed = (await api.get("/api/v1/worker/dashboard", headers=headers)).json()["grievances"]
    assert listed[0]["claim_id"] == str(world["claim_a"].id)


async def test_a_grievance_cannot_name_someone_elses_claim_or_event(api, asha_a, world):
    headers = await sign_in(api, asha_a)
    other_event = world["db"].scalar(sa.select(models.PaymentEventLedger).where(
        models.PaymentEventLedger.claim_id == world["claim_b"].id))
    post = lambda **kw: api.post("/api/v1/worker/grievances", headers=headers,
                                 json={"category": "other", "description": "this is wrong", **kw})
    assert (await post(claim_id=str(world["claim_b"].id))).status_code == 404
    assert (await post(claim_id=str(world["claim_c"].id))).status_code == 404
    assert (await post(ledger_event_id=str(other_event.id))).status_code == 404
    assert (await post()).status_code == 422
    assert (await post(claim_id=str(world["claim_a"].id), category="vibes")).status_code == 422
    assert (await post(claim_id=str(world["claim_a"].id), description="no")).status_code == 422
    assert world["db"].scalar(sa.select(sa.func.count()).select_from(models.Grievance)) == 0


# --- officer views ---------------------------------------------------------------------------
def numbers(rows):
    return {r["claim_number"] for r in rows}


async def test_each_role_reaches_only_its_own_tracking_view(api, db_settings, world):
    users = {
        "anm": new_user(db_settings, Role.ANM, state_code="UP"),
        "bcpm": new_user(db_settings, Role.BCPM, state_code="UP", block_code="B1"),
        "moic": new_user(db_settings, Role.MOIC, state_code="UP", block_code="B1"),
        "bam": new_user(db_settings, Role.BAM, state_code="UP"),
        "region": new_user(db_settings, Role.DISTRICT_OFFICER, state_code="UP", district_code="D1"),
    }
    for own, username in users.items():
        headers = await sign_in(api, username)
        for view in users:
            status = (await api.get(f"/api/v1/tracking/{view}", headers=headers)).status_code
            assert status == (200 if view == own else 403), (own, view, status)
    state = await sign_in(api, new_user(db_settings, Role.STATE_OFFICER, state_code="UP"))
    assert (await api.get("/api/v1/tracking/region", headers=state)).status_code == 200
    assert (await api.get("/api/v1/tracking/bam", headers=state)).status_code == 403
    asha = await sign_in(api, new_user(db_settings, Role.ASHA, asha_id="ASHA-A", state_code="UP"))
    assert (await api.get("/api/v1/tracking/region", headers=asha)).status_code == 403
    assert (await api.get("/api/v1/tracking/anm")).status_code == 401


async def test_block_and_district_scoping_and_state_isolation(api, db_settings, world):
    db = world["db"]
    b1 = await sign_in(api, new_user(db_settings, Role.MOIC, state_code="UP", block_code="B1"))
    view = (await api.get("/api/v1/tracking/moic", headers=b1)).json()
    assert numbers(view["approval_queue"]) == set()  # CLM-A is approved, CLM-B is in block B2
    b2 = await sign_in(api, new_user(db_settings, Role.MOIC, state_code="UP", block_code="B2"))
    queue = (await api.get("/api/v1/tracking/moic", headers=b2)).json()["approval_queue"]
    assert numbers(queue) == {"CLM-B"}
    br = await sign_in(api, new_user(db_settings, Role.MOIC, state_code="BR", block_code="B2"))
    assert (await api.get("/api/v1/tracking/moic", headers=br)).json()["approval_queue"] == []
    br9 = await sign_in(api, new_user(db_settings, Role.MOIC, state_code="BR", block_code="B9"))
    assert numbers((await api.get("/api/v1/tracking/moic", headers=br9)).json()["approval_queue"]) == {"CLM-C"}
    assert "CLM-C" not in (await api.get("/api/v1/tracking/moic", headers=b2)).text


async def test_officers_without_the_assignment_their_role_needs_see_nothing(api, db_settings, world):
    no_block = await sign_in(api, new_user(db_settings, Role.BCPM, state_code="UP"))
    assert (await api.get("/api/v1/tracking/bcpm", headers=no_block)).status_code == 403
    no_district = await sign_in(api, new_user(db_settings, Role.DISTRICT_OFFICER, state_code="UP"))
    assert (await api.get("/api/v1/tracking/region", headers=no_district)).status_code == 403
    no_state = await sign_in(api, new_user(db_settings, Role.BAM))
    assert (await api.get("/api/v1/tracking/bam", headers=no_state)).status_code == 403


async def test_anm_sees_only_assigned_workers(api, db_settings, world):
    db = world["db"]
    make_claim(db, world["a"], claim_number="CLM-A-SUB", period_month=2, status="submitted")
    make_claim(db, world["b"], claim_number="CLM-B-SUB", period_month=2, status="submitted")
    db.commit()
    # the world's ANM has no usable password: create a real one and assign worker A to it
    username = new_user(db_settings, Role.ANM, state_code="UP")
    with session_scope(db_settings) as s:
        user = s.scalar(sa.select(models.User).where(models.User.username == username))
        s.get(models.Worker, world["a"].id).assigned_anm_user_id = user.id
    view = (await api.get("/api/v1/tracking/anm", headers=await sign_in(api, username))).json()
    assert numbers(view["verification_queue"]) == {"CLM-A-SUB"}
    assert "CLM-B-SUB" not in str(view) and view["read_only"] is True


async def test_officer_views_carry_the_listed_sections_and_split_real_from_synthetic(api, db_settings, world):
    db = world["db"]
    claim = make_claim(db, world["a"], claim_number="CLM-A-F", period_month=2, approved_amount_paise=2000)
    event(world, claim, "AF-F", "payment_failed")
    event(world, claim, "AF-M", "payment_failed", mode=SourceMode.MOCK, verification=VerificationResult.UNVERIFIED)
    event(world, claim, "AF-FAMS", "status_observed", marker="fams_rejected", system="up_bcpm_mis")
    db.add(models.PaymentBatch(batch_number="B-1", state_code="UP", source_mode="file_import", status="sent",
                               total_amount_paise=2000, transaction_count=1))
    db.commit()
    state = await sign_in(api, new_user(db_settings, Role.STATE_OFFICER, state_code="UP"))
    region = (await api.get("/api/v1/tracking/region", headers=state)).json()
    assert {"payment_pipeline_health", "district_wise_pending_amounts", "processing_delays",
            "failed_payment_patterns", "partial_payment_patterns", "connector_health",
            "data_freshness"} <= set(region)
    assert {p["origin"] for p in region["failed_payment_patterns"]} == {"real", "synthetic"}
    assert region["payment_pipeline_health"]["events_by_stage"]["10"] == {"real": 1, "synthetic": 1}
    assert {d["district_code"] for d in region["district_wise_pending_amounts"]} >= {"D1"}
    bam = (await api.get("/api/v1/tracking/bam", headers=await sign_in(
        api, new_user(db_settings, Role.BAM, state_code="UP")))).json()
    assert bam["financial_batch_status"]["by_status"] == {"sent": 1}
    assert bam["fams_submission_status"]["fams_rejected_events"]["real"] == 1
    assert bam["failed_transactions"]["bank_response_events"]["failed"] == {"real": 1, "synthetic": 1}
    assert {"reconciliation_reports", "pfms_response"} <= set(bam)
    bcpm = (await api.get("/api/v1/tracking/bcpm", params={"period": "2026-03"}, headers=await sign_in(
        api, new_user(db_settings, Role.BCPM, state_code="UP", block_code="B1")))).json()
    assert {"claim_entry", "import_validation", "missing_claim_report", "duplicate_detection",
            "block_wise_pending_claims"} <= set(bcpm)
    moic = (await api.get("/api/v1/tracking/moic", headers=await sign_in(
        api, new_user(db_settings, Role.MOIC, state_code="UP", block_code="B1")))).json()
    assert {"approval_queue", "rejection_reasons", "returned_claims", "approval_duration"} <= set(moic)
    anm = (await api.get("/api/v1/tracking/anm", headers=await sign_in(
        api, new_user(db_settings, Role.ANM, state_code="UP")))).json()
    assert {"verification_queue", "missing_activity_records", "returned_vouchers",
            "verification_timestamps"} <= set(anm)


def test_no_approval_or_payment_endpoint_is_exposed():
    for route in app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        if path.startswith("/api/v1/tracking") or path.startswith("/api/v1/worker"):
            writes = methods - {"GET", "HEAD", "OPTIONS"}
            assert not writes or (path == "/api/v1/worker/grievances" and writes == {"POST"}), (path, methods)
        if path.startswith("/api/v1/tracking") or path.startswith("/api/v1/worker"):
            assert not re.search(r"approv|reject|release|decide", path), path


# --- voice -----------------------------------------------------------------------------------
def test_the_hindi_question_is_recognised_without_changing_older_intents():
    assert classify_intent(HINDI_QUERY) == "payment_stage"
    assert classify_intent("पैसा कब आएगा") == "payment_status"
    assert classify_intent("payment status") == "payment_status"
    assert classify_intent("पिछला स्टेटस बताओ") == "followup_status"
    assert classify_intent("नमस्ते") == "greeting"


def test_voice_answer_is_built_only_from_ledger_events(world):
    db = world["db"]
    confirm_payment(world, amount=30000)
    db.commit()
    reply, facts = payment_stage_reply(db, world["a"], HINDI_QUERY, now=NOW)
    pay_event = db.scalar(sa.select(models.PaymentEventLedger).where(
        models.PaymentEventLedger.claim_id == world["claim_a"].id,
        models.PaymentEventLedger.event_type == "payment_success"))
    assert "चरण 10" in reply and "बैंक का जवाब" in reply and "मार्च 2026" in reply
    assert "10-04-2026" in reply and "₹300" in reply and "पुष्टि दर्ज है" in reply
    amounts = {int(m) for m in re.findall(r"₹(\d+)", reply)}
    detail_amounts = {a // 100 for a in db.scalars(sa.select(models.PaymentEventDetail.amount_paise).where(
        models.PaymentEventDetail.ledger_event_id == pay_event.id))}
    assert amounts <= detail_amounts
    assert facts.get("payment_status").state is EvidenceState.VERIFIED and facts.get("event_amount").value == 300
    assert validate_reply(reply, facts) == (True, [])
    # The same text fails if the amount or the evidence is not in the facts.
    assert validate_reply(reply, FactSet(tuple(f for f in facts.all() if f.name != "event_amount")))[0] is False
    assert validate_reply(reply.replace("₹300", "₹999"), facts)[0] is False
    assert validate_reply(reply.replace("10-04-2026", "11-04-2026"), facts)[0] is False


def test_voice_answer_says_unknown_when_there_is_no_evidence(world):
    db = world["db"]
    make_claim(db, world["a"], claim_number="CLM-A-NONE", period_month=2, period_year=2026)
    db.commit()
    reply, facts = payment_stage_reply(db, world["a"], "इस महीने का पैसा किस स्टेज पर है", now=datetime(2026, 2, 20, tzinfo=timezone.utc))
    assert "UNKNOWN" in reply and "चरण 1" not in reply and "₹" not in reply
    assert facts.get("payment_status").state is EvidenceState.UNKNOWN
    assert validate_reply(reply, facts)[0]
    none_reply, none_facts = payment_stage_reply(db, world["a"], HINDI_QUERY, now=datetime(2027, 7, 1, tzinfo=timezone.utc))
    assert "कोई दावा रिकॉर्ड में दर्ज नहीं है" in none_reply and "UNKNOWN" in none_reply
    assert validate_reply(none_reply, none_facts)[0]


def test_voice_answer_for_a_stale_report_says_how_old_it_is(world):
    db = world["db"]
    reply, facts = payment_stage_reply(db, world["a"], HINDI_QUERY, now=NOW + timedelta(days=3))
    assert "चरण 5" in reply and "पुरानी हो सकती है" in reply and "08-04-2026" in reply
    assert "अलग से सत्यापित नहीं है" in reply and "पुष्टि अभी दर्ज नहीं है" in reply
    assert facts.get("payment_status").state is EvidenceState.REPORTED
    assert validate_reply(reply, facts) == (True, [])


def test_voice_answer_never_presents_synthetic_data_as_a_stage_or_payment(world):
    db = world["db"]
    claim = make_claim(db, world["a"], claim_number="CLM-A-SYN", period_month=3, period_year=2025, approved_amount_paise=1000)
    event(world, claim, "SYN-1", "payment_success", mode=SourceMode.MOCK, verification=VerificationResult.UNVERIFIED, amount=1000)
    db.commit()
    reply, facts = payment_stage_reply(db, world["a"], HINDI_QUERY, now=datetime(2025, 4, 3, tzinfo=timezone.utc))
    assert "डेमो डेटा" in reply and "यह डेमो है, उदाहरण के लिए बनाया गया" in reply and "नकली" not in reply
    assert "भुगतान चरण" not in reply and "₹" not in reply and "पुष्टि नहीं है" in reply
    assert facts.get("payment_status").state is EvidenceState.UNKNOWN


def test_a_negative_stage_is_reported_as_the_source_reported_it(world):
    db = world["db"]
    event(world, world["claim_a"], "A-FAIL", "payment_failed")
    db.commit()
    reply, facts = payment_stage_reply(db, world["a"], HINDI_QUERY, now=NOW)
    assert "चरण 10" in reply and "विफल" in reply and "पुष्टि अभी दर्ज नहीं है" in reply
    assert validate_reply(reply, facts)[0]


# --- WhatsApp --------------------------------------------------------------------------------
def bind(settings, asha_id, phone):
    registry = AshaRegistry(settings.database_path, settings.session_salt)
    registry.import_csv(f"asha_id,phone_number\n{asha_id},{phone}\n".encode())
    assert registry.bind_sender(asha_id, phone)


def test_whatsapp_answers_only_a_registry_bound_worker_from_the_ledger(world, db_settings):
    confirm_payment(world)
    world["db"].commit()
    bind(db_settings, "ASHA-A", "919800000001")
    reply, facts = reply_context_for_text(HINDI_QUERY, "R-1", db_settings, "919800000001")
    assert "चरण" in reply and facts.get("payment_status") is not None
    assert "CLM-B" not in reply and "ASHA-B" not in reply


def test_whatsapp_refuses_when_the_sender_is_not_bound_or_not_a_worker(world, db_settings):
    bind(db_settings, "ASHA-NOBODY", "919800000002")
    reply, facts = reply_context_for_text(HINDI_QUERY, "R-2", db_settings, "919800000002")
    assert reply == NOT_SHOWN and facts.all() == ()
    # An unbound sender is asked to register, never shown records.
    unbound, _ = reply_context_for_text(HINDI_QUERY, "R-3", db_settings, "919800000003")
    assert "register" in unbound and "चरण" not in unbound
    # A pre-resolved (demo) ASHA ID is not a verified binding.
    demo, _ = reply_context_for_text(HINDI_QUERY, "R-4", db_settings, "919800000004", demo_asha_id="ASHA-A")
    assert demo == NOT_SHOWN
    assert whatsapp_payment_stage_reply(HINDI_QUERY, db_settings, None)[0] == NOT_SHOWN


def test_voice_and_text_replies_pass_the_sender_validator(world, db_settings):
    from asha_shahayak.validator import safe_fallback
    bind(db_settings, "ASHA-A", "919800000005")
    reply, facts = reply_context_for_text(HINDI_QUERY, "R-5", db_settings, "919800000005")
    assert reply != safe_fallback("R-5") and validate_reply(reply, facts)[0]


# --- page ------------------------------------------------------------------------------------
async def test_the_payment_page_shows_own_records_with_timeline_and_labels(api, asha_a, world):
    login = await api.post("/dashboard/login", data={"username": asha_a, "password": TEST_PASSWORD})
    assert login.status_code == 303 and login.headers["location"] == "/dashboard/payments"
    page = await api.get("/dashboard/payments")
    assert page.status_code == 200 and "CLM-A" in page.text and "timeline" in page.text
    assert "UNKNOWN" in page.text and "Raise a grievance" in page.text
    assert "CLM-B" not in page.text and "ASHA-B" not in page.text
    assert (await api.get("/dashboard")).status_code == 403  # the legacy block dashboard stays closed to an ASHA
    assert (await api.get("/dashboard/payments", params={"view": "bam"})).status_code == 200  # an ASHA only gets her own page


async def test_the_page_grievance_form_needs_csrf_and_records_the_link(api, asha_a, world, db_settings):
    await api.post("/dashboard/login", data={"username": asha_a, "password": TEST_PASSWORD})
    form = {"claim_id": str(world["claim_a"].id), "category": "missing_payment",
            "description": "No money received for March."}
    assert (await api.post("/dashboard/payments/grievance", data=form)).status_code == 403
    token = re.search(r'name="csrf_token" value="([^"]+)"', (await api.get("/dashboard/payments")).text).group(1)
    done = await api.post("/dashboard/payments/grievance", data={**form, "csrf_token": token})
    assert done.status_code == 303 and "recorded=GRV-" in done.headers["location"]
    page = await api.get(done.headers["location"])
    assert "was recorded" in page.text
    bad = await api.post("/dashboard/payments/grievance",
                         data={**form, "claim_id": str(world["claim_b"].id), "csrf_token": token})
    assert "problem=not_found" in bad.headers["location"]
    assert "<script>" not in (await api.get("/dashboard/payments?problem=<script>")).text


async def test_an_officer_page_is_read_only_and_labelled(api, db_settings, world):
    name = new_user(db_settings, Role.MOIC, state_code="UP", block_code="B2")
    login = await api.post("/dashboard/login", data={"username": name, "password": TEST_PASSWORD})
    assert login.headers["location"] == "/dashboard"  # the MOIC Portal is the MOIC landing page
    page = await api.get("/dashboard/payments")
    assert page.status_code == 200 and "CLM-B" in page.text and "cannot approve, reject or pay" in page.text
    assert "Submit grievance" not in page.text and "Raise a grievance" not in page.text
    assert (await api.get("/dashboard/payments", params={"view": "bam"})).status_code == 403
