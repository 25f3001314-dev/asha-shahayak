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


REGISTRY = b"asha_id,phone_number\nASHA-101,9876501001\nASHA-102,9876501002\nASHA-103,9876501003\n"
STATUS = (
    b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
    b"ASHA-101,january,vaccination,300,300,paid,2026-01-28\n"
    b"ASHA-101,february,home_visit,450,450,bam_pending,2026-02-25\n"
    b"ASHA-101,march,vaccination,300,300,moic_pending,2026-03-30\n"
    b"ASHA-102,february,institutional_delivery,600,600,paid,2026-02-27\n"
    b"ASHA-102,march,home_visit,450,300,moic_pending,2026-03-30\n"
    b"ASHA-102,march,family_planning,150,150,anm_pending,\n"
    b"ASHA-103,january,family_planning,150,0,rejected,2026-02-02\n"
    b"ASHA-103,february,vaccination,300,300,bam_pending,2026-02-26\n"
    b"ASHA-103,march,institutional_delivery,600,600,moic_pending,2026-03-30\n"
)


async def load_samples(client, settings):
    """Test fixture data only: the app itself ships no sample ASHAs."""
    settings.session_salt = SALT
    AshaRegistry(settings.database_path, SALT).import_csv(REGISTRY, replace=True)
    StatusStore(settings.database_path).import_csv(STATUS, replace=True)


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
    assert "Approved ₹280" in pay  # MOIC's action is visible in the shared log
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
    assert "Approved ASHA-201" in ok.text
    assert "Checked the form" in (await client.get("/dashboard/asha/ASHA-201")).text
    assert StatusStore(settings.database_path).get_row(rid)["stage"] == "bam_pending"


async def test_register_an_asha_and_no_sample_data_ships(client, make_user, settings):
    settings.session_salt = SALT
    await sign_in(client, make_user(Role.MOIC))
    page = (await client.get("/dashboard/approvals")).text
    assert "Load 3 sample" not in page and "CHC Ramnagar" in page and "Register a new ASHA" in page
    bad = await client.post("/dashboard/ashas", follow_redirects=True,
                            data={"csrf_token": csrf(page), "asha_id": "A,1", "name": "X", "phone": "919876543210"})
    assert "ASHA ID can only have" in bad.text
    ok = await client.post("/dashboard/ashas", follow_redirects=True,
                           data={"csrf_token": csrf(page), "asha_id": "asha-9", "name": "Sunita Devi", "phone": "91 9876543210"})
    assert "Registered ASHA-9" in ok.text and "ASHA-9" in ok.text
    assert AshaRegistry(settings.database_path, SALT).ids() == {"ASHA-9"}


async def test_login_page_offers_both_roles(client):
    page = (await client.get("/dashboard/login")).text
    assert "Login as MOIC" in page and "Login as Payment officer" in page


async def test_chat_photo_endpoint_validates_and_replies(client, settings, monkeypatch):
    settings.demo_enabled = True
    settings.demo_open_chat = True
    assert (await client.post("/api/photo", content=b"")).status_code == 400
    assert (await client.post("/api/photo", content=b"not an image at all")).status_code == 415
    # A real-looking JPEG from an unregistered chat session is told to register first.
    r = await client.post("/api/photo", content=b"\xff\xd8\xff" + b"0" * 64, headers={"x-session-id": "session-two"})
    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "photo" and body["replies"]
    assert any("सत्यापित नहीं" in t or "register" in t for t in body["replies"])


async def test_expired_session_form_post_goes_back_to_sign_in(client):
    r = await client.post("/dashboard/ashas", data={"asha_id": "ASHA-1", "name": "x", "phone": "919876543210"},
                          follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/login"


async def test_naming_an_asha_in_the_open_demo_chat_links_the_chat_for_photos(client, settings, monkeypatch):
    import demo_test_bot.main as demo_main

    monkeypatch.setattr(demo_main, "settings", settings)
    settings.demo_enabled = True
    settings.demo_open_chat = True
    settings.session_salt = SALT
    registry = AshaRegistry(settings.database_path, SALT)
    registry.import_csv(b"asha_id,phone_number\nASHA-101,919876543210\n")
    r = await client.post("/api/text", json={"text": "ASHA-101"}, headers={"x-session-id": "session-one"})
    assert r.status_code == 200
    from demo_test_bot.main import _scoped_session

    sender = "demo-" + _scoped_session(demo_main.Principal(
        username="demo-guest", role=Role.ASHA, auth_method="demo_guest", permissions=frozenset()), "session-one")
    assert registry.resolve_sender(sender) == "ASHA-101"


async def test_photo_in_open_demo_chat_asks_for_the_id_first_not_for_verification(client, settings, monkeypatch):
    import demo_test_bot.main as demo_main

    monkeypatch.setattr(demo_main, "settings", settings)
    settings.demo_enabled = True
    settings.demo_open_chat = True
    settings.session_salt = SALT
    r = await client.post("/api/photo", content=b"\xff\xd8\xff" + b"0" * 64, headers={"x-session-id": "session-three"})
    assert "ASHA ID" in r.json()["replies"][0] and "सत्यापित" not in r.json()["replies"][0]


async def test_open_demo_chat_adds_a_new_asha_id_by_itself(client, settings, monkeypatch):
    import demo_test_bot.main as demo_main

    monkeypatch.setattr(demo_main, "settings", settings)
    settings.demo_enabled = True
    settings.demo_open_chat = True
    settings.session_salt = SALT
    r = await client.post("/api/text", json={"text": "ASHA-106"}, headers={"x-session-id": "session-four"})
    assert "चुन ली गई" in r.json()["reply"]
    assert "ASHA-106" in AshaRegistry(settings.database_path, SALT).ids()
    from asha_shahayak.db.engine import session_scope
    from asha_shahayak.db.models import Worker

    with session_scope(settings) as db:
        assert db.query(Worker).filter(Worker.asha_id == "ASHA-106").count() == 1
    bad = await client.post("/api/text", json={"text": "ASHA-1; DROP"}, headers={"x-session-id": "session-four"})
    assert bad.status_code == 200


async def test_register_and_approved_pages_have_back_but_no_sign_out(client, make_user, settings):
    settings.session_salt = SALT
    await sign_in(client, make_user(Role.MOIC))
    await load_samples(client, settings)
    main = (await client.get("/dashboard/approvals")).text
    assert "Sign out" in main and "Back" not in main and "Register an ASHA" not in main
    register = (await client.get("/dashboard/register")).text
    assert "Register a new ASHA" in register and "Back" in register and "Sign out" not in register
    approved = (await client.get("/dashboard/approved")).text
    assert "Approved, waiting for funding" in approved and "Back" in approved and "ASHA-101" in approved


async def test_asha_cards_open_a_detail_page_with_back(client, make_user, settings):
    settings.session_salt = SALT
    await sign_in(client, make_user(Role.MOIC))
    await load_samples(client, settings)
    main = (await client.get("/dashboard/approvals")).text
    assert "/dashboard/asha/ASHA-101" in main and "Record of each ASHA" not in main
    detail = await client.get("/dashboard/asha/ASHA-101")
    assert detail.status_code == 200 and "ASHA-101" in detail.text and "Back" in detail.text
    assert (await client.get("/dashboard/asha/bad id!")).status_code == 404
