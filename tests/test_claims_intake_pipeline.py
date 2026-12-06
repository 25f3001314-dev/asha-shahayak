"""Photo claims end to end on the real migrated database (SQLite always, PostgreSQL when available).

The reader is the scripted mock, so these run offline. They cover the pipeline: photo, guidance,
the ASHA's yes or no, the claim, and every way it must fail closed."""

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from pydantic import SecretStr

from asha_shahayak import claims_service as cs
from asha_shahayak.audit import record_audit
from asha_shahayak.auth.permissions import Permission
from asha_shahayak.claims_intake import messages
from asha_shahayak.claims_intake.readers import ExtractedForm, FormRow, MockDocumentReader, ReaderError
from asha_shahayak.claims_intake.service import CHANNELS, PhotoClaimService, intake_principal
from asha_shahayak.claims_intake.store import purge_expired, read_photo
from asha_shahayak.config import Settings
from asha_shahayak.db import models
from asha_shahayak.db.enums import Role
from asha_shahayak.government_integration.core.crypto import SecretBox
from asha_shahayak.retention import run_retention
from tests.test_claims_service import principal
from tests.test_database_foundation import add, make_user, make_worker

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
JPEG = b"\xff\xd8\xff\xe0" + b"photo-of-a-form" * 8
ASHA = "ASHA-A"


def row(serial="A5", units=3, amount=30000, confidence=0.95):
    return FormRow(serial, None, units, amount, None, confidence)


def good_form(**kw):
    fields = dict(month=11, year=2026, asha_id=ASHA, total_paise=70000, signature_present=True, reader="mock",
                  rows=[row(), row("A12", 2, 40000)])
    fields.update(kw)
    return ExtractedForm(**fields)


@pytest.fixture
def world(db, db_settings):
    settings = db_settings.model_copy(update=dict(
        photo_claims_enabled=True, demo_mode=True,
        integration_encryption_keys=SecretStr(Fernet.generate_key().decode()),
        integration_hash_key=SecretStr("test-only-hash-key-0123456789abcdef")))
    anm = make_user(db, "anm", state_code="UP")
    bcpm = make_user(db, "bcpm", state_code="UP", block_code="B1")
    moic = make_user(db, "moic", state_code="UP", block_code="B1")
    asha_user = make_user(db, "asha", state_code="UP", asha_id=ASHA)
    worker = make_worker(db, asha_id=ASHA, district_code="D1", block_code="B1",
                         assigned_anm_user_id=anm.id, assigned_bcpm_user_id=bcpm.id)
    other = make_worker(db, asha_id="ASHA-B", district_code="D1", block_code="B1")
    far = make_user(db, "bcpm", state_code="UP", block_code="B9")
    db.commit()
    return dict(
        db=db, settings=settings, worker=worker, other=other,
        anm=principal(anm), bcpm=principal(bcpm, block_code="B1", district_code="D1"),
        moic=principal(moic, block_code="B1", district_code="D1"),
        far_bcpm=principal(far, block_code="B9", district_code="D9"),
        asha=principal(asha_user, asha_id=ASHA, block_code="B1"))


def service(w, *outcomes, **settings_update):
    settings = w["settings"].model_copy(update=settings_update) if settings_update else w["settings"]
    reader = MockDocumentReader(*(outcomes or (good_form(),)))
    return PhotoClaimService(settings, reader, clock=lambda: NOW), reader


def photo(svc, w, message_id="wamid.1", channel="whatsapp", content=JPEG, asha=ASHA):
    return svc.submit_photo(w["db"], channel=channel, message_id=message_id, bound_asha_id=asha, content=content)


def say(svc, w, yes, message_id="wamid.2", channel="whatsapp", asha=ASHA):
    return svc.answer(w["db"], channel=channel, message_id=message_id, bound_asha_id=asha, yes=yes)


def count(w, model):
    return w["db"].scalar(sa.select(sa.func.count()).select_from(model))


