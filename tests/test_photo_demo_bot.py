"""The browser demo bot sends photos through the same pipeline as WhatsApp. Offline: scripted
reader, no Sarvam, no Meta."""

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient

from asha_shahayak import whatsapp
from asha_shahayak.api import app
from asha_shahayak.auth.service import AuthService
from asha_shahayak.claims_intake import messages
from asha_shahayak.config import get_settings
from asha_shahayak.db import models
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import Role
from tests.conftest import TEST_PASSWORD
from tests.test_claims_intake_pipeline import ASHA, JPEG
from tests.test_photo_whatsapp import decide, world  # noqa: F401  (fixture)


@pytest.fixture
async def demo(world, monkeypatch):
    from demo_test_bot import main as demo_main

    settings = world["settings"].model_copy(update=dict(demo_enabled=True))
    world["settings"] = settings
    monkeypatch.setattr(demo_main, "settings", settings)
    monkeypatch.setattr(demo_main, "selected_asha_id", None)
    demo_main._sessions.clear()
    with session_scope(settings) as db:
        AuthService(db, settings).create_user(
            username="demo-asha", password=TEST_PASSWORD, role=Role.ASHA, asha_id=ASHA, state_code="UP")
        AuthService(db, settings).create_user(
            username="other-asha", password=TEST_PASSWORD, role=Role.ASHA, asha_id="ASHA-OTHER", state_code="UP")
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            world["client"] = client
            yield world
    finally:
        app.dependency_overrides.clear()


async def login(client, username="demo-asha"):
    response = await client.post("/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD})
    return {"authorization": f"Bearer {response.json()['access_token']}", "x-session-id": "abcdefgh"}


async def send_photo(w, headers, content=JPEG, content_type="image/jpeg", **params):
    return await w["client"].post("/api/photo", content=content, params=params,
                                  headers={**headers, "content-type": content_type})


def claims_count(w):
    w["db"].expire_all()
    return w["db"].scalar(sa.select(sa.func.count()).select_from(models.Claim))


async def test_photo_needs_sign_in_and_the_demo_switch(demo, monkeypatch):
    w = demo
    assert (await send_photo(w, {})).status_code == 401
    off = w["settings"].model_copy(update=dict(demo_enabled=False))
    app.dependency_overrides[get_settings] = lambda: off
    assert (await send_photo(w, await login(w["client"]))).status_code == 404


async def test_photo_runs_the_same_pipeline_then_yes_makes_the_claim(demo):
    w = demo
    headers = await login(w["client"])
    response = await send_photo(w, headers)
    body = response.json()
    assert response.status_code == 200 and body["status"] == "awaiting_confirmation"
    assert body["received"] == messages.RECEIVED and "हाँ या नहीं" in body["reply"]
    assert body["asha_id"] == ASHA and w["reader"].calls == 1
    assert claims_count(w) == 0
    submission = w["db"].scalar(sa.select(models.PhotoClaimSubmission))
    assert submission.channel == "demo-bot"  # the shared service, not a second path

    yes = await w["client"].post("/api/text", json={"text": "हाँ"}, headers=headers)
    assert "ANM के पास" in yes.json()["reply"] and claims_count(w) == 1


async def test_no_records_nothing(demo):
    w = demo
    headers = await login(w["client"])
    await send_photo(w, headers)
    no = await w["client"].post("/api/text", json={"text": "नहीं"}, headers={**headers})
    assert no.json()["reply"] == messages.DECLINED and claims_count(w) == 0


async def test_limits_empty_too_large_and_wrong_type(demo):
    w = demo
    headers = await login(w["client"])
    assert (await send_photo(w, headers, content=b"")).status_code == 400
    assert (await send_photo(w, headers, content=b"x" * (w["settings"].photo_max_bytes + 1))).status_code == 413
    assert (await send_photo(w, headers, content_type="text/html")).status_code == 415
    body = (await send_photo(w, headers, content=b"not an image at all")).json()
    assert body["status"] == "unsupported" and body["reply"] == messages.UNSUPPORTED
    assert w["reader"].calls == 0 and claims_count(w) == 0


async def test_flag_off_gives_the_polite_message_and_records_nothing(demo, monkeypatch):
    from demo_test_bot import main as demo_main
    w = demo
    headers = await login(w["client"])
    monkeypatch.setattr(demo_main, "settings", w["settings"].model_copy(update=dict(photo_claims_enabled=False)))
    body = (await send_photo(w, headers)).json()
    assert body["status"] == "disabled" and "फ़ोटो से दावा अभी चालू नहीं है" in body["reply"]
    assert w["reader"].calls == 0
    w["db"].expire_all()
    assert w["db"].scalar(sa.select(sa.func.count()).select_from(models.PhotoClaimSubmission)) == 0


async def test_voice_failure_falls_back_to_text(demo, monkeypatch):
    from demo_test_bot import main as demo_main
    w = demo

    async def broken(text):
        raise RuntimeError("tts down")

    monkeypatch.setattr(demo_main, "synthesize_hindi", broken)
    body = (await send_photo(w, await login(w["client"]))).json()
    assert "हाँ या नहीं" in body["reply"] and "audio_base64" not in body and body["audio_error"]


async def test_moic_reject_shows_in_the_chat_and_why_answers(demo):
    w = demo
    headers = await login(w["client"])
    await send_photo(w, headers)
    await w["client"].post("/api/text", json={"text": "हाँ"}, headers=headers)
    decide(w, "anm", "anm")
    decide(w, "bcpm", "bcpm")
    decide(w, "moic", "moic", "reject", "यह गतिविधि इस महीने पहले ही शामिल है")
    notices = (await w["client"].get("/api/notices", headers=headers)).json()["notices"]
    texts = [n["reply"] for n in notices]
    assert len(texts) == 3 and "BCPM के पास" in texts[0] and "MOIC के पास" in texts[1]
    assert "अस्वीकार" in texts[2] and "यह गतिविधि इस महीने पहले ही शामिल है" in texts[2]
    assert (await w["client"].get("/api/notices", headers=headers)).json()["notices"] == []  # shown once

    why = await w["client"].post("/api/text", json={"text": "क्यों reject हुआ?"}, headers=headers)
    assert "यह गतिविधि इस महीने पहले ही शामिल है" in why.json()["reply"]
    where = await w["client"].post("/api/text", json={"text": "मेरा दावा कहाँ है?"}, headers=headers)
    assert "दावा जमा हुआ" in where.json()["reply"] and "MOIC ने" in where.json()["reply"]


async def test_another_asha_never_sees_her_notices_or_claim(demo):
    w = demo
    headers = await login(w["client"])
    await send_photo(w, headers)
    await w["client"].post("/api/text", json={"text": "हाँ"}, headers=headers)
    decide(w, "anm", "anm")
    other = await login(w["client"], "other-asha")
    assert (await w["client"].get("/api/notices", headers=other)).json()["notices"] == []
    reply = await w["client"].post("/api/text", json={"text": "मेरा दावा कहाँ है?"}, headers=other)
    assert "दावा जमा हुआ" not in reply.json()["reply"] and "ANM ने" not in reply.json()["reply"]
    assert w["db"].scalar(sa.select(sa.func.count()).select_from(models.PhotoClaimSubmission)) == 1
