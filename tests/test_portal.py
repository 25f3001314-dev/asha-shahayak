import pytest
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.config import Settings, get_settings
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.samples import load_samples
from asha_shahayak.status import StatusStore
from asha_shahayak.whatsapp import reply_for_text


@pytest.fixture
def settings(tmp_path):
    value = Settings(
        database_path=str(tmp_path / "portal.sqlite3"), session_salt="salt", portal_secret="s3cret",
        moic_password="moic-pass", payment_password="pay-pass",
    )
    app.dependency_overrides[get_settings] = lambda: value
    load_samples(value)
    yield value
    app.dependency_overrides.clear()


def client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test", follow_redirects=True)


async def login(c, role, password):
    return await c.post(f"/{role}/login", data={"username": role, "password": password})


def row(settings, asha, head, month):
    return StatusStore(settings.database_path).find(head, month, asha)


@pytest.mark.asyncio
async def test_portals_need_their_own_login(settings):
    async with client() as c:
        assert "Sign in" in (await c.get("/moic")).text
        bad = await login(c, "moic", "wrong")
        assert bad.status_code == 401
        ok = await login(c, "moic", "moic-pass")
        assert "Sign out" in ok.text and "ASHA-101" in ok.text
        # a MOIC session cannot open the payment portal
        assert "Sign in" in (await c.get("/payment")).text
        await c.get("/logout")
        assert "Sign in" in (await c.get("/moic")).text


@pytest.mark.asyncio
async def test_three_separate_sample_ashas(settings):
    async with client() as c:
        page = (await login(c, "moic", "moic-pass")).text
    for asha in ("ASHA-101", "ASHA-102", "ASHA-103"):
        assert asha in page
    assert "No entries yet" not in page


@pytest.mark.asyncio
async def test_moic_approves_payment_officer_pays_and_bot_sees_it(settings):
    target = row(settings, "ASHA-101", "vaccination", "march")
    async with client() as moic, client() as pay:
        await login(moic, "moic", "moic-pass")
        await login(pay, "payment", "pay-pass")
        # payment officer cannot pay before MOIC approval
        early = await pay.post(f"/payment/rows/{target['id'] if 'id' in target else 0}/pay", data={"reference": "X"})
        assert "Error" in early.text
        ids = {(r["asha_id"], r["head"], r["month"]): r["id"] for r in StatusStore(settings.database_path).rows_with_id()}
        rid = ids[("ASHA-101", "vaccination", "march")]
        approved = await moic.post(f"/moic/rows/{rid}/approve", data={"approved_amount": "280"})
        assert "Approved ASHA-101" in approved.text
        assert row(settings, "ASHA-101", "vaccination", "march")["stage"] == "bam_pending"
        # payment officer now sees it and the MOIC action in the shared log
        paypage = (await pay.get("/payment")).text
        assert "approved ₹280" in paypage
        assert "Payment reference" in paypage
        no_ref = await pay.post(f"/payment/rows/{rid}/pay", data={"reference": " "})
        assert "Error" in no_ref.text
        paid = await pay.post(f"/payment/rows/{rid}/pay", data={"reference": "UTR123"})
        assert "Funding of ₹280" in paid.text
    final = row(settings, "ASHA-101", "vaccination", "march")
    assert final["stage"] == "paid" and final["approved_amount"] == 280 and "UTR123" in final["remark"]
    # a second payment of the same row is refused
    async with client() as pay:
        await login(pay, "payment", "pay-pass")
        again = await pay.post(f"/payment/rows/{rid}/pay", data={"reference": "UTR999"})
        assert "Error" in again.text


@pytest.mark.asyncio
async def test_moic_reject_needs_reason_and_bot_tells_asha(settings):
    rid = {(r["asha_id"], r["head"], r["month"]): r["id"]
           for r in StatusStore(settings.database_path).rows_with_id()}[("ASHA-102", "home_visit", "march")]
    async with client() as moic:
        await login(moic, "moic", "moic-pass")
        assert "reason is required" in (await moic.post(f"/moic/rows/{rid}/reject", data={"reason": ""})).text
        done = await moic.post(f"/moic/rows/{rid}/reject", data={"reason": "Visit register missing"})
        assert "Rejected ASHA-102" in done.text
    updated = row(settings, "ASHA-102", "home_visit", "march")
    assert updated["stage"] == "rejected"
    registry = AshaRegistry(settings.database_path, settings.session_salt)
    assert registry.ids() == {"ASHA-101", "ASHA-102", "ASHA-103"}
    from demo_test_bot import main as demo
    demo.settings = settings
    reply, _ = demo.payment_status_reply("ASHA-102")
    assert "अस्वीकृत" in reply and "Visit register missing" in reply


@pytest.mark.asyncio
async def test_tampered_cookie_is_rejected(settings):
    async with client() as c:
        c.cookies.set("asha_portal", "moic|moic|9999999999|deadbeef")
        assert "Sign in" in (await c.get("/moic")).text


@pytest.mark.asyncio
async def test_signed_in_moic_opens_dashboard_without_token(settings):
    async with client() as c:
        assert (await c.get("/dashboard")).status_code == 401
        await login(c, "moic", "moic-pass")
        assert (await c.get("/dashboard")).status_code == 200


@pytest.mark.asyncio
async def test_home_page_links_to_logins():
    async with client() as c:
        page = await c.get("/")
    assert page.status_code == 200 and "/moic/login" in page.text and "/payment/login" in page.text
