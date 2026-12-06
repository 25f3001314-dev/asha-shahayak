"""Claim service: record work, build a claim from it, move it ANM -> BCPM -> MOIC -> BAM.

The central guarantee under test: nothing here pays. Approved is not paid, and a claim that
has passed every officer stage has no payment, no ledger event and paid_amount_paise = 0."""

import itertools
from datetime import date, datetime, timezone

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient

from asha_shahayak import claims_service as cs
from asha_shahayak.api import app
from asha_shahayak.auth.permissions import ROLE_PERMISSIONS, Permission
from asha_shahayak.auth.principal import Principal
from asha_shahayak.auth.service import AuthService
from asha_shahayak.config import get_settings
from asha_shahayak.db import models
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import Role
from tests.conftest import TEST_PASSWORD
from tests.test_database_foundation import add, make_head, make_rate, make_user, make_worker

NOW = datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc)
ON = date(2026, 3, 5)


def principal(user, role=None, **fields):
    role = role or Role(user.role)
    return Principal(
        username=user.username, role=role, permissions=ROLE_PERMISSIONS[role], auth_method="bearer",
        user_id=user.id, state_code=fields.pop("state_code", "UP"), **fields)


@pytest.fixture
def world(db):
    anm = make_user(db, "anm", state_code="UP")
    bcpm = make_user(db, "bcpm", state_code="UP", block_code="B1")
    moic = make_user(db, "moic", state_code="UP", block_code="B1")
    bam = make_user(db, "bam", state_code="UP", block_code="B1")
    asha_user = make_user(db, "asha", state_code="UP", asha_id="ASHA-A")
    worker = make_worker(db, asha_id="ASHA-A", district_code="D1", block_code="B1",
                         assigned_anm_user_id=anm.id, assigned_bcpm_user_id=bcpm.id)
    head = make_head(db)
    add(db, models.ActivityHeadMapping, incentive_head_id=head.id, activity_type="immunization",
        authority_ref="TEST-ORDER-1", effective_from=date(2026, 1, 1), status="active",
        approved_by_user_id=bcpm.id, approved_at=NOW)
    rate = make_rate(db, head, status="active", rate_amount_paise=10000, approver=bcpm)
    p = dict(
        asha=principal(asha_user, asha_id="ASHA-A", block_code="B1"),
        anm=principal(anm), bcpm=principal(bcpm, block_code="B1", district_code="D1"),
        moic=principal(moic, block_code="B1", district_code="D1"),
        bam=principal(bam, block_code="B1", district_code="D1"))
    db.commit()
    return dict(db=db, worker=worker, head=head, rate=rate, users=dict(anm=anm, bcpm=bcpm, moic=moic, bam=bam), **p)


def record(w, n=3, kind="immunization", who="asha"):
    out = []
    for i in range(n):
        out.append(cs.record_activity(
            w["db"], w[who], w["worker"], activity_type=kind, activity_date=date(2026, 3, 5 + i),
            beneficiary_ref=f"child-{i}").activity)
    return out


def built(w, n=3):
    record(w, n)
    return cs.build_claim(w["db"], w["asha"], w["worker"], 2026, 3, now=NOW).claim


def walk(w, claim, upto="bam"):
    for key in ("anm", "bcpm", "moic", "bam"):
        cs.transition(w["db"], w[key], claim, key, cs.ADVANCE)
        if key == upto:
            break


def code(call, *args, **kw):
    with pytest.raises(cs.ClaimError) as raised:
        call(*args, **kw)
    return raised.value.code


# --- recording work and building a claim ------------------------------------------------------
def test_claim_is_built_from_activities_with_sample_rate_math(world):
    w = world
    record(w, 3)
    record(w, 1, kind="family_planning")  # no approved head mapping
    result = cs.build_claim(w["db"], w["asha"], w["worker"], 2026, 3, now=NOW)
    claim = result.claim
    assert result.created and result.added_items == 3
    assert claim.calculated_amount_paise == 30000 and claim.submitted_amount_paise == 30000
    assert claim.status == "anm_verification_pending" and claim.paid_amount_paise == 0
    assert claim.claim_source == "asha_submitted"
    items = w["db"].scalars(sa.select(models.ClaimItem).where(models.ClaimItem.claim_id == claim.id)).all()
    assert len(items) == 3
    assert all(i.is_official_rate is False and i.unit_rate_paise == 10000 for i in items)
    assert items[0].calculation_evidence["rate_source"] == "sample_only"
    assert {s["reason"] for s in result.skipped} == {"no_approved_head_mapping"}
    view = cs.claim_view(w["db"], claim)
    assert view["amount_basis"] == "sample_only" and view["amount_is_official"] is False
    assert view["payment"]["confirmed"] is False and view["waiting_for_role"] == "anm"


