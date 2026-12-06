"""What an ASHA is told after her claim exists: answers to her questions and stage notices.

Everything here is a fixed Hindi template (no model writes it) built from stored records
(`claim_view`, `ApprovalHistory`, the stored read result) and run through `messages.finalize`.
It never writes a claim, an amount or a payment.

Notices and the WhatsApp 24-hour window (decision, see design.md): a notice is queued in the
notice outbox and goes out right after the ASHA's next message to the bot, because only then is the
window known to be open and her number known (the registry keeps a hash only). Storing her number
encrypted with her consent, to send a Meta-approved template when the window is closed, is a P1
option and is NOT built. In the browser demo the window is always open: the page asks for queued
notices and shows them in the chat directly.
"""

import logging
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..claims_service.service import claim_view
from ..config import Settings
from ..db.enums import PhotoSubmissionStatus
from ..db.models import ApprovalHistory, Claim, PhotoClaimSubmission, Worker
from ..factset import FactSet
from ..notices import Notice, NoticeStore
from ..validator import validate_reply
from . import messages
from .store import load_result
from .validation import Verdict

logger = logging.getLogger(__name__)

KIND_CLAIM_STAGE = "claim_stage"
NO_CLAIM = "अभी आपका फ़ोटो वाला कोई दावा नहीं मिला। फ़ॉर्म की फ़ोटो भेजें।"
NO_GAP = "आपकी पिछली फ़ोटो में कोई कमी दर्ज नहीं है।"

_STEP_BY_STATUS = {
    "anm_verified": "ANM ने जाँचकर आगे भेजा",
    "bcpm_verified": "BCPM ने जाँचकर आगे भेजा",
    "moic_approved": "MOIC ने मंज़ूर किया",
    "anm_verification_pending": "सुधार के बाद दोबारा जमा हुआ",
}
_ROLE_HI = {"anm": "ANM", "bcpm": "BCPM", "moic": "MOIC"}


def _latest_submission(db: Session, worker: Worker) -> PhotoClaimSubmission | None:
    return db.scalar(sa.select(PhotoClaimSubmission).where(PhotoClaimSubmission.worker_id == worker.id)
                     .order_by(PhotoClaimSubmission.created_at.desc()).limit(1))


def _photo_claim(db: Session, worker: Worker) -> Claim | None:
    """The newest claim of this worker that came from a photo."""
    return db.scalar(sa.select(Claim).join(PhotoClaimSubmission, PhotoClaimSubmission.claim_id == Claim.id).where(
        Claim.worker_id == worker.id).order_by(Claim.status_changed_at.desc(), Claim.created_at.desc()).limit(1))


def _spoken_date(value) -> str:
    if value is None:
        return ""
    return f", {messages.hindi_number(value.day)} {messages.MONTHS_HI[value.month - 1]}"


def timeline_message(db: Session, claim: Claim) -> str:
    """Every step of the claim in order, from ApprovalHistory, then where it stands now."""
    view = claim_view(db, claim)
    lines = [f"आपका दावा ({messages.month_in_words(claim.period_year, claim.period_month)}):"]
    lines.append(f"दावा जमा हुआ{_spoken_date(claim.submitted_at)}।")
    rows = list(db.scalars(sa.select(ApprovalHistory).where(ApprovalHistory.claim_id == claim.id)
                           .order_by(ApprovalHistory.created_at, ApprovalHistory.id)))
    for row in rows:
        who = _ROLE_HI.get(row.approver_role or "", "अधिकारी")
        if row.new_status == "returned_for_correction":
            step = f"{who} ने सुधार के लिए लौटाया"
        elif row.new_status == "rejected":
            step = f"{who} ने अस्वीकार किया"
        else:
            step = _STEP_BY_STATUS.get(row.new_status)
        if step:
            lines.append(f"{step}{_spoken_date(row.created_at)}।")
    lines.append(messages.stage_message(view))
    return messages.finalize("\n".join(lines))


def _where_reply(db: Session, worker: Worker) -> str:
    claim = _photo_claim(db, worker)
    if claim is None:
        latest = _latest_submission(db, worker)
        if latest is not None and latest.status == PhotoSubmissionStatus.AWAITING_CONFIRMATION.value:
            return messages.finalize("आपका फ़ॉर्म पढ़ा जा चुका है और आपकी हाँ या नहीं का इंतज़ार है।")
        return NO_CLAIM
    return timeline_message(db, claim)