def nothing_recorded(w):
    assert count(w, models.Claim) == 0 and count(w, models.ClaimItem) == 0 and count(w, models.Activity) == 0


# --- the happy path ---------------------------------------------------------------------------
def test_photo_guidance_yes_then_a_claim(world):
    w = world
    svc, reader = service(w)
    first = photo(svc, w)
    assert first.status == "awaiting_confirmation" and first.verdict == "ok"  # the demo-rate note is information, not a flag
    assert "हाँ या नहीं" in first.reply and "सात सौ रुपये" in first.reply and "डेमो दर" in first.reply
    nothing_recorded(w)  # nothing is recorded before the yes

    done = say(svc, w, True)
    assert done.status == "confirmed" and done.claim_id and "ANM के पास" in done.reply
    claim = w["db"].get(models.Claim, done.claim_id)
    assert claim.status == "anm_verification_pending" and claim.claim_source == "asha_submitted"
    assert claim.calculated_amount_paise == 70000 and claim.submitted_amount_paise == 70000
    assert claim.paid_amount_paise == 0 and (claim.period_year, claim.period_month) == (2026, 11)
    items = w["db"].scalars(sa.select(models.ClaimItem).order_by(models.ClaimItem.quantity.desc())).all()
    assert [(i.quantity, i.unit_rate_paise, i.calculated_amount_paise) for i in items] == [(3, 10000, 30000), (2, 20000, 40000)]
    assert all(i.is_official_rate is False for i in items)
    assert items[0].calculation_evidence["rate_basis"] == "demo" and items[0].calculation_evidence["form_serial"] == "A5"
    view = cs.claim_view(w["db"], claim)
    assert view["amount_basis"] == "sample_only" and view["payment"]["confirmed"] is False
    assert view["waiting_for_role"] == "anm"
    submission = w["db"].get(models.PhotoClaimSubmission, done.submission_id)
    assert submission.status == "confirmed" and submission.claim_id == claim.id and submission.rate_basis == "demo"
    assert reader.calls == 1


def test_the_photo_and_the_read_result_are_stored_encrypted(world):
    w = world
    svc, _ = service(w)
    outcome = photo(svc, w)
    submission = w["db"].get(models.PhotoClaimSubmission, outcome.submission_id)
    assert submission.encrypted_photo != JPEG and JPEG not in submission.encrypted_photo
    assert SecretBox(w["settings"]).decrypt(submission.encrypted_photo) == JPEG
    assert b"ASHA-A" not in submission.encrypted_result and b"A12" not in submission.encrypted_result
    assert submission.photo_sha256 and submission.media_type == "image/jpeg"


def test_no_means_nothing_is_recorded(world):
    w = world
    svc, _ = service(w)
    photo(svc, w)
    declined = say(svc, w, False)
    assert declined.status == "declined" and declined.reply == messages.DECLINED and declined.recorded_nothing
    nothing_recorded(w)
    assert say(svc, w, True, "wamid.3").status == "nothing_pending"  # a late yes after a no does nothing
    nothing_recorded(w)


def test_an_unclear_answer_asks_again_and_keeps_waiting(world):
    w = world
    svc, _ = service(w)
    photo(svc, w)
    assert say(svc, w, None).status == "ask_again" and say(svc, w, None, "wamid.3").reply == messages.ASK_AGAIN
    nothing_recorded(w)
    assert say(svc, w, True, "wamid.4").status == "confirmed"


# --- idempotency ------------------------------------------------------------------------------
def test_the_same_message_twice_is_one_submission_and_one_read(world):
    w = world
    svc, reader = service(w)
    first = photo(svc, w)
    again = photo(svc, w)
    assert again.duplicate and again.submission_id == first.submission_id and again.reply == first.reply
    assert reader.calls == 1 and count(w, models.PhotoClaimSubmission) == 1