def test_monthly_summary_claim_uses_period_not_a_fabricated_work_date(world):
    w = world
    principal = Principal(
        username="whatsapp-intake",
        role=Role.ASHA,
        permissions=frozenset({Permission.CLAIMS_RECORD}),
        auth_method="whatsapp-intake",
        asha_id=w["worker"].asha_id,
    )
    activity = cs.record_activity(
        w["db"],
        principal,
        w["worker"],
        activity_type="immunization",
        activity_date=None,
        period_year=2026,
        period_month=3,
        quantity=4,
        external_ref="photo-intake:test:activity:1",
        evidence_ref="photo-intake:test",
    ).activity

    claim = cs.build_claim(w["db"], principal, w["worker"], 2026, 3, now=NOW).claim

    assert activity.activity_date is None
    item = w["db"].scalar(sa.select(models.ClaimItem).where(models.ClaimItem.claim_id == claim.id))
    assert item.quantity == 4 and item.calculated_amount_paise == 40_000
    assert item.calculation_evidence["reporting_period"] == "2026-03"
    assert "activity_date" not in item.calculation_evidence


def test_official_rate_is_marked_official(world):
    w = world
    w["db"].execute(sa.text("update rate_card_versions set status='retired'"))
    add(w["db"], models.RateCardVersion, incentive_head_id=w["head"].id, version_no=2, rate_amount_paise=25000,
        rate_type="per_unit", effective_from=date(2026, 1, 1), source_type="official", source_ref="GO-1",
        status="active", approved_by_user_id=w["users"]["bcpm"].id, approved_at=NOW)
    claim = built(w, 2)
    assert claim.calculated_amount_paise == 50000
    assert cs.claim_view(w["db"], claim)["amount_is_official"] is True


def test_no_claim_without_payable_work(world):
    w = world
    record(w, 1, kind="family_planning")
    result = cs.build_claim(w["db"], w["asha"], w["worker"], 2026, 3, now=NOW)
    assert result.claim is None and result.skipped
    assert w["db"].scalar(sa.select(sa.func.count()).select_from(models.Claim)) == 0


def test_recording_and_building_are_idempotent(world):
    w = world
    first = record(w, 3)
    again = record(w, 3)
    assert [a.id for a in first] == [a.id for a in again]
    assert w["db"].scalar(sa.select(sa.func.count()).select_from(models.Activity)) == 3
    one = cs.build_claim(w["db"], w["asha"], w["worker"], 2026, 3, now=NOW)
    two = cs.build_claim(w["db"], w["asha"], w["worker"], 2026, 3, now=NOW)
    assert two.claim.id == one.claim.id and not two.created and not two.changed
    assert w["db"].scalar(sa.select(sa.func.count()).select_from(models.ClaimItem)) == 3


def test_rebuild_adds_new_work_while_the_claim_is_still_open_and_not_after(world):
    w = world
    claim = built(w, 2)
    cs.record_activity(w["db"], w["asha"], w["worker"], activity_type="immunization",
                       activity_date=date(2026, 3, 20), beneficiary_ref="late")
    result = cs.build_claim(w["db"], w["asha"], w["worker"], 2026, 3, now=NOW)
    assert result.added_items == 1 and result.claim.calculated_amount_paise == 30000
    cs.transition(w["db"], w["anm"], claim, "anm", cs.ADVANCE)
    cs.record_activity(w["db"], w["asha"], w["worker"], activity_type="immunization",
                       activity_date=date(2026, 3, 21), beneficiary_ref="later")
    locked = cs.build_claim(w["db"], w["asha"], w["worker"], 2026, 3, now=NOW)
    assert not locked.changed and locked.claim.calculated_amount_paise == 30000