def _why_reply(db: Session, worker: Worker) -> str:
    # With several claims, "why" is about the newest one that was rejected or returned.
    claim = db.scalar(sa.select(Claim).join(PhotoClaimSubmission, PhotoClaimSubmission.claim_id == Claim.id).where(
        Claim.worker_id == worker.id, Claim.status.in_(("rejected", "returned_for_correction")))
        .order_by(Claim.status_changed_at.desc(), Claim.created_at.desc()).limit(1)) or _photo_claim(db, worker)
    if claim is None:
        return NO_CLAIM
    if claim.status in ("rejected", "returned_for_correction"):
        return messages.stage_message(claim_view(db, claim))
    return messages.finalize("आपका दावा अभी अस्वीकार या लौटाया नहीं गया है। " + messages.stage_message(claim_view(db, claim)))


def _missing_reply(settings: Settings, db: Session, worker: Worker) -> str:
    latest = _latest_submission(db, worker)
    claim = _photo_claim(db, worker)
    newest_is_claim = claim is not None and latest is not None and latest.claim_id == claim.id
    if latest is not None and not newest_is_claim:
        stored = load_result(settings, latest)
        if stored is not None and stored.validation is not None:
            if stored.validation.verdict is Verdict.INCOMPLETE:
                return messages.incomplete_message(stored.validation)
            if latest.status == PhotoSubmissionStatus.AWAITING_CONFIRMATION.value:
                return messages.read_summary(stored.validation)
        if latest.status == PhotoSubmissionStatus.READ_FAILED.value:
            return messages.READ_FAILED
    if claim is not None and claim.status in ("rejected", "returned_for_correction"):
        return messages.stage_message(claim_view(db, claim))
    return NO_GAP


def claim_question_reply(settings: Settings, db: Session, worker: Worker, intent: str) -> str:
    if intent == "claim_why":
        return _why_reply(db, worker)
    if intent == "claim_missing":
        return _missing_reply(settings, db, worker)
    return _where_reply(db, worker)


# --- notices on each stage change ------------------------------------------------------------
def sync_stage_notices(settings: Settings, db: Session, worker: Worker, store: NoticeStore | None = None) -> int:
    """Queue one notice for each officer step of this worker's photo claims. The dedupe key holds
    the history row id, so a step is queued once, even after it was sent. Returns newly queued."""
    store = store or NoticeStore(settings.database_path)
    queued = 0
    claims = list(db.scalars(sa.select(Claim).join(PhotoClaimSubmission, PhotoClaimSubmission.claim_id == Claim.id)
                             .where(Claim.worker_id == worker.id).distinct()))
    for claim in claims:
        rows = list(db.scalars(sa.select(ApprovalHistory).where(ApprovalHistory.claim_id == claim.id)
                               .order_by(ApprovalHistory.created_at, ApprovalHistory.id)))
        history = claim_view(db, claim)["history"]
        for index, row in enumerate(rows):
            text = messages.stage_message({"status": row.new_status, "history": history[:index + 1]})
            ok, reasons = validate_reply(text, FactSet())
            if not ok:
                logger.warning("stage notice blocked by validator: %s", ",".join(reasons))
                continue
            notice = Notice(worker.asha_id, KIND_CLAIM_STAGE, f"claimstage:{claim.id}:{row.id}", text)
            if store.queue(notice, now=datetime.now(timezone.utc)):
                queued += 1
    return queued


def take_stage_notices(settings: Settings, db: Session, worker: Worker) -> list[str]:
    """For the browser demo: queue any new steps, hand back the claim notices still waiting and mark
    them sent. (WhatsApp sends through `notices.send_pending` instead.)"""
    store = NoticeStore(settings.database_path)
    sync_stage_notices(settings, db, worker, store)
    texts = []
    for row in store.pending(worker.asha_id):
        if row["kind"] == KIND_CLAIM_STAGE:
            texts.append(row["text"])
            store.mark_sent(row["id"])
    return texts
