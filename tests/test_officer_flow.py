"""MOIC approves/rejects, the payment officer records funding, both see one log."""

import re

from asha_shahayak.config import Settings
from asha_shahayak.db.enums import Role
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.status import StatusStore

from .test_dashboard_security import CSRF_FIELD, sign_in

SALT = "test-salt"


def csrf(html: str) -> str:
    return CSRF_FIELD.search(html).group(1)


def row_id(settings: Settings, asha: str, head: str, month: str) -> int:
    return next(r["id"] for r in StatusStore(settings.database_path).rows_with_id()
                if (r["asha_id"], r["head"], r["month"]) == (asha, head, month))


async def load_samples(client, settings):
    settings.session_salt = SALT
    page = await client.get("/dashboard/approvals")
    assert page.status_code == 200 and "Load 3 sample ASHAs" in page.text
    done = await client.post("/dashboard/samples", data={"csrf_token": csrf(page.text)})
    assert done.status_code == 303


async def test_pages_need_the_right_role(client, make_user):
    assert (await client.get("/dashboard/approvals")).status_code == 401
    await sign_in(client, make_user(Role.BAM))
    assert (await client.get("/dashboard/funding")).status_code == 200
    assert (await client.get("/dashboard/approvals")).status_code == 403


async def test_full_flow_and_bot_sees_it(client, make_user, settings):
    moic, bam = make_user(Role.MOIC), make_user(Role.BAM)
    await sign_in(client, moic)
    await load_samples(client, settings)
    page = (await client.get("/dashboard/approvals")).text
    assert all(a in page for a in ("ASHA-101", "ASHA-102", "ASHA-103")) and "Sign out" in page
    assert "No entries yet" not in page
    rid = row_id(settings, "ASHA-101", "vaccination", "march")
    token = csrf(page)
    # CSRF is enforced and the amount cannot exceed the claim
    assert (await client.post(f"/dashboard/approvals/{rid}/approve", data={})).status_code == 403
    too_much = await client.post(f"/dashboard/approvals/{rid}/approve",
                                 data={"csrf_token": token, "approved_amount": "999"}, follow_redirects=True)
    assert "cannot be more than the claimed" in too_much.text
    ok = await client.post(f"/dashboard/approvals/{rid}/approve",
                           data={"csrf_token": token, "approved_amount": "280"}, follow_redirects=True)
    assert "Approved ASHA-101" in ok.text
    assert StatusStore(settings.database_path).get_row(rid)["stage"] == "bam_pending"

    await client.post("/dashboard/logout", data={"csrf_token": csrf(ok.text)})
    await sign_in(client, bam)
    pay = (await client.get("/dashboard/funding")).text
    assert "approved ₹280" in pay  # MOIC's action is visible in the shared log
    token = csrf(pay)
    blank = await client.post(f"/dashboard/funding/{rid}/pay", data={"csrf_token": token, "reference": " "},
                              follow_redirects=True)
    assert "enter the payment reference" in blank.text
    paid = await client.post(f"/dashboard/funding/{rid}/pay", data={"csrf_token": token, "reference": "UTR123"},
                             follow_redirects=True)
    assert "Funding of ₹280" in paid.text
    final = StatusStore(settings.database_path).get_row(rid)
    assert final["stage"] == "paid" and final["approved_amount"] == 280 and "UTR123" in final["remark"]
    again = await client.post(f"/dashboard/funding/{rid}/pay", data={"csrf_token": token, "reference": "X"},
                              follow_redirects=True)
    assert "no longer in the stage" in again.text


async def test_reject_needs_reason_and_asha_is_told(client, make_user, settings):
    await sign_in(client, make_user(Role.MOIC))
    await load_samples(client, settings)
    rid = row_id(settings, "ASHA-102", "home_visit", "march")
    token = csrf((await client.get("/dashboard/approvals")).text)
    none = await client.post(f"/dashboard/approvals/{rid}/reject", data={"csrf_token": token, "reason": ""},
                             follow_redirects=True)
    assert "reason is required" in none.text
    done = await client.post(f"/dashboard/approvals/{rid}/reject",
                             data={"csrf_token": token, "reason": "Visit register missing"}, follow_redirects=True)
    assert "Rejected ASHA-102" in done.text
    from demo_test_bot import main as demo
    demo.settings = settings
    reply, _ = demo.payment_status_reply("ASHA-102")
    assert "अस्वीकृत" in reply and "Visit register missing" in reply


async def test_open_demo_chat_needs_no_sign_in_only_when_switched_on(client, settings):
    settings.demo_enabled = True
    assert (await client.post("/api/text", json={"text": "ASHA-101"})).status_code == 401
    settings.demo_open_chat = True
    health = (await client.get("/api/health")).json()
    assert health["open_chat"] is True
    assert (await client.post("/api/text", json={"text": "ASHA-101"})).status_code == 200


async def test_photo_form_rows_reach_the_moic_page_then_payment_then_the_bot(client, make_user, settings):
    store = StatusStore(settings.database_path)
    assert store.add_photo_rows(
        "ASHA-201", "march", [("vaccination", 300, 3), ("home_visit", 450, 9)],
        intake_id="11111111-1111-1111-1111-111111111111", claim_number="CLM-1", stage_date="2026-03-30") == 2
    assert store.add_photo_rows("ASHA-201", "march", [("vaccination", 300, 3)], intake_id="x",
                                claim_number="CLM-1", stage_date="2026-03-30") == 0  # no duplicates
    await sign_in(client, make_user(Role.MOIC))
    page = (await client.get("/dashboard/approvals")).text
    assert "photo-claims/11111111-1111-1111-1111-111111111111/document" in page and "ASHA-201" in page
    rid = row_id(settings, "ASHA-201", "vaccination", "march")
    ok = await client.post(f"/dashboard/approvals/{rid}/approve", follow_redirects=True,
                           data={"csrf_token": csrf(page), "approved_amount": "300", "comment": "Checked the form"})
    assert "Approved ASHA-201" in ok.text and "Checked the form" in ok.text
    assert StatusStore(settings.database_path).get_row(rid)["stage"] == "bam_pending"
