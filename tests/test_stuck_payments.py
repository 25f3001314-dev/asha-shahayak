"""Stuck-payment view: ranking, thresholds, scope, demo badge, UNKNOWN and evidence-only causes."""

from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.auth.permissions import ROLE_PERMISSIONS
from asha_shahayak.auth.principal import Principal
from asha_shahayak.config import get_settings
from asha_shahayak.db import models
from asha_shahayak.db.enums import LedgerEventType, Role, SourceMode, VerificationResult
from asha_shahayak.government_integration.access import StateScope
from asha_shahayak.government_integration.dashboards import stuck_payments
from asha_shahayak.government_integration.dashboards.common import ScopeError
from asha_shahayak.government_integration.dashboards.stuck_payments import stuck_view
from asha_shahayak.government_integration.demo_marker import BADGE_HI, DEMO_STATE
from asha_shahayak.government_integration.demo_story import build_demo_story
from asha_shahayak.government_integration.tracking import EventStore, ObservedEvent
from asha_shahayak.auth.service import AuthService
from asha_shahayak.db.engine import session_scope
from tests.conftest import TEST_PASSWORD
from tests.test_database_foundation import make_audit, make_claim, make_user, make_worker
from tests.test_government_integration import BR, UP, box, cfg  # noqa: F401  (fixtures)

pytestmark = pytest.mark.govint

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)


def principal(role, *, state="UP", district=None, block=None, user_id=None):
    return Principal(username="u", role=role, permissions=ROLE_PERMISSIONS[role], auth_method="bearer",
                     user_id=user_id, state_code=state, district_code=district, block_code=block)


def claim_at(db, worker, number, status, days, state="UP", **kw):
    claim = make_claim(db, worker, claim_number=number, status=status, state_code=state, **kw)
    claim.status_changed_at = NOW - timedelta(days=days)
    db.flush()
    return claim


@pytest.fixture
def world(db):
    a = make_worker(db, asha_id="ASHA-A", district_code="D1", block_code="B1")
    b = make_worker(db, asha_id="ASHA-B", district_code="D1", block_code="B2")
    c = make_worker(db, asha_id="ASHA-C", district_code="D2", block_code="B1")
    d = make_worker(db, asha_id="ASHA-D", state_code="BR", district_code="D1", block_code="B1")
    claims = dict(
        old=claim_at(db, a, "CLM-OLD", "moic_approval_pending", 30),
        mid=claim_at(db, a, "CLM-MID", "anm_verification_pending", 9, period_month=2),
        fresh=claim_at(db, a, "CLM-FRESH", "bcpm_entry_pending", 3, period_month=1),
        other_block=claim_at(db, b, "CLM-B2", "moic_approval_pending", 40),
        other_district=claim_at(db, c, "CLM-D2", "moic_approval_pending", 41),
        other_state=claim_at(db, d, "CLM-BR", "moic_approval_pending", 50, state="BR"),
    )
    db.commit()
    return dict(db=db, a=a, b=b, c=c, d=d, **claims)


def rows(view):
    return [r["claim_number"] for r in view["stuck_claims"]]


def test_ranked_oldest_first_with_stage_and_days_and_counts(world):
    db = world["db"]
    view = stuck_view(db, principal(Role.BCPM, block="B1", district="D1"), StateScope.for_state("UP"), now=NOW)
    assert rows(view) == ["CLM-OLD", "CLM-MID"] or rows(view) == ["CLM-OLD", "CLM-MID", "CLM-D2"]
    first = view["stuck_claims"][0]
    assert first["stage"] == "moic" and first["days_at_stage"] == 30 and first["waiting_on"]["code"] == "moic"
    assert view["stuck_claims"][1]["stage"] == "anm" and view["stuck_claims"][1]["days_at_stage"] == 9
    assert [r["days_at_stage"] for r in view["stuck_claims"]] == sorted(
        (r["days_at_stage"] for r in view["stuck_claims"]), reverse=True)
    assert "CLM-FRESH" not in rows(view)  # 3 days is under the limit
    assert view["stuck_by_stage"]["bcpm"] == {"stuck": 0, "open": 1}


def test_thresholds_are_configurable(world):
    db, who = world["db"], principal(Role.BCPM, block="B1", district="D1")
    scope = StateScope.for_state("UP")
    assert "CLM-FRESH" in rows(stuck_view(db, who, scope, now=NOW, thresholds={"bcpm": 2}))
    assert "CLM-MID" not in rows(stuck_view(db, who, scope, now=NOW, thresholds={"anm": 20}))
    # Nonsense overrides are ignored, not trusted.
    view = stuck_view(db, who, scope, now=NOW, thresholds={"anm": 0, "nonsense": 1, "moic": "x"})
    assert view["thresholds_days"]["anm"] == 7 and view["thresholds_days"]["moic"] == 7 and "nonsense" not in view["thresholds_days"]


