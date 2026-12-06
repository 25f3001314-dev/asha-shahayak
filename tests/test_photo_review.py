"""The MOIC review screen for photo claims: photo, read data, warnings, three decisions.
Offline: the reader is the scripted mock and nothing is sent anywhere."""

import re

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.auth.service import AuthService
from asha_shahayak.config import get_settings
from asha_shahayak.db import models
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import Role
from tests.conftest import TEST_PASSWORD
from tests.test_claims_intake_pipeline import ASHA, JPEG, good_form, row
from tests.test_photo_whatsapp import decide, world  # noqa: F401  (fixture)

CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
PAYMENT_WORDS = re.compile(r"payment|paid|भुगतान|पेमेंट", re.IGNORECASE)


def make_ui_user(settings, username, role, **fields):
    with session_scope(settings) as db:
        AuthService(db, settings).create_user(username=username, password=TEST_PASSWORD, role=role, **fields)


@pytest.fixture
async def portal(world):
    settings = world["settings"]
    make_ui_user(settings, "moic-ui", Role.MOIC, state_code="UP", district_code="D1", block_code="B1")
    make_ui_user(settings, "moic-far", Role.MOIC, state_code="UP", district_code="D9", block_code="B9")
    make_ui_user(settings, "bcpm-ui", Role.BCPM, state_code="UP", district_code="D1", block_code="B1")
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        yield world
    finally:
        app.dependency_overrides.clear()


async def sign_in(username):
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    response = await client.post("/dashboard/login", data={"username": username, "password": TEST_PASSWORD})
    assert response.status_code == 303, response.text
    return client


def make_claim_at_moic(w, form=None):
    """Photo, yes, then the real ANM and BCPM steps. Returns the claim."""
    svc = w["service"]
    if form is not None:
        w["reader"].outcomes = [form]
    svc.submit_photo(w["db"], channel="demo-bot", message_id="m1", bound_asha_id=ASHA, content=JPEG)
    svc.answer(w["db"], channel="demo-bot", message_id="m2", bound_asha_id=ASHA, yes=True)
    w["db"].expire_all()
    decide(w, "anm", "anm")
    decide(w, "bcpm", "bcpm")
    w["db"].expire_all()
    return w["db"].scalar(sa.select(models.Claim))


async def page_of(client, claim):
    page = await client.get(f"/dashboard/claims/{claim.id}")
    assert page.status_code == 200, page.text
    return page


async def test_pending_list_page_photo_and_warnings(portal):
    w = portal
    claim = make_claim_at_moic(w, good_form(rows=[row(), row("A12", 2, 40000, confidence=0.5)]))
    client = await sign_in("moic-ui")
    dash = await client.get("/dashboard")
    assert "MOIC Portal" in dash.text and claim.claim_number in dash.text and f"/dashboard/claims/{claim.id}" in dash.text

    page = await page_of(client, claim)
    html = page.text
    assert "MOIC Portal" in html and ASHA in html and "A5" in html and "A12" in html
    assert "डेमो दर" in html and "&#9888;" in html  # a warning mark on the unclear line
    assert "साफ़ नहीं है" in html
    assert 'name="decision" value="approve"' in html and 'value="reject"' in html and 'value="return"' in html
    assert 'name="expected_version"' in html and 'name="csrf_token"' in html
    assert "zoom-in" in html and f"/dashboard/claims/{claim.id}/photo" in html
    assert 'name="amount' not in html and not PAYMENT_WORDS.search(html)

    photo = await client.get(f"/dashboard/claims/{claim.id}/photo")
    assert photo.status_code == 200 and photo.content == JPEG and photo.headers["content-type"] == "image/jpeg"
    assert photo.headers["cache-control"].startswith("no-store") and photo.headers["x-content-type-options"] == "nosniff"
    audited = w["db"].scalar(sa.select(sa.func.count()).select_from(models.AuditEvent).where(
        models.AuditEvent.action == "claims_intake.photo_read", models.AuditEvent.outcome == "success"))
    assert audited == 1
    await client.aclose()


async def test_out_of_scope_officer_gets_no_page_no_photo_and_a_denied_audit_row(portal):
    w = portal
    claim = make_claim_at_moic(w)
    far = await sign_in("moic-far")
    assert (await far.get(f"/dashboard/claims/{claim.id}")).status_code == 404
    photo = await far.get(f"/dashboard/claims/{claim.id}/photo")
    assert photo.status_code == 404 and photo.content != JPEG
    assert (await far.get("/dashboard")).text.count(claim.claim_number) == 0  # not in her list
    denied = w["db"].scalar(sa.select(sa.func.count()).select_from(models.AuditEvent).where(
        models.AuditEvent.action == "claims_intake.photo_read", models.AuditEvent.outcome == "denied"))
    assert denied == 1
    decision = await far.post(f"/dashboard/claims/{claim.id}/decision",
                              data={"decision": "approve", "expected_version": claim.version, "csrf_token": "0" * 64})
    assert decision.status_code == 403
    await far.aclose()


async def test_only_the_moic_role_reaches_the_screen(portal):
    claim = make_claim_at_moic(portal)
    bcpm = await sign_in("bcpm-ui")
    assert (await bcpm.get(f"/dashboard/claims/{claim.id}")).status_code == 403
    assert (await bcpm.get(f"/dashboard/claims/{claim.id}/photo")).status_code == 403
    await bcpm.aclose()
    anon = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    assert (await anon.get(f"/dashboard/claims/{claim.id}/photo")).status_code == 401
    await anon.aclose()