def test_the_same_message_id_on_two_channels_is_two_messages(world):
    w = world
    svc, _ = service(w, good_form())
    photo(svc, w, channel="whatsapp")
    assert not photo(svc, w, channel="demo-bot").duplicate and count(w, models.PhotoClaimSubmission) == 2


def test_the_same_yes_twice_and_a_second_yes_make_one_claim(world):
    w = world
    svc, _ = service(w)
    photo(svc, w)
    first = say(svc, w, True, "wamid.2")
    again = say(svc, w, True, "wamid.2")
    assert again.duplicate and again.claim_id == first.claim_id and again.status == "confirmed"
    assert say(svc, w, True, "wamid.9").status == "nothing_pending"
    assert count(w, models.Claim) == 1 and count(w, models.ClaimItem) == 2 and count(w, models.Activity) == 2


def test_one_claim_per_worker_and_month(world):
    w = world
    svc, _ = service(w)
    photo(svc, w)
    say(svc, w, True)
    again = photo(svc, w, "wamid.5")
    assert again.status == "incomplete" and "इस महीने का दावा पहले ही बन चुका है" in again.reply
    assert say(svc, w, True, "wamid.6").status == "nothing_pending" and count(w, models.Claim) == 1


# --- the flag ---------------------------------------------------------------------------------
def test_with_the_flag_off_nothing_is_stored_and_the_reader_is_not_called(world):
    w = world
    svc, reader = service(w, photo_claims_enabled=False)
    outcome = photo(svc, w)
    assert outcome.status == "disabled" and outcome.reply == messages.DISABLED and outcome.recorded_nothing
    assert say(svc, w, True).status == "disabled"
    assert reader.calls == 0 and count(w, models.PhotoClaimSubmission) == 0
    nothing_recorded(w)


def test_the_flag_defaults_to_off(tmp_path):
    from tests.conftest import make_settings
    s = make_settings(tmp_path)
    assert s.photo_claims_enabled is False and s.demo_mode is False and s.doc_reader == "sarvam"


# --- fail closed ------------------------------------------------------------------------------
@pytest.mark.parametrize("failure", [
    ReaderError("timeout"), ReaderError("empty"), ReaderError("failed"), ReaderError("malformed"),
    RuntimeError("reader bug"),
])
def test_a_reader_that_times_out_or_returns_nothing_makes_no_claim(world, failure):
    w = world
    svc, _ = service(w, failure)
    outcome = photo(svc, w)
    assert outcome.status == "read_failed" and outcome.reply == messages.READ_FAILED
    assert say(svc, w, True, "wamid.2").status == "nothing_pending"
    nothing_recorded(w)
    submission = w["db"].get(models.PhotoClaimSubmission, outcome.submission_id)
    assert submission.status == "read_failed" and submission.claim_id is None


def test_an_incomplete_form_gets_guidance_and_cannot_be_confirmed(world):
    w = world
    svc, _ = service(w, good_form(rows=[row(), row("A12", None, None)]))
    outcome = photo(svc, w)
    assert outcome.status == "incomplete" and outcome.verdict == "incomplete"
    assert "कुछ दर्ज नहीं हुआ" in outcome.reply and "पंक्ति 2" in outcome.reply and "दोबारा फ़ोटो" in outcome.reply
    assert say(svc, w, True).status == "nothing_pending"
    nothing_recorded(w)


def test_low_confidence_needs_the_yes_and_the_flag_travels_with_the_claim(world):
    w = world
    svc, _ = service(w, good_form(rows=[row(confidence=0.5), row("A12", 2, 40000)]))
    outcome = photo(svc, w)
    assert outcome.verdict == "review" and "साफ़ नहीं" in outcome.reply
    nothing_recorded(w)
    say(svc, w, True)
    flagged = w["db"].scalars(sa.select(models.ClaimItem).where(models.ClaimItem.quantity == 3)).one()
    assert flagged.calculation_evidence["flags"] == ["low_confidence"] and flagged.calculation_evidence["confidence"] == 0.5