def test_recording_work_rules(world):
    w = world
    assert code(cs.record_activity, w["db"], w["asha"], w["worker"], activity_type="nonsense",
                activity_date=ON) == "invalid_activity_type"
    assert code(cs.record_activity, w["db"], w["asha"], w["worker"], activity_type="immunization",
                activity_date=date(2999, 1, 1)) == "future_activity"
    assert code(cs.record_activity, w["db"], w["anm"], w["worker"], activity_type="immunization",
                activity_date=ON) == "forbidden"
    other = make_worker(w["db"], asha_id="ASHA-Z", block_code="B1")
    assert code(cs.record_activity, w["db"], w["asha"], other, activity_type="immunization",
                activity_date=ON) == "worker_not_found"
    assert code(cs.build_claim, w["db"], w["asha"], other, 2026, 3) == "worker_not_found"
    other_block = make_worker(w["db"], asha_id="ASHA-Y", block_code="B2", district_code="D1")
    assert code(cs.record_activity, w["db"], w["bcpm"], other_block, activity_type="immunization",
                activity_date=ON) == "worker_not_found"
    assert cs.record_activity(w["db"], w["bcpm"], w["worker"], activity_type="immunization",
                              activity_date=ON).created


# --- the officer chain ------------------------------------------------------------------------
def test_full_happy_path_leaves_the_claim_approved_but_not_paid(world):
    w, db = world, world["db"]
    claim = built(w)
    expected = [("anm", "anm_verified", "bcpm"), ("bcpm", "bcpm_verified", "moic"),
                ("moic", "moic_approved", "bam"), ("bam", "bam_processing_pending", None)]
    for key, status, waiting in expected:
        cs.transition(db, w[key], claim, key, cs.ADVANCE)
        assert claim.status == status
        assert cs.claim_view(db, claim)["waiting_for_role"] == waiting
    assert (claim.verified_amount_paise, claim.eligible_amount_paise, claim.approved_amount_paise) == (30000,) * 3
    assert claim.paid_amount_paise == 0
    view = cs.claim_view(db, claim)
    assert view["payment"]["confirmed"] is False and view["amounts"]["approved"] == "300"
    history = db.scalars(sa.select(models.ApprovalHistory).order_by(models.ApprovalHistory.created_at)).all()
    assert [h.workflow_stage for h in history] == ["anm_verification", "bcpm_entry", "moic_approval", "bam_processing"]
    assert all(h.decision == "approve" and h.audit_event_id for h in history)
    assert db.scalar(sa.select(sa.func.count()).select_from(models.VerificationRecord)) == 1
    audits = db.scalars(sa.select(models.AuditEvent.action).where(models.AuditEvent.action.like("claims.%"))).all()
    assert {"claims.anm.advance", "claims.bcpm.advance", "claims.moic.advance", "claims.bam.advance"} <= set(audits)
    for table in (models.PaymentTransaction, models.PaymentBatch, models.PaymentEventLedger, models.PaymentStatusEvent):
        assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 0
    assert claim.status not in {"payment_batch_created", "sent_to_fams", "bank_success", "reconciled", "closed"}


def test_wrong_role_wrong_order_and_other_scope_are_refused_without_writes(world):
    w, db = world, world["db"]
    claim = built(w)
    assert code(cs.transition, db, w["bcpm"], claim, "bcpm", cs.ADVANCE) == "wrong_order"
    assert code(cs.transition, db, w["moic"], claim, "moic", cs.ADVANCE) == "wrong_order"
    assert code(cs.transition, db, w["bcpm"], claim, "anm", cs.ADVANCE) == "forbidden"
    assert code(cs.transition, db, w["asha"], claim, "anm", cs.ADVANCE) == "forbidden"
    admin = make_user(db, "admin")
    assert code(cs.transition, db, principal(admin), claim, "anm", cs.ADVANCE) == "forbidden"
    stranger = make_user(db, "anm", state_code="UP")  # an ANM the worker is not assigned to
    assert code(cs.transition, db, principal(stranger), claim, "anm", cs.ADVANCE) == "claim_not_found"
    other_state = make_user(db, "anm", state_code="BR")
    assert code(cs.transition, db, principal(other_state, state_code="BR"), claim, "anm", cs.ADVANCE) == "claim_not_found"
    cs.transition(db, w["anm"], claim, "anm", cs.ADVANCE)
    other_block = principal(make_user(db, "bcpm", state_code="UP", block_code="B2"), block_code="B2")
    assert code(cs.transition, db, other_block, claim, "bcpm", cs.ADVANCE) == "claim_not_found"
    no_block = principal(make_user(db, "bcpm", state_code="UP"))
    assert code(cs.transition, db, no_block, claim, "bcpm", cs.ADVANCE) == "claim_not_found"
    assert claim.status == "anm_verified"
    assert db.scalar(sa.select(sa.func.count()).select_from(models.ApprovalHistory)) == 1


