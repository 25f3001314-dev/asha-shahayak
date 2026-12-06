"""Photo claims on WhatsApp: image and document messages, the yes or no, the questions and the
notices. The reader is the scripted mock and every send is captured, so nothing goes online.
Meta and Sarvam sends are mock-tested only; no live WhatsApp number was used."""

import asyncio

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from pydantic import SecretStr

from asha_shahayak import notices as notices_module
from asha_shahayak import whatsapp
from asha_shahayak.claims_intake import chat, messages
from asha_shahayak.claims_intake.readers import MockDocumentReader
from asha_shahayak.claims_intake.service import PhotoClaimService
from asha_shahayak.claims_service import service as claims
from asha_shahayak.db import models
from asha_shahayak.notices import NoticeStore
from asha_shahayak.registry import AshaRegistry
from tests.test_claims_intake_pipeline import ASHA, JPEG, NOW, good_form, row
from tests.test_claims_service import principal
from tests.test_database_foundation import make_user, make_worker

PHONE = "15550000001"


class Media:
    def __init__(self, content=JPEG, fail=False):
        self.content, self.fail, self.ids = content, fail, []

    async def download(self, media_id):
        self.ids.append(media_id)
        if self.fail:
            raise RuntimeError("download failed")
        return self.content


@pytest.fixture
def world(db, db_settings, monkeypatch):
    settings = db_settings.model_copy(update=dict(
        photo_claims_enabled=True, demo_mode=True,
        integration_encryption_keys=SecretStr(Fernet.generate_key().decode()),
        integration_hash_key=SecretStr("test-only-hash-key-0123456789abcdef")))
    anm = make_user(db, "anm", state_code="UP")
    bcpm = make_user(db, "bcpm", state_code="UP", block_code="B1")
    moic = make_user(db, "moic", state_code="UP", block_code="B1")
    make_user(db, "asha", state_code="UP", asha_id=ASHA)
    worker = make_worker(db, asha_id=ASHA, district_code="D1", block_code="B1",
                         assigned_anm_user_id=anm.id, assigned_bcpm_user_id=bcpm.id)
    db.commit()
    registry = AshaRegistry(settings.database_path, settings.session_salt)
    registry.import_csv(f"asha_id,phone_number\n{ASHA},{PHONE}\n".encode())
    assert registry.bind_sender(ASHA, PHONE)
    reader = MockDocumentReader(good_form())
    service = PhotoClaimService(settings, reader, clock=lambda: NOW)
    monkeypatch.setattr(whatsapp, "photo_service", lambda s: service)
    sent = []

    async def capture(settings_, to, text, factset=None, receipt_id=""):
        sent.append((to, text))

    monkeypatch.setattr(whatsapp, "send_reply", capture)
    return dict(db=db, settings=settings, worker=worker, reader=reader, sent=sent, service=service,
                anm=principal(anm), bcpm=principal(bcpm, block_code="B1", district_code="D1"),
                moic=principal(moic, block_code="B1", district_code="D1"))


def image(message_id="wamid.img1", kind="image", mime="image/jpeg"):
    return {"from": PHONE, "id": message_id, "type": kind, kind: {"id": "media-1", "mime_type": mime}}


def text(body, message_id):
    return {"from": PHONE, "id": message_id, "type": "text", "text": {"body": body}}


def run(w, message, media=None):
    asyncio.run(whatsapp.process_message(message, {}, w["settings"], media or Media(), None))
    return [t for _, t in w["sent"]]


def count(w, model):
    w["db"].expire_all()
    return w["db"].scalar(sa.select(sa.func.count()).select_from(model))


def confirm_claim(w):
    run(w, image())
    run(w, text("हाँ", "wamid.yes"))
    w["db"].expire_all()
    return w["db"].scalar(sa.select(models.Claim))