def test_a_math_mismatch_is_flagged_and_our_amount_becomes_the_claim(world):
    w = world
    svc, _ = service(w, good_form(rows=[row(amount=35000)], total_paise=35000))
    outcome = photo(svc, w)
    assert outcome.verdict == "review" and "गणना की राशि मानी गई है" in outcome.reply
    done = say(svc, w, True)
    claim = w["db"].get(models.Claim, done.claim_id)
    assert claim.calculated_amount_paise == 30000  # 3 x 100 rupees, not the 350 she wrote
    item = w["db"].scalars(sa.select(models.ClaimItem)).one()
    assert item.calculation_evidence["read_amount_paise"] == 35000 and item.calculation_evidence["flags"] == ["amount_mismatch"]


def test_a_duplicate_activity_on_the_form_makes_no_claim(world):
    w = world
    svc, _ = service(w, good_form(rows=[row(), row(units=1, amount=10000)]))
    outcome = photo(svc, w)
    assert outcome.status == "incomplete" and "duplicate_activity" in [i["code"] for i in outcome.issues]
    say(svc, w, True)
    nothing_recorded(w)


def test_without_demo_mode_no_rate_is_verified_so_no_claim_is_made(world):
    w = world
    svc, _ = service(w, demo_mode=False)
    outcome = photo(svc, w)
    assert outcome.status == "incomplete" and "rate_unverified" in [i["code"] for i in outcome.issues]
    say(svc, w, True)
    nothing_recorded(w)


def test_a_form_for_another_ashas_id_makes_no_claim(world):
    w = world
    svc, _ = service(w, good_form(asha_id="ASHA-B"))
    outcome = photo(svc, w)
    assert outcome.status == "incomplete" and "asha_mismatch" in [i["code"] for i in outcome.issues]
    nothing_recorded(w)


def test_bad_files_and_unknown_senders_are_refused_before_anything_is_stored(world):
    w = world
    svc, reader = service(w)
    assert photo(svc, w, "m1", content=b"GIF89a....").status == "unsupported"
    assert photo(svc, w, "m2", content=b"\xff\xd8\xff" + b"x" * (6 * 1024 * 1024)).status == "too_large"
    assert photo(svc, w, "m3", asha="ASHA-NOBODY").status == "unknown_worker"
    assert photo(svc, w, "m4", asha=None).status == "unknown_worker"
    assert reader.calls == 0 and count(w, models.PhotoClaimSubmission) == 0


def test_without_an_encryption_key_nothing_is_stored_and_no_claim_is_made(world):
    w = world
    svc, reader = service(w, integration_encryption_keys=SecretStr(""))
    outcome = photo(svc, w)
    assert outcome.status == "storage_down" and outcome.reply == messages.STORAGE_DOWN
    assert reader.calls == 0 and count(w, models.PhotoClaimSubmission) == 0
    nothing_recorded(w)


def test_a_claim_that_is_refused_midway_leaves_nothing_behind(world, monkeypatch):
    w = world
    svc, _ = service(w)
    photo(svc, w)

    def refuse(*args, **kwargs):
        raise cs.ClaimError("boom", "refused", 422)

    from asha_shahayak.claims_service import service as claims_service
    monkeypatch.setattr(claims_service, "_retotal", refuse)
    outcome = say(svc, w, True)
    assert outcome.status == "failed" and outcome.reply == messages.CLAIM_FAILED
    nothing_recorded(w)
    assert w["db"].get(models.PhotoClaimSubmission, outcome.submission_id).status == "failed"
    assert say(svc, w, True, "wamid.2").duplicate  # the same message does not retry


def test_a_stale_confirmation_window_expires_the_form(world):
    w = world
    svc, _ = service(w)
    photo(svc, w)
    later = PhotoClaimService(w["settings"], MockDocumentReader(good_form()), clock=lambda: NOW + timedelta(hours=25))
    assert later.answer(w["db"], channel="whatsapp", message_id="wamid.8", bound_asha_id=ASHA, yes=True).status == "nothing_pending"
    assert w["db"].scalars(sa.select(models.PhotoClaimSubmission)).one().status == "expired"
    nothing_recorded(w)