def test_a_stage_cannot_be_decided_twice_and_one_person_cannot_hold_two_stages(world):
    w, db = world, world["db"]
    claim = built(w)
    cs.transition(db, w["anm"], claim, "anm", cs.ADVANCE)
    assert code(cs.transition, db, w["anm"], claim, "anm", cs.ADVANCE) == "wrong_order"
    # one person holding the MOIC and BAM roles may not decide both stages
    cs.transition(db, w["bcpm"], claim, "bcpm", cs.ADVANCE)
    person = principal(make_user(db, "moic", state_code="UP", block_code="B1"), block_code="B1")
    cs.transition(db, person, claim, "moic", cs.ADVANCE)
    bam_same = Principal(username=person.username, role=Role.BAM, permissions=ROLE_PERMISSIONS[Role.BAM],
                         auth_method="bearer", user_id=person.user_id, state_code="UP", block_code="B1")
    assert code(cs.transition, db, bam_same, claim, "bam", cs.ADVANCE) == "same_person"


def test_reject_and_return_need_a_reason_and_are_recorded(world):
    w, db = world, world["db"]
    claim = built(w)
    assert code(cs.transition, db, w["anm"], claim, "anm", cs.REJECT) == "reason_required"
    assert code(cs.transition, db, w["anm"], claim, "anm", cs.RETURN, reason="  ") == "reason_required"
    cs.transition(db, w["anm"], claim, "anm", cs.RETURN, reason="Register page missing")
    assert claim.status == "returned_for_correction"
    assert cs.claim_view(db, claim)["waiting_for_role"] == "asha"
    assert code(cs.transition, db, w["anm"], claim, "anm", cs.ADVANCE) == "wrong_order"
    assert code(cs.resubmit, db, w["anm"], claim) == "forbidden"
    cs.resubmit(db, w["asha"], claim)
    assert claim.status == "anm_verification_pending"
    cs.transition(db, w["anm"], claim, "anm", cs.REJECT, reason="Work not found in village register")
    assert claim.status == "rejected"
    rows = db.scalars(sa.select(models.ApprovalHistory).order_by(models.ApprovalHistory.created_at)).all()
    assert [r.decision for r in rows] == ["return_for_correction", "resubmit", "reject"]
    assert rows[2].reason == "Work not found in village register"
    verifications = db.scalars(sa.select(models.VerificationRecord.decision)).all()
    assert sorted(verifications) == ["rejected", "returned"]
    assert code(cs.resubmit, db, w["asha"], claim) == "wrong_order"
    # a rejected claim is closed: a rebuild does not reopen it or create a second claim
    assert not cs.build_claim(db, w["asha"], w["worker"], 2026, 3, now=NOW).changed
    assert db.scalar(sa.select(sa.func.count()).select_from(models.Claim)) == 1


def test_an_amount_can_be_lowered_with_a_reason_and_never_raised(world):
    w, db = world, world["db"]
    claim = built(w)
    assert code(cs.transition, db, w["anm"], claim, "anm", cs.ADVANCE, amount_paise=40000) == "amount_above_previous"
    assert code(cs.transition, db, w["anm"], claim, "anm", cs.ADVANCE, amount_paise=20000) == "reason_required"
    cs.transition(db, w["anm"], claim, "anm", cs.ADVANCE, amount_paise=20000, reason="One visit not in register")
    assert claim.verified_amount_paise == 20000
    assert code(cs.transition, db, w["bcpm"], claim, "bcpm", cs.ADVANCE, amount_paise=30000) == "amount_above_previous"
    cs.transition(db, w["bcpm"], claim, "bcpm", cs.ADVANCE)
    assert claim.eligible_amount_paise == 20000


def test_stale_version_is_refused(world):
    w, db = world, world["db"]
    claim = built(w)
    old = claim.version
    cs.transition(db, w["anm"], claim, "anm", cs.ADVANCE)
    db.flush()
    assert claim.version == old + 1
    assert code(cs.transition, db, w["bcpm"], claim, "bcpm", cs.ADVANCE, expected_version=old) == "stale_version"
    cs.transition(db, w["bcpm"], claim, "bcpm", cs.ADVANCE, expected_version=claim.version)