async def post_decision(client, claim, decision, reason="", version=None, **extra):
    token = CSRF.search((await page_of(client, claim)).text)
    data = {"decision": decision, "reason": reason, "csrf_token": token.group(1) if token else "",
            "expected_version": claim.version if version is None else version, **extra}
    return await client.post(f"/dashboard/claims/{claim.id}/decision", data=data)


def history(w, claim):
    w["db"].expire_all()
    return w["db"].scalars(sa.select(models.ApprovalHistory).where(models.ApprovalHistory.claim_id == claim.id)
                           .order_by(models.ApprovalHistory.created_at)).all()


async def test_reject_and_return_need_a_reason_and_land_in_history_and_audit(portal):
    w = portal
    claim = make_claim_at_moic(w)
    client = await sign_in("moic-ui")
    for decision in ("reject", "return"):
        response = await post_decision(client, claim, decision, "  ")
        assert response.status_code == 422 and "reason" in response.text
    w["db"].expire_all()
    assert w["db"].get(models.Claim, claim.id).status == "bcpm_verified"

    response = await post_decision(client, claim, "reject", "हस्ताक्षर नहीं है")
    assert response.status_code == 303 and "done=reject" in response.headers["location"]
    last = history(w, claim)[-1]
    assert (last.workflow_stage, last.decision, last.reason, last.approver_role) == (
        "moic_approval", "reject", "हस्ताक्षर नहीं है", "moic")
    audit = w["db"].scalar(sa.select(models.AuditEvent).where(models.AuditEvent.action == "claims.moic.reject"))
    assert audit.resource_id == str(claim.id) and audit.actor_label
    assert w["db"].get(models.Claim, claim.id).status == "rejected"
    shown = await client.get(response.headers["location"])
    assert "अस्वीकार किया गया" in shown.text and not PAYMENT_WORDS.search(shown.text)
    await client.aclose()


async def test_return_and_approve_work_and_an_amount_field_is_ignored(portal):
    w = portal
    claim = make_claim_at_moic(w)
    before = (claim.calculated_amount_paise, claim.eligible_amount_paise)
    client = await sign_in("moic-ui")
    response = await post_decision(client, claim, "approve", amount="999999", amount_paise="99999900", approved_amount="9999")
    assert response.status_code == 303
    w["db"].expire_all()
    done = w["db"].get(models.Claim, claim.id)
    assert done.status == "moic_approved" and done.approved_amount_paise == before[1] == before[0]
    assert history(w, claim)[-1].decision == "approve"
    # a second click on a claim that moved on is refused, not applied twice
    count = len(history(w, claim))
    token = CSRF.search((await client.get("/dashboard")).text).group(1)
    again = await client.post(f"/dashboard/claims/{claim.id}/decision", data={
        "decision": "approve", "expected_version": claim.version, "csrf_token": token})
    assert again.status_code == 409 and len(history(w, claim)) == count
    await client.aclose()


async def test_return_for_correction(portal):
    w = portal
    claim = make_claim_at_moic(w)
    client = await sign_in("moic-ui")
    response = await post_decision(client, claim, "return", "A12 की संख्या जाँचें")
    assert response.status_code == 303
    w["db"].expire_all()
    assert w["db"].get(models.Claim, claim.id).status == "returned_for_correction"
    await client.aclose()


async def test_stale_version_csrf_and_bad_input_are_refused(portal):
    w = portal
    claim = make_claim_at_moic(w)
    client = await sign_in("moic-ui")
    stale = await post_decision(client, claim, "approve", version=claim.version + 5)
    assert stale.status_code == 409 and "reload" in stale.text
    assert (await post_decision(client, claim, "bogus")).status_code == 422
    assert (await post_decision(client, claim, "approve", version="x")).status_code == 422
    no_csrf = await client.post(f"/dashboard/claims/{claim.id}/decision",
                                data={"decision": "approve", "expected_version": claim.version})
    assert no_csrf.status_code == 403
    w["db"].expire_all()
    assert w["db"].get(models.Claim, claim.id).status == "bcpm_verified"
    refused = w["db"].scalar(sa.select(sa.func.count()).select_from(models.AuditEvent).where(
        models.AuditEvent.action == "claims.moic.refused"))
    assert refused >= 1
    await client.aclose()


async def test_the_maker_cannot_decide_their_own_claim(portal):
    """A MOIC account that built the claim is refused by the same transition rule."""
    w = portal
    claim = make_claim_at_moic(w)
    client = await sign_in("moic-ui")
    with session_scope(w["settings"]) as db:
        user = db.scalar(sa.select(models.User).where(models.User.username == "moic-ui"))
        event = models.AuditEvent(action="test.seed", outcome="success")
        db.add(event)
        db.flush()
        db.add(models.ApprovalHistory(
            claim_id=claim.id, workflow_stage="anm_verification", approver_user_id=user.id, approver_role="anm",
            decision="approve", previous_status="anm_verification_pending", new_status="anm_verified",
            audit_event_id=event.id))
    response = await post_decision(client, claim, "approve")
    assert response.status_code == 403 and "same person" in response.text
    await client.aclose()