def test_rates_withdrawn_after_reading_stop_the_claim_at_the_yes(world):
    w = world
    svc, _ = service(w)
    assert photo(svc, w).status == "awaiting_confirmation"
    no_rates, _ = service(w, demo_mode=False)  # the same form is checked again when she says yes
    outcome = no_rates.answer(w["db"], channel="whatsapp", message_id="wamid.2", bound_asha_id=ASHA, yes=True)
    assert outcome.status == "incomplete" and outcome.recorded_nothing and "कुछ दर्ज नहीं हुआ" in outcome.reply
    nothing_recorded(w)


def test_a_reader_that_breaks_in_an_unexpected_way_is_still_a_clean_failure(world):
    w = world
    svc, _ = service(w, ValueError("boom"))
    assert photo(svc, w).status == "read_failed"
    nothing_recorded(w)


def test_a_newer_photo_replaces_the_one_still_waiting(world):
    w = world
    svc, _ = service(w, good_form(), good_form(rows=[row("A40", 10, 50000)], total_paise=50000))
    old = photo(svc, w, "wamid.1")
    photo(svc, w, "wamid.2")
    assert w["db"].get(models.PhotoClaimSubmission, old.submission_id).status == "superseded"
    done = say(svc, w, True, "wamid.3")
    assert w["db"].get(models.Claim, done.claim_id).calculated_amount_paise == 50000


# --- the limited account ----------------------------------------------------------------------
def test_the_intake_account_holds_one_permission_and_cannot_sign_in(world):
    w = world
    p = intake_principal(w["db"], w["worker"], "whatsapp")
    assert p.permissions == frozenset({Permission.CLAIMS_RECORD}) and p.auth_method == "whatsapp-intake"
    assert p.role is Role.ASHA and p.asha_id == ASHA and p.user_id is not None
    user = w["db"].get(models.User, p.user_id)
    assert user.is_active is False and user.password_hash == "!" and user.username == "whatsapp-intake"
    assert intake_principal(w["db"], w["worker"], "demo-bot").username == "demo-bot"
    assert set(CHANNELS) == {"whatsapp", "demo-bot"}


def test_the_intake_account_cannot_create_another_ashas_claim(world):
    w = world
    p = intake_principal(w["db"], w["worker"], "whatsapp")  # acting for ASHA-A
    for call in (
        lambda: cs.record_activity(w["db"], p, w["other"], activity_type="other_approved", activity_date=date(2026, 11, 3)),
        lambda: cs.build_claim(w["db"], p, w["other"], 2026, 11),
    ):
        with pytest.raises(cs.ClaimError) as raised:
            call()
        assert raised.value.code == "worker_not_found"
    assert count(w, models.Activity) == 0


def test_the_intake_account_can_only_record_and_never_decide(world):
    w = world
    svc, _ = service(w)
    photo(svc, w)
    claim = w["db"].get(models.Claim, say(svc, w, True).claim_id)
    p = intake_principal(w["db"], w["worker"], "whatsapp")
    for stage in ("anm", "bcpm", "moic", "bam"):
        with pytest.raises(cs.ClaimError) as raised:
            cs.transition(w["db"], p, claim, stage, cs.ADVANCE)
        assert raised.value.code == "forbidden"


def test_the_audit_trail_names_the_channel(world):
    w = world
    svc, _ = service(w)
    photo(svc, w, channel="demo-bot")
    say(svc, w, True, channel="demo-bot")
    events = w["db"].scalars(sa.select(models.AuditEvent).where(models.AuditEvent.action.like("claims%"))).all()
    by_action = {e.action: e for e in events}
    assert by_action["claims_intake.claim_confirmed"].detail["channel"] == "demo-bot"
    assert by_action["claims_intake.claim_confirmed"].actor_label == "demo-bot"
    assert by_action["claims.claim_built"].actor_label == "demo-bot" and by_action["claims.activity_recorded"]
    received = w["db"].scalars(sa.select(models.AuditEvent).where(models.AuditEvent.action == "claims_intake.photo_received")).one()
    assert received.detail["channel"] == "demo-bot" and "ASHA" not in str(received.detail)