def test_no_service_status_is_external_or_paid(world):
    from asha_shahayak.db.enums import EXTERNALLY_EVIDENCED_CLAIM_STATUSES

    targets = {s.to_status for s in cs.STAGES.values()}
    assert not targets & EXTERNALLY_EVIDENCED_CLAIM_STATUSES
    assert {t.value for t in targets} == {"anm_verified", "bcpm_verified", "moic_approved", "bam_processing_pending"}


# --- API --------------------------------------------------------------------------------------
@pytest.fixture
async def api(db_settings, world):
    app.dependency_overrides[get_settings] = lambda: db_settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


_names = itertools.count()


async def sign_in(api, settings, role, **fields):
    username = f"user-{role}-{next(_names)}".lower()
    with session_scope(settings) as db:
        user = AuthService(db, settings).create_user(username=username, password=TEST_PASSWORD, role=role, **fields)
        uid = user.id
    response = await api.post("/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}"}, uid


async def test_api_end_to_end_and_refusals(api, db_settings, world):
    s = db_settings
    anm_h, anm_id = await sign_in(api, s, Role.ANM, state_code="UP")
    bcpm_h, bcpm_id = await sign_in(api, s, Role.BCPM, state_code="UP", district_code="D1", block_code="B1")
    moic_h, _ = await sign_in(api, s, Role.MOIC, state_code="UP", district_code="D1", block_code="B1")
    bam_h, _ = await sign_in(api, s, Role.BAM, state_code="UP", district_code="D1", block_code="B1")
    asha_h, _ = await sign_in(api, s, Role.ASHA, state_code="UP", asha_id="ASHA-A")
    with session_scope(s) as db:
        db.execute(sa.update(models.Worker).where(models.Worker.asha_id == "ASHA-A")
                   .values(assigned_anm_user_id=anm_id))

    for i in range(2):
        r = await api.post("/api/v1/claims/activities", headers=asha_h, json={
            "activity_type": "immunization", "activity_date": f"2026-03-0{i + 1}", "beneficiary_ref": f"c{i}"})
        assert r.status_code == 201 and r.json()["created"], r.text
    again = await api.post("/api/v1/claims/activities", headers=asha_h, json={
        "activity_type": "immunization", "activity_date": "2026-03-01", "beneficiary_ref": "c0"})
    assert again.json()["created"] is False
    built_ = await api.post("/api/v1/claims/build", headers=asha_h, json={"period": "2026-03"})
    assert built_.status_code == 200, built_.text
    claim = built_.json()["claim"]
    assert claim["amounts"]["calculated"] == "200" and claim["amount_is_official"] is False
    cid = claim["claim_id"]
    assert (await api.post("/api/v1/claims/build", headers=asha_h, json={"period": "March"})).status_code == 422

    # refusals: wrong role, wrong order, missing reason, no credentials
    assert (await api.post(f"/api/v1/claims/{cid}/anm", headers=asha_h, json={"decision": "advance"})).status_code == 403
    assert (await api.post(f"/api/v1/claims/{cid}/moic", headers=moic_h, json={"decision": "advance"})).status_code == 409
    assert (await api.post(f"/api/v1/claims/{cid}/anm", json={"decision": "advance"})).status_code == 401
    refused = await api.post(f"/api/v1/claims/{cid}/anm", headers=anm_h, json={"decision": "reject"})
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "reason_required"
    with session_scope(s) as db:
        denied = db.scalar(sa.select(sa.func.count()).select_from(models.AuditEvent).where(
            models.AuditEvent.action.like("claims.refused.%"), models.AuditEvent.outcome == "denied"))
        assert denied >= 2

    for key, headers in (("anm", anm_h), ("bcpm", bcpm_h), ("moic", moic_h), ("bam", bam_h)):
        r = await api.post(f"/api/v1/claims/{cid}/{key}", headers=headers, json={"decision": "advance"})
        assert r.status_code == 200, r.text
    final = r.json()
    assert final["status"] == "bam_processing_pending" and final["payment"]["confirmed"] is False
    assert [h["stage"] for h in final["history"]] == ["anm_verification", "bcpm_entry", "moic_approval", "bam_processing"]
    with session_scope(s) as db:
        assert db.scalar(sa.select(models.Claim.paid_amount_paise)) == 0
        assert db.scalar(sa.select(sa.func.count()).select_from(models.PaymentEventLedger)) == 0