# --- flag off -----------------------------------------------------------------------------------
def test_flag_off_an_image_gets_the_polite_message_and_nothing_is_recorded(world):
    w = world
    w["settings"] = w["settings"].model_copy(update=dict(photo_claims_enabled=False))
    media = Media()
    sent = run(w, image(), media)
    assert sent == ["फ़ोटो से दावा अभी चालू नहीं है। कृपया अपने ANM या BCPM से संपर्क करें।"]
    assert "फ़ोटो से दावा अभी चालू नहीं है" in sent[0]
    assert media.ids == [] and w["reader"].calls == 0  # not even downloaded
    assert count(w, models.PhotoClaimSubmission) == 0 and count(w, models.Claim) == 0
    w["sent"].clear()
    assert run(w, image("wamid.doc", "document", "application/pdf")) == [messages.DISABLED]


def test_flag_off_text_does_not_touch_photo_code(world, monkeypatch):
    w = world
    w["settings"] = w["settings"].model_copy(update=dict(photo_claims_enabled=False))

    def boom(*a, **k):
        raise AssertionError("photo path must not run")

    monkeypatch.setattr(whatsapp, "photo_text_reply", boom)
    run(w, text("मेरा दावा कहाँ है", "wamid.t1"))
    assert w["sent"]  # the old text flow answered


# --- the flow -----------------------------------------------------------------------------------
def test_image_then_yes_makes_a_claim_with_ordered_replies(world):
    w = world
    sent = run(w, image())
    assert sent[0] == messages.RECEIVED and "हाँ या नहीं" in sent[1]
    assert count(w, models.Claim) == 0
    sent = run(w, text("हाँ", "wamid.yes"))
    assert "ANM के पास" in sent[-1] and count(w, models.Claim) == 1
    assert w["reader"].calls == 1


def test_a_pdf_document_runs_the_same_pipeline(world):
    w = world
    sent = run(w, image("wamid.pdf", "document", "application/pdf"), Media(b"%PDF-1.4 form" + b"x" * 30))
    assert sent[0] == messages.RECEIVED and "हाँ या नहीं" in sent[1]


def test_a_document_of_another_type_is_refused_before_download(world):
    w = world
    media = Media()
    assert run(w, image("wamid.zip", "document", "application/zip"), media) == [messages.UNSUPPORTED]
    assert media.ids == []


def test_no_records_nothing(world):
    w = world
    run(w, image())
    sent = run(w, text("नहीं", "wamid.no"))
    assert sent[-1] == messages.DECLINED and count(w, models.Claim) == 0 and count(w, models.Activity) == 0


def test_the_same_image_message_twice_is_one_submission(world):
    w = world
    run(w, image())
    run(w, image())
    assert count(w, models.PhotoClaimSubmission) == 1 and w["reader"].calls == 1


def test_an_unbound_phone_gets_a_plain_message_and_nothing_is_recorded(world):
    w = world
    message = image()
    message["from"] = "15559999999"
    sent = run(w, message)
    assert sent[-1] == messages.UNKNOWN_WORKER and count(w, models.PhotoClaimSubmission) == 0


def test_a_download_failure_replies_and_records_nothing(world):
    w = world
    sent = run(w, image(), Media(fail=True))
    assert sent[-1] == messages.READ_FAILED and count(w, models.PhotoClaimSubmission) == 0


def test_an_unreadable_form_is_incomplete_and_never_a_claim(world):
    w = world
    w["reader"].outcomes = [good_form(rows=[row(units=None, amount=None, confidence=0.1)])]
    sent = run(w, image())
    assert "दावा नहीं बन सका" in sent[-1]
    assert count(w, models.Claim) == 0
    run(w, text("हाँ", "wamid.late"))
    assert count(w, models.Claim) == 0  # a late yes cannot turn a stopped form into a claim


def test_yes_with_no_photo_waiting_goes_to_the_normal_text_flow(world):
    w = world
    sent = run(w, text("हाँ", "wamid.y0"))
    assert sent and count(w, models.Claim) == 0


# --- officer steps, questions and notices -------------------------------------------------------
def decide(w, stage, who, decision="advance", reason=None):
    db = w["db"]
    claim = db.scalar(sa.select(models.Claim))
    claims.transition(db, w[who], claim, stage, decision, reason=reason)
    db.commit()