# --- the officers' chain ----------------------------------------------------------------------
def confirmed_claim(w, svc=None):
    svc = svc or service(w)[0]
    photo(svc, w)
    return w["db"].get(models.Claim, say(svc, w, True).claim_id)


def test_a_bcpm_can_enter_a_claim_the_intake_account_recorded(world):
    w = world
    claim = confirmed_claim(w)
    cs.transition(w["db"], w["anm"], claim, "anm", cs.ADVANCE)
    cs.transition(w["db"], w["bcpm"], claim, "bcpm", cs.ADVANCE)  # not blocked as the maker
    cs.transition(w["db"], w["moic"], claim, "moic", cs.ADVANCE)
    assert claim.status == "moic_approved" and claim.approved_amount_paise == 70000 and claim.paid_amount_paise == 0
    assert w["db"].scalar(sa.select(sa.func.count()).select_from(models.PaymentTransaction)) == 0


def test_moic_reject_needs_a_reason_and_the_asha_is_told_that_reason(world):
    w = world
    claim = confirmed_claim(w)
    cs.transition(w["db"], w["anm"], claim, "anm", cs.ADVANCE)
    cs.transition(w["db"], w["bcpm"], claim, "bcpm", cs.ADVANCE)
    with pytest.raises(cs.ClaimError) as raised:
        cs.transition(w["db"], w["moic"], claim, "moic", cs.REJECT)
    assert raised.value.code == "reason_required"
    cs.transition(w["db"], w["moic"], claim, "moic", cs.REJECT, reason="रजिस्टर में संख्या कम दिखती है")
    text = messages.stage_message(cs.claim_view(w["db"], claim))
    assert "MOIC ने अस्वीकार" in text and "रजिस्टर में संख्या कम दिखती है" in text


def test_moic_can_only_lower_the_amount(world):
    w = world
    claim = confirmed_claim(w)
    cs.transition(w["db"], w["anm"], claim, "anm", cs.ADVANCE)
    cs.transition(w["db"], w["bcpm"], claim, "bcpm", cs.ADVANCE)
    with pytest.raises(cs.ClaimError) as raised:
        cs.transition(w["db"], w["moic"], claim, "moic", cs.ADVANCE, amount_paise=80000)
    assert raised.value.code == "amount_above_previous"
    cs.transition(w["db"], w["moic"], claim, "moic", cs.ADVANCE, amount_paise=60000, reason="एक पंक्ति घटाई")
    assert claim.approved_amount_paise == 60000


def test_a_returned_claim_is_corrected_by_a_new_photo_and_goes_back_to_the_anm(world):
    w = world
    svc, _ = service(w, good_form(), good_form(rows=[row(units=4, amount=40000)], total_paise=40000))
    photo(svc, w)
    claim = w["db"].get(models.Claim, say(svc, w, True).claim_id)
    cs.transition(w["db"], w["anm"], claim, "anm", cs.ADVANCE)
    cs.transition(w["db"], w["bcpm"], claim, "bcpm", cs.ADVANCE)
    cs.transition(w["db"], w["moic"], claim, "moic", cs.RETURN, reason="संख्या दोबारा जाँचें")
    assert "संख्या दोबारा जाँचें" in messages.stage_message(cs.claim_view(w["db"], claim))

    photo(svc, w, "wamid.5")
    done = say(svc, w, True, "wamid.6")
    assert done.claim_id == claim.id and count(w, models.Claim) == 1
    w["db"].refresh(claim)
    assert claim.status == "anm_verification_pending" and claim.calculated_amount_paise == 40000
    active = w["db"].scalars(sa.select(models.ClaimItem).where(models.ClaimItem.status == "active")).all()
    assert [(i.quantity, i.calculated_amount_paise) for i in active] == [(4, 40000)]


