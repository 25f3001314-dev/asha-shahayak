"""Fixes from the v1 review of photo claims: yes routing, concurrent confirm, MOIC list query,
fail-closed replies, demo rate supersede, and the demo-mode startup guard."""

import pytest
import sqlalchemy as sa
from pydantic import SecretStr

from asha_shahayak import whatsapp
from asha_shahayak.claims_intake import review
from asha_shahayak.claims_intake.validation import RateCard, RateEntry
from asha_shahayak.claims_intake.service import _ensure_rate_rows, _service_user
from asha_shahayak.complaints import ComplaintStore
from asha_shahayak.config import check_demo_mode_safe
from asha_shahayak.db import models
from asha_shahayak.db.enums import ConfigStatus, PhotoSubmissionStatus
from asha_shahayak.session import sender_hash
from tests.test_claims_intake_pipeline import ASHA, JPEG, NOW
from tests.test_photo_review import make_claim_at_moic
from tests.test_photo_whatsapp import PHONE, count, image, run, text, world  # noqa: F401  (fixture)


def submission(w):
    w["db"].expire_all()
    return w["db"].scalar(sa.select(models.PhotoClaimSubmission))


def test_yes_goes_to_a_pending_complaint_before_a_pending_photo_form(world):
    w = world
    run(w, image())
    ComplaintStore(w["settings"].database_path).create(
        "c-1", "r-1", "draft", sender_hash=sender_hash(PHONE, w["settings"].session_salt))
    run(w, text("हाँ", "wamid.yes"))
    assert count(w, models.Claim) == 0
    assert submission(w).status == PhotoSubmissionStatus.AWAITING_CONFIRMATION.value
    assert "ANM के पास" not in w["sent"][-1][1]  # not the claim-confirmed reply


def test_a_failing_yes_says_nothing_was_recorded_and_does_not_fall_through(world, monkeypatch):
    w = world
    run(w, image())

    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(w["service"], "answer", boom)
    sent = run(w, text("हाँ", "wamid.yes"))
    assert sent[-1] == whatsapp.PHOTO_TRY_AGAIN and count(w, models.Claim) == 0


def test_a_losing_concurrent_yes_cannot_turn_a_confirmed_submission_failed(world):
    w = world
    run(w, image())
    run(w, text("हाँ", "wamid.yes"))
    assert submission(w).status == PhotoSubmissionStatus.CONFIRMED.value
    outcome = w["service"]._fail(w["db"], submission(w).id, "wamid.other", PhotoSubmissionStatus.FAILED, "failed")
    assert outcome.status == "confirmed" and outcome.claim_id is not None
    sub = submission(w)
    assert sub.status == PhotoSubmissionStatus.CONFIRMED.value and sub.confirm_message_id == "wamid.yes"


def test_pending_for_moic_is_scoped_and_capped_in_sql_with_constant_queries(portal_world, monkeypatch):
    w = portal_world
    claim = make_claim_at_moic(w)
    moic, far = w["moic"], w["moic"].__class__(**{**w["moic"].__dict__, "block_code": "B9"})
    statements = []

    def record(conn, cursor, statement, *rest):
        statements.append(statement)

    bind = w["db"].get_bind()
    sa.event.listen(bind, "before_cursor_execute", record)
    try:
        rows = review.pending_for_moic(w["db"], moic)
        assert [r["claim_id"] for r in rows] == [str(claim.id)] and rows[0]["has_photo"]
        assert len(statements) <= 2
        assert review.pending_for_moic(w["db"], far) == []
        monkeypatch.setattr(review, "MAX_LIST", 0)
        assert review.pending_for_moic(w["db"], moic) == []
        assert any("LIMIT" in s.upper() for s in statements)
    finally:
        sa.event.remove(bind, "before_cursor_execute", record)


@pytest.fixture
def portal_world(world):
    return world


def test_a_changed_demo_rate_retires_the_old_demo_row_and_adds_a_version(world):
    w = world
    db = w["db"]
    approver = _service_user(db, "demo-bot")
    card = lambda paise: RateCard({"A5": RateEntry("A5", paise, "demo")})
    first = _ensure_rate_rows(db, card(10000), {"A5"}, approver, NOW)["A5"][1]
    second = _ensure_rate_rows(db, card(12000), {"A5"}, approver, NOW)["A5"][1]
    db.flush()
    assert second.id != first.id and second.version_no == first.version_no + 1
    assert first.status == ConfigStatus.RETIRED.value and second.rate_amount_paise == 12000
    assert _ensure_rate_rows(db, card(12000), {"A5"}, approver, NOW)["A5"][1].id == second.id


def test_demo_mode_with_real_meta_credentials_refuses_to_start(db_settings):
    base = db_settings.model_copy(update=dict(photo_claims_enabled=True, demo_mode=True))
    check_demo_mode_safe(base)  # no credentials: fine
    with pytest.raises(RuntimeError):
        check_demo_mode_safe(base.model_copy(update=dict(meta_access_token="EAAreal")))
    check_demo_mode_safe(base.model_copy(update=dict(demo_mode=False, meta_access_token="EAAreal")))
    check_demo_mode_safe(base.model_copy(update=dict(photo_claims_enabled=False, meta_access_token="EAAreal")))