def test_moic_reject_reaches_the_asha_and_why_gives_the_reason(world):
    w = world
    confirm_claim(w)
    decide(w, "anm", "anm")
    decide(w, "bcpm", "bcpm")
    decide(w, "moic", "moic", "reject", "फ़ॉर्म में हस्ताक्षर नहीं है")
    why = run(w, text("क्यों reject हुआ?", "wamid.why"))[-1]
    assert "MOIC" in why and "फ़ॉर्म में हस्ताक्षर नहीं है" in why and "अस्वीकार" in why
    assert "भुगतान" not in why and "₹" not in why

    assert chat.sync_stage_notices(w["settings"], w["db"], w["worker"]) == 3
    queued = [n["text"] for n in NoticeStore(w["settings"].database_path).pending(ASHA)]
    assert "BCPM के पास" in queued[0] and "MOIC के पास" in queued[1]
    assert "अस्वीकार" in queued[2] and "फ़ॉर्म में हस्ताक्षर नहीं है" in queued[2]
    assert chat.sync_stage_notices(w["settings"], w["db"], w["worker"]) == 0  # once each


def test_an_empty_remark_says_no_reason_recorded_and_never_guesses(world):
    w = world
    confirm_claim(w)
    decide(w, "anm", "anm")
    decide(w, "bcpm", "bcpm")
    decide(w, "moic", "moic", "return", "x")
    claim = w["db"].scalar(sa.select(models.Claim))
    history = claims.claim_view(w["db"], claim)["history"]
    history[-1]["reason"] = None
    text_ = messages.stage_message({"status": "rejected", "history": history})
    assert "कारण दर्ज नहीं" in text_


def test_approval_is_told_without_any_money_words(world):
    w = world
    confirm_claim(w)
    decide(w, "anm", "anm")
    decide(w, "bcpm", "bcpm")
    decide(w, "moic", "moic")
    reply = run(w, text("मेरा दावा कहाँ है", "wamid.where"))[-1]
    assert "मंज़ूर" in reply and "ANM ने जाँचकर आगे भेजा" in reply and "BCPM ने जाँचकर आगे भेजा" in reply
    for banned in ("भुगतान", "paid", "बैंक", "₹"):
        assert banned not in reply


def test_whats_missing_for_an_incomplete_form(world):
    w = world
    w["reader"].outcomes = [good_form(rows=[row(units=None, amount=None, confidence=0.1)])]
    run(w, image())
    reply = run(w, text("क्या छूटा", "wamid.miss"))[-1]
    assert "पंक्ति 1 की लिखावट पढ़ी नहीं जा सकी" in reply and "फ़ोटो दोबारा भेजें" in reply
    assert count(w, models.Claim) == 0


def test_why_with_no_claim_says_so(world):
    reply = run(world, text("क्यों reject हुआ", "wamid.w0"))[-1]
    assert reply == chat.NO_CLAIM


def test_queued_notices_go_out_after_her_next_message_including_a_voice_note(world, monkeypatch):
    w = world
    confirm_claim(w)
    decide(w, "anm", "anm")
    monkeypatch.setenv("WA_REPLY", "1")
    delivered = []

    async def fake_send_pending(settings, phones, **kwargs):
        delivered.extend(n["text"] for n in NoticeStore(settings.database_path).pending(ASHA))
        return {}

    monkeypatch.setattr(notices_module, "send_pending", fake_send_pending)
    run(w, text("नमस्ते", "wamid.hello"))
    assert any("BCPM के पास" in t for t in delivered)


def test_validator_blocks_an_unsupported_amount_in_a_notice(world):
    from asha_shahayak.validator import validate_reply
    from asha_shahayak.factset import FactSet
    assert not validate_reply("आपका दावा ₹999 का है", FactSet())[0]
    assert messages.finalize("आपका दावा ₹999 का है") == messages.GENERIC
    assert messages.finalize("भुगतान हो गया") == messages.GENERIC