# --- the alias table --------------------------------------------------------------------------
def test_only_active_approved_aliases_name_an_unnumbered_line(world):
    w = world
    db = w["db"]
    approver = db.scalars(sa.select(models.User).where(models.User.username.like("u-%"))).first()
    add(db, models.FormActivityAlias, alias="Home Visit", serial="A12", status="draft")
    db.commit()
    unnumbered = FormRow(None, "home  visit", 2, 40000, None, 0.95)
    svc, _ = service(w, good_form(rows=[unnumbered], total_paise=40000))
    assert photo(svc, w, "m1").status == "incomplete"  # a draft alias is ignored
    db.execute(sa.update(models.FormActivityAlias).values(
        status="active", approved_by_user_id=approver.id, approved_at=NOW))
    db.commit()
    assert photo(svc, w, "m2").status == "awaiting_confirmation"


# --- retention and reading the photo back ----------------------------------------------------
def test_a_photo_can_be_read_only_by_someone_who_may_reach_that_worker(world):
    w = world
    svc, _ = service(w)
    outcome = photo(svc, w)
    db, sid = w["db"], outcome.submission_id
    for who in ("bcpm", "anm", "moic", "asha"):
        assert read_photo(w["settings"], db, w[who], sid) == (JPEG, "image/jpeg")
    for denied in (w["far_bcpm"], intake_principal(db, w["worker"], "whatsapp")):
        with pytest.raises(cs.ClaimError) as raised:
            read_photo(w["settings"], db, denied, sid)
        assert raised.value.code == "photo_not_found"
    with pytest.raises(cs.ClaimError):
        read_photo(w["settings"], db, w["bcpm"], "00000000-0000-0000-0000-000000000000")
    reads = db.scalars(sa.select(models.AuditEvent).where(models.AuditEvent.action == "claims_intake.photo_read")).all()
    assert {e.outcome for e in reads} == {"success", "denied"}


def test_photos_are_removed_after_the_retention_period_and_the_row_stays(world):
    w = world
    svc, _ = service(w)
    outcome = photo(svc, w)
    say(svc, w, True)
    db = w["db"]
    assert purge_expired(db, NOW + timedelta(days=89), dry_run=True) == 0
    assert purge_expired(db, NOW + timedelta(days=91), dry_run=True) == 1
    assert purge_expired(db, NOW + timedelta(days=91)) == 1
    db.commit()
    row_ = db.get(models.PhotoClaimSubmission, outcome.submission_id)
    assert row_.encrypted_photo is None and row_.encrypted_result is None and row_.purged_at and row_.claim_id
    with pytest.raises(cs.ClaimError) as raised:
        read_photo(w["settings"], db, w["bcpm"], outcome.submission_id)
    assert raised.value.code == "photo_removed"
    assert purge_expired(db, NOW + timedelta(days=200)) == 0
    assert photo(svc, w).duplicate  # a redelivered message still finds the row, and does not crash


def test_the_retention_job_reports_photo_purges(world):
    w = world
    settings = w["settings"].model_copy(update=dict(auth_secret_key=w["settings"].auth_secret_key))
    svc, _ = service(w)
    photo(svc, w)
    report = run_retention(settings, now=NOW + timedelta(days=100), dry_run=True)
    assert report.photo_claims_purged == 1
    assert run_retention(settings, now=NOW + timedelta(days=100)).photo_claims_purged == 1


# --- no payment writes ------------------------------------------------------------------------
def test_the_new_code_never_writes_a_payment():
    package = Path(__file__).resolve().parent.parent / "asha_shahayak" / "claims_intake"
    for path in package.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "paid_amount_paise" not in source, path.name
        assert not re.search(r"PaymentTransaction|PaymentEventLedger|payment_event_ledger|PaymentBatch", source), path.name