def test_out_of_scope_claims_are_never_returned(world):
    db = world["db"]
    scope = StateScope.for_state("UP")
    block = rows(stuck_view(db, principal(Role.MOIC, block="B1", district="D1"), scope, now=NOW))
    assert "CLM-B2" not in block and "CLM-D2" not in block and "CLM-BR" not in block
    district = rows(stuck_view(db, principal(Role.DISTRICT_OFFICER, district="D1"), scope, now=NOW))
    assert set(district) == {"CLM-OLD", "CLM-MID", "CLM-B2"}
    state = rows(stuck_view(db, principal(Role.STATE_OFFICER), scope, now=NOW))
    assert "CLM-BR" not in state and "CLM-D2" in state
    with pytest.raises(ScopeError):
        stuck_view(db, principal(Role.MOIC), scope, now=NOW)
    with pytest.raises(ScopeError):
        stuck_view(db, principal(Role.DISTRICT_OFFICER), scope, now=NOW)


def test_a_stage_with_no_evidence_is_unknown_and_not_stuck(world, monkeypatch):
    db = world["db"]
    monkeypatch.setitem(stuck_payments._BY_STATUS, "moic_approval_pending", None)
    view = stuck_view(db, principal(Role.BCPM, block="B1", district="D1"), StateScope.for_state("UP"), now=NOW)
    assert "CLM-OLD" not in rows(view)
    unknown = {r["claim_number"]: r for r in view["unknown_stage"]}
    assert unknown["CLM-OLD"]["stage"] == "UNKNOWN" and unknown["CLM-OLD"]["days_at_stage"] is None


def test_a_cause_is_unknown_unless_a_record_says_otherwise(world):
    db = world["db"]
    view = stuck_view(db, principal(Role.BCPM, block="B1", district="D1"), StateScope.for_state("UP"), now=NOW)
    old, mid = view["stuck_claims"][:2]
    assert old["cause"]["code"] == "UNKNOWN" and old["other_causes"] == []
    assert old["usual_cycle"]["text_hi"].startswith("सामान्य तौर पर MOIC approval") and "28 तारीख" in old["usual_cycle"]["text_hi"]
    assert old["usual_cycle"]["certainty_hi"] == "सामान्य चक्र, पक्का नहीं"
    assert "20 तारीख" in mid["usual_cycle"]["text_hi"] and mid["waiting_on"]["code"] == "anm"
    assert world["fresh"].claim_number not in rows(view)


def test_a_stored_return_reason_is_the_cause(world):
    db = world["db"]
    claim = claim_at(db, world["a"], "CLM-RET", "returned_for_correction", 12, period_month=5)
    maker = make_user(db, "bcpm", state_code="UP")
    db.add(models.ApprovalHistory(claim_id=claim.id, workflow_stage="anm_verification", decision="return_for_correction",
                                  approver_role="anm", approver_user_id=maker.id, previous_status="anm_verification_pending",
                                  new_status="returned_for_correction", reason="Register page missing",
                                  audit_event_id=make_audit(db).id))
    db.commit()
    view = stuck_view(db, principal(Role.BCPM, block="B1", district="D1"), StateScope.for_state("UP"), now=NOW)
    row = next(r for r in view["stuck_claims"] if r["claim_number"] == "CLM-RET")
    assert row["waiting_on"]["code"] == "asha" and row["cause"]["code"] == "returned_with_reason"
    assert "Register page missing" in row["cause"]["text"]


def test_past_bam_with_no_event_shows_data_quality_causes(world):
    db = world["db"]
    claim_at(db, world["a"], "CLM-NOEVT", "bam_processing_pending", 20, period_month=6)
    db.commit()
    view = stuck_view(db, principal(Role.BAM, block="B1", district="D1"), StateScope.for_state("UP"), now=NOW)
    row = next(r for r in view["stuck_claims"] if r["claim_number"] == "CLM-NOEVT")
    codes = {row["cause"]["code"], *(c["code"] for c in row["other_causes"])}
    assert row["waiting_on"]["code"] == "fams"
    assert {"no_payment_event_recorded", "identity_unmapped", "no_source_connected"} <= codes
    assert row["usual_cycle"] is None  # no usual cycle date is stated for FAMS


def test_a_negative_source_report_without_stored_reason_is_named_as_such(world, db, cfg, box):
    claim = claim_at(db, world["a"], "CLM-FAIL", "bam_processing_pending", 20, period_month=7)
    EventStore(db, UP, box, cfg).record(
        ObservedEvent(external_system="up_bank_response", source_mode=SourceMode.FILE_IMPORT,
                      event_type=LedgerEventType("payment_failed"), external_event_id="F-1", claim_ref=claim.claim_number,
                      source_timestamp=NOW - timedelta(days=11)),
        actor_identity="t", verification=VerificationResult.ATTESTED, state_code="UP", now=NOW - timedelta(days=11))
    db.commit()
    view = stuck_view(db, principal(Role.BAM, block="B1", district="D1"), StateScope.for_state("UP"), now=NOW)
    row = next(r for r in view["stuck_claims"] if r["claim_number"] == "CLM-FAIL")
    assert row["days_at_stage"] == 11 and row["waiting_on"]["code"] == "bam"
    assert row["cause"]["code"] == "rejection_reason_not_stored"
    assert row["is_demo"] is False and row["demo_badge"] is None


