"""Section 8 of the requirement, end to end and offline: the demo launcher's own setup, the demo
bot as the ASHA, demo-fast-forward, the MOIC Portal, then the ASHA's questions.

Nothing is mocked except the network: the reader is the launcher's offline script (the real
`ASHA_DOC_READER=mock` path), the transitions are the real ones, and TTS has no key so the bot
falls back to text. Everything here is SYNTHETIC demo data."""

import json
import re

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient

from asha_shahayak import demo_up
from asha_shahayak.api import app
from asha_shahayak.cli import main
from asha_shahayak.config import get_settings
from asha_shahayak.db import models
from asha_shahayak.db.engine import session_scope
from tests.test_claims_intake_pipeline import JPEG
from tests.test_demo_up import clean_env  # noqa: F401  (fixture)

CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')


@pytest.fixture
async def demo_world(tmp_path, clean_env, monkeypatch):  # noqa: F811
    from demo_test_bot import main as demo_main

    run = demo_up.prepare(tmp_path / "demo_run")
    settings = get_settings()
    monkeypatch.setattr(demo_main, "settings", settings)
    monkeypatch.setattr(demo_main, "selected_asha_id", None)
    demo_main._sessions.clear()
    from asha_shahayak.claims_intake import demo_reader

    monkeypatch.setattr(demo_reader, "_shared", demo_reader.DemoScriptReader())
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        yield settings, run.password
    finally:
        app.dependency_overrides.clear()


async def bot_login(client, password):
    response = await client.post("/api/v1/auth/login", json={"username": "demo-asha1", "password": password})
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}", "x-session-id": "abcdefgh"}


def claims(settings):
    with session_scope(settings) as db:
        return [(c.claim_number, c.status, c.version) for c in db.scalars(
            sa.select(models.Claim).join(models.Worker, models.Worker.id == models.Claim.worker_id)
            .where(models.Worker.asha_id == "DEMO-ASHA-001", models.Claim.claim_number.like("CLM-ZZ-%"))
            .join(models.PhotoClaimSubmission, models.PhotoClaimSubmission.claim_id == models.Claim.id)
            .order_by(models.Claim.created_at))]


async def test_section_8_script_runs_offline(demo_world, capsys):
    settings, password = demo_world
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await bot_login(client, password)

        async def photo():
            return (await client.post("/api/photo", content=JPEG, headers={**headers, "content-type": "image/jpeg"})).json()

        async def say(text):
            return (await client.post("/api/text", json={"text": text}, headers=headers)).json()["reply"]

        # 1-2. a form with a missing item first: the bot says what is missing, nothing is recorded
        first = await photo()
        assert first["status"] == "incomplete" and "संख्या" in first["reply"] and "पंक्ति 2" in first["reply"]
        assert claims(settings) == []

        # a good form, then "yes"; a second good form (with a faint line) for the second claim
        second = await photo()
        assert second["status"] == "awaiting_confirmation" and "हाँ या नहीं" in second["reply"]
        assert "ANM के पास" in await say("हाँ")
        third = await photo()
        assert third["status"] == "awaiting_confirmation" and third["verdict"] == "review"
        assert "ANM के पास" in await say("हाँ")
        made = claims(settings)
        assert len(made) == 2 and {m[1] for m in made} == {"anm_verification_pending"}

        # 3. demo-fast-forward: real ANM and BCPM steps by the demo accounts, SYNTHETIC mark
        assert main(["demo-fast-forward"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert "SYNTHETIC" in out["mark"] and [s["step"] for s in out["steps"]] == ["anm", "bcpm", "anm", "bcpm"]
        made = claims(settings)
        assert {m[1] for m in made} == {"bcpm_verified"}
        with session_scope(settings) as db:
            rows = db.scalars(sa.select(models.ApprovalHistory).where(
                models.ApprovalHistory.workflow_stage.in_(("anm_verification", "bcpm_entry")),
                models.ApprovalHistory.claim_id.in_(
                    sa.select(models.Claim.id).where(models.Claim.claim_number.in_([m[0] for m in made]))))).all()
            assert len(rows) == 4 and all("SYNTHETIC" in (r.remarks or "") for r in rows)
            assert {r.approver_role for r in rows} == {"anm", "bcpm"}
            marks = db.scalar(sa.select(sa.func.count()).select_from(models.AuditEvent).where(
                models.AuditEvent.action == "demo.fast_forward"))
            assert marks == 4
        assert main(["demo-fast-forward"]) == 0  # nothing left to move
        assert json.loads(capsys.readouterr().out)["steps"] == []

        # 4. MOIC Portal: look at the photo and the warning, reject one (with a reason), approve the other
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as moic:
            login = await moic.post("/dashboard/login", data={"username": "demo-moic", "password": password})
            assert login.status_code == 303
            dash = await moic.get("/dashboard")
            assert all(number in dash.text for number, *_ in made)
            by_faint = {}
            for number, _, _ in made:
                claim_id = re.search(rf'/dashboard/claims/([0-9a-f-]+)">[^<]*</a>', dash.text.split(number)[1]).group(1)
                page = (await moic.get(f"/dashboard/claims/{claim_id}")).text
                assert (await moic.get(f"/dashboard/claims/{claim_id}/photo")).content == JPEG
                assert "SYNTHETIC / डेमो" in page and "डेमो दर" in page
                by_faint[claim_id] = "&#9888;" in page
            assert sorted(by_faint.values()) == [False, True]  # exactly one claim carries a warning mark
            faint = next(c for c, flagged in by_faint.items() if flagged)
            good = next(c for c, flagged in by_faint.items() if not flagged)

            async def decide(claim_id, decision, reason=""):
                page = (await moic.get(f"/dashboard/claims/{claim_id}")).text
                with session_scope(settings) as db:
                    version = db.get(models.Claim, __import__("uuid").UUID(claim_id)).version
                return await moic.post(f"/dashboard/claims/{claim_id}/decision", data={
                    "decision": decision, "reason": reason, "expected_version": version,
                    "csrf_token": CSRF.search(page).group(1)})

            assert (await decide(faint, "reject")).status_code == 422  # a reason is needed
            assert (await decide(faint, "reject", "A12 की लिखावट साफ़ नहीं, हस्ताक्षर नहीं है")).status_code == 303
            assert (await decide(good, "approve")).status_code == 303

        # 5. the ASHA's chat gets the messages
        notices = (await client.get("/api/notices", headers=headers)).json()["notices"]
        texts = [n["reply"] for n in notices]
        assert any("अस्वीकार" in t for t in texts) and any("मंज़ूर" in t for t in texts)
        assert not any(re.search(r"भुगतान|payment|paid", t, re.IGNORECASE) for t in texts)

        # 6-7. why was it rejected, and the whole timeline
        why = await say("क्यों reject हुआ?")
        assert "हस्ताक्षर नहीं है" in why and "MOIC" in why
        timeline = await say("मेरा दावा कहाँ है?")
        assert "दावा जमा हुआ" in timeline and "ANM ने" in timeline and "BCPM ने" in timeline and "MOIC" in timeline