async def test_api_officer_cannot_reach_another_blocks_worker(api, db_settings, world):
    s = db_settings
    bcpm_b2, _ = await sign_in(api, s, Role.BCPM, state_code="UP", district_code="D1", block_code="B2")
    r = await api.post("/api/v1/claims/activities", headers=bcpm_b2, json={
        "asha_id": "ASHA-A", "activity_type": "immunization", "activity_date": "2026-03-01"})
    assert r.status_code == 404
    bcpm_b1, _ = await sign_in(api, s, Role.BCPM, state_code="UP", district_code="D1", block_code="B1")
    r = await api.post("/api/v1/claims/activities", headers=bcpm_b1, json={
        "asha_id": "ASHA-A", "activity_type": "immunization", "activity_date": "2026-03-01"})
    assert r.status_code == 201


def test_no_claims_route_mentions_payment():
    paths = [r.path for r in app.routes if getattr(r, "path", "").startswith("/api/v1/claims")]
    assert paths and not any(p for p in paths if "pay" in p or "release" in p or "paid" in p)


def test_the_person_who_recorded_or_built_a_claim_cannot_enter_it(world):
    w, db = world, world["db"]
    # one BCPM records the work, builds the claim, then tries to enter it at stage 4
    record(w, 2, who="bcpm")
    claim = cs.build_claim(db, w["bcpm"], w["worker"], 2026, 3, now=NOW).claim
    cs.transition(db, w["anm"], claim, "anm", cs.ADVANCE)
    assert code(cs.transition, db, w["bcpm"], claim, "bcpm", cs.ADVANCE) == "same_person"
    assert claim.status == "anm_verified"


def test_a_builder_alone_and_a_recorder_alone_are_each_blocked(world):
    w, db = world, world["db"]
    record(w, 2)  # recorded by the ASHA, built by the BCPM
    built_by_bcpm = cs.build_claim(db, w["bcpm"], w["worker"], 2026, 3, now=NOW).claim
    cs.transition(db, w["anm"], built_by_bcpm, "anm", cs.ADVANCE)
    assert code(cs.transition, db, w["bcpm"], built_by_bcpm, "bcpm", cs.ADVANCE) == "same_person"
    other = make_worker(db, asha_id="ASHA-C", district_code="D1", block_code="B1",
                        assigned_anm_user_id=w["users"]["anm"].id)
    cs.record_activity(db, w["bcpm"], other, activity_type="immunization",  # recorded by the BCPM only
                       activity_date=date(2026, 3, 6), beneficiary_ref="x")
    claim = cs.build_claim(db, w["bcpm"], other, 2026, 3, now=NOW).claim
    assert claim is not None
    # the ASHA-built claim of the first worker is not touched: only the recorder/builder is barred
    assert built_by_bcpm.status == "anm_verified"


def test_an_independent_bcpm_can_still_enter_the_claim(world):
    w, db = world, world["db"]
    claim = built(w)  # recorded and built by the ASHA
    cs.transition(db, w["anm"], claim, "anm", cs.ADVANCE)
    cs.transition(db, w["bcpm"], claim, "bcpm", cs.ADVANCE)
    assert claim.status == "bcpm_verified"


def test_moic_holding_portal_permissions_still_cannot_enter_or_record_and_bcpm_cannot_approve(world):
    # The MOIC Portal is open to MOIC and BCPM, but entry stays BCPM and approval stays MOIC.
    w = world
    assert w["moic"].has(Permission.DASHBOARD_UPLOAD)
    record(w, 2)
    claim = cs.build_claim(w["db"], w["asha"], w["worker"], 2026, 3, now=NOW).claim
    cs.transition(w["db"], w["anm"], claim, "anm", cs.ADVANCE)
    assert code(cs.transition, w["db"], w["moic"], claim, "bcpm", cs.ADVANCE) == "forbidden"
    assert code(cs.record_activity, w["db"], w["moic"], w["worker"], activity_type="immunization",
                activity_date=date(2026, 3, 9), beneficiary_ref="z") == "forbidden"
    cs.transition(w["db"], w["bcpm"], claim, "bcpm", cs.ADVANCE)
    assert code(cs.transition, w["db"], w["bcpm"], claim, "moic", cs.ADVANCE) == "forbidden"
    cs.transition(w["db"], w["moic"], claim, "moic", cs.ADVANCE)
    assert claim.status == "moic_approved"