def test_demo_claims_are_badged_and_real_ones_are_not(db, cfg, box):
    build_demo_story(db, cfg, box, now=NOW)
    db.commit()
    admin = principal(Role.ADMIN, state=None)
    zz = StateScope.for_state(DEMO_STATE)
    officer = db.scalar(sa.select(models.User).where(models.User.role == "moic"))
    who = principal(Role.MOIC, state=DEMO_STATE, district=officer.district_code, block=officer.block_code,
                    user_id=officer.id)
    view = stuck_view(db, who, zz, now=NOW)
    by_asha = {r["asha_id"]: r for r in view["stuck_claims"]}
    assert set(by_asha) == {"DEMO-ASHA-002", "DEMO-ASHA-003", "DEMO-ASHA-004"}  # smooth and rejected are not stuck
    assert all(r["is_demo"] and r["demo_badge"]["label"] == BADGE_HI for r in by_asha.values())
    assert by_asha["DEMO-ASHA-002"]["waiting_on"]["code"] == "moic" and by_asha["DEMO-ASHA-002"]["days_at_stage"] == 12
    assert by_asha["DEMO-ASHA-004"]["waiting_on"]["code"] == "bank" and by_asha["DEMO-ASHA-004"]["days_at_stage"] == 12
    assert by_asha["DEMO-ASHA-003"]["waiting_on"]["code"] == "bam"
    ranked = [r["days_at_stage"] for r in view["stuck_claims"]]
    assert ranked == sorted(ranked, reverse=True)
    assert admin.state_code is None


@pytest.fixture
async def api(db_settings, world):
    app.dependency_overrides[get_settings] = lambda: db_settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def sign_in(api, settings, role, **fields):
    username = f"stuck-{role.value}-{len(fields)}-{abs(hash(tuple(sorted(fields.items()))))}".lower()
    with session_scope(settings) as db:
        AuthService(db, settings).create_user(username=username, password=TEST_PASSWORD, role=role, **fields)
    response = await api.post("/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}"}


async def test_the_route_is_for_bcpm_moic_bam_and_region_roles_within_their_scope(api, db_settings):
    assert (await api.get("/api/v1/tracking/stuck")).status_code == 401
    # A block account with no district limit sees its block code in every district of the state (the existing rule).
    cases = ((Role.BCPM, {"block_code": "B1"}, {"CLM-OLD", "CLM-MID", "CLM-D2"}),
             (Role.MOIC, {"block_code": "B1"}, {"CLM-OLD", "CLM-MID", "CLM-D2"}),
             (Role.DISTRICT_OFFICER, {"district_code": "D1"}, {"CLM-OLD", "CLM-MID", "CLM-B2"}))
    for role, extra, expected in cases:
        headers = await sign_in(api, db_settings, role, state_code="UP", **extra)
        response = await api.get("/api/v1/tracking/stuck", headers=headers)
        assert response.status_code == 200, (role, response.text)
        body = response.json()
        assert body["read_only"] is True
        assert {r["claim_number"] for r in body["stuck_claims"]} == expected
        assert "CLM-BR" not in response.text
    block = (await api.get("/api/v1/tracking/stuck",
                           headers=await sign_in(api, db_settings, Role.MOIC, state_code="UP", block_code="B2"))).json()
    assert [r["claim_number"] for r in block["stuck_claims"]] == ["CLM-B2"]
    for role in (Role.ASHA, Role.ANM):
        extra = {"asha_id": "ASHA-A"} if role is Role.ASHA else {}
        headers = await sign_in(api, db_settings, role, state_code="UP", **extra)
        assert (await api.get("/api/v1/tracking/stuck", headers=headers)).status_code == 403
    no_block = await sign_in(api, db_settings, Role.BCPM, state_code="UP")
    assert (await api.get("/api/v1/tracking/stuck", headers=no_block)).status_code == 403


async def test_the_page_lists_stuck_claims_for_an_officer(api, db_settings):
    username = "stuck-page-officer"
    with session_scope(db_settings) as db:
        AuthService(db, db_settings).create_user(username=username, password=TEST_PASSWORD, role=Role.MOIC,
                                                 state_code="UP", block_code="B2")
    login = await api.post("/dashboard/login", data={"username": username, "password": TEST_PASSWORD})
    assert login.status_code == 303
    page = await api.get("/dashboard/payments", params={"view": "stuck"})
    assert page.status_code == 200 and "Stuck claims, oldest first" in page.text and "CLM-B2" in page.text
    assert "CLM-OLD" not in page.text and "सामान्य चक्र, पक्का नहीं" in page.text
