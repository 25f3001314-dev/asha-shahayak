"""Ordered, sender-bound notices and status answers for photo claims."""

import logging
import re
from datetime import datetime, timezone

import sqlalchemy as sa

from ..config import Settings
from ..db.engine import session_scope
from ..db.models import ApprovalHistory, Claim, PhotoClaimNotice, PhotoIntake, Worker
from ..factset import EvidenceState, Fact, FactSet
from ..government_integration.dashboards.worker_access import worker_for_registered_asha_id
from ..registry import AshaRegistry
from .store import PhotoIntakeError, PhotoIntakeStore

logger = logging.getLogger(__name__)

_STATUS_HI = {
    "anm_verification_pending": "आपका फॉर्म ANM की जाँच के लिए भेजा गया।",
    "anm_verified": "ANM की जाँच पूरी हुई। फॉर्म अगले अधिकारी को भेजा गया।",
    "bcpm_verified": "BCPM की जाँच पूरी हुई। फॉर्म MOIC समीक्षा के लिए भेजा गया।",
    "moic_approved": "MOIC ने फॉर्म मंज़ूर किया।",
    "rejected": "फॉर्म अस्वीकार किया गया।",
    "returned_for_correction": "फॉर्म सुधार के लिए लौटाया गया।",
}
_MISSING_HI = {
    "asha_id": "ASHA ID",
    "asha_name": "आशा का नाम",
    "period_month": "महीना",
    "period_year": "वर्ष",
    "rows": "गतिविधि की पंक्ति",
    "program": "कार्यक्रम",
    "activity": "गतिविधि",
    "monthly_quantity": "माह में किए काम की संख्या",
    "incentive_per_unit_rupees": "प्रति इकाई दर",
    "asha_total_rupees": "ASHA द्वारा कुल राशि",
    "bcpm_total_rupees": "BCPM द्वारा कुल राशि",
    "verified_rate_or_mapping_unavailable": "सत्यापित दर या स्वीकृत मैपिंग",
    "unit_rate_mismatch": "दर का मिलान",
    "asha_total_mismatch": "ASHA कुल राशि का मिलान",
    "bcpm_total_mismatch": "BCPM कुल राशि का मिलान",
    "claim_already_exists": "इस महीने का दावा पहले से दर्ज है",
    "calculated_amount_exceeds_limit": "कुल राशि की सीमा की जाँच",
}


def _reply_facts(status: str, reason: str | None = None) -> FactSet:
    facts = [
        Fact("payment_status", status, EvidenceState.VERIFIED, "claim_workflow")
    ]
    for amount in re.findall(r"₹\s*([0-9][0-9,]*)", reason or ""):
        facts.append(
            Fact("reported_amount", int(amount.replace(",", "")), EvidenceState.REPORTED, "officer_reason")
        )
    return FactSet(tuple(facts))


def queue_status_notice(db, claim: Claim) -> None:
    intake = db.scalar(sa.select(PhotoIntake).where(PhotoIntake.claim_id == claim.id))
    if intake is None:
        return
    latest = db.scalar(
        sa.select(sa.func.max(PhotoClaimNotice.sequence)).where(
            PhotoClaimNotice.worker_id == intake.worker_id
        )
    ) or 0
    db.add(
        PhotoClaimNotice(
            intake_id=intake.id,
            worker_id=intake.worker_id,
            claim_id=claim.id,
            sequence=latest + 1,
            status=claim.status,
        )
    )
    db.flush()


async def deliver_pending_photo_notices(settings: Settings, sender: str) -> None:
    if not settings.session_salt:
        return
    asha_id = AshaRegistry(settings.database_path, settings.session_salt).resolve_sender(sender)
    if not asha_id:
        return
    from ..whatsapp import send_reply

    while True:
        with session_scope(settings) as db:
            worker = worker_for_registered_asha_id(db, asha_id)
            if worker is None:
                return
            row = db.execute(
                sa.select(PhotoClaimNotice, Claim)
                .join(Claim, Claim.id == PhotoClaimNotice.claim_id)
                .join(Worker, Worker.id == Claim.worker_id)
                .join(PhotoIntake, PhotoIntake.id == PhotoClaimNotice.intake_id)
                .where(
                    PhotoClaimNotice.worker_id == worker.id,
                    PhotoClaimNotice.delivered_at.is_(None),
                )
                .order_by(PhotoClaimNotice.sequence)
                .limit(1)
            ).first()
            if row is None:
                return
            notice, claim = row
            notice_id = notice.id
            status_text = _STATUS_HI.get(notice.status, "आपके फॉर्म की स्थिति अपडेट हुई।")
            history = db.scalar(
                sa.select(ApprovalHistory)
                .where(
                    ApprovalHistory.claim_id == claim.id,
                    ApprovalHistory.new_status == notice.status,
                )
                .order_by(ApprovalHistory.created_at.desc())
                .limit(1)
            )
            reason = history.reason if history else None
            reason = " ".join((reason or "").split())[:255]
            is_negative = notice.status in {"rejected", "returned_for_correction"}
        text = status_text
        if is_negative and reason:
            text += f" कारण: {reason}"
        delivered = await send_reply(
            settings,
            sender,
            text,
            factset=_reply_facts(notice.status, reason),
            receipt_id=claim.claim_number,
        )
        if delivered is not True:
            return
        with session_scope(settings) as db:
            notice = db.get(PhotoClaimNotice, notice_id)
            if notice is not None and notice.delivered_at is None:
                notice.delivered_at = datetime.now(timezone.utc)


def photo_status_answer(
    text: str, sender: str, settings: Settings
) -> tuple[str, FactSet] | None:
    normalized = text.casefold()
    asks_reason = any(term in normalized for term in ("क्यों", "kyun", "kyu", "why", "कारण"))
    asks_missing = any(term in normalized for term in ("क्या छूटा", "क्या कमी", "missing", "छूटा"))
    asks_status = asks_reason or asks_missing or any(
        term in normalized for term in ("कहाँ", "कहां", "status", "स्थिति")
    )
    if not asks_status or not settings.session_salt:
        return None
    asha_id = AshaRegistry(settings.database_path, settings.session_salt).resolve_sender(sender)
    if not asha_id:
        return None
    with session_scope(settings) as db:
        worker = worker_for_registered_asha_id(db, asha_id)
        if worker is None:
            return None
        intake = db.scalar(
            sa.select(PhotoIntake)
            .where(PhotoIntake.worker_id == worker.id)
            .order_by(PhotoIntake.created_at.desc())
            .limit(1)
        )
        if intake is None:
            return None
        if asks_missing:
            try:
                validation = PhotoIntakeStore(settings).decrypt_validation(intake) or {}
            except PhotoIntakeError:
                return "इस फ़ॉर्म की सुरक्षित जाँच उपलब्ध नहीं है। कृपया अपने ANM से संपर्क करें।", FactSet()
            missing = validation.get("missing_fields") or validation.get("flags") or []
            if not missing:
                return "जाँच में कोई छूटी हुई जानकारी दर्ज नहीं है।", FactSet()
            labels = [
                _MISSING_HI.get(
                    str(item).split(".")[-1].split(":")[0],
                    "फ़ॉर्म की जानकारी",
                )
                for item in missing[:5]
            ]
            return "जाँच में यह देखना बाकी है: " + ", ".join(labels) + "।", FactSet()
        claim = db.get(Claim, intake.claim_id) if intake.claim_id else None
        if asks_reason:
            if claim is None:
                return "अभी इस फ़ॉर्म से दावा नहीं बना है।", FactSet()
            history = db.scalar(
                sa.select(ApprovalHistory)
                .where(
                    ApprovalHistory.claim_id == claim.id,
                    ApprovalHistory.decision.in_(("reject", "return_for_correction")),
                )
                .order_by(ApprovalHistory.created_at.desc())
                .limit(1)
            )
            if history and history.reason:
                return (
                    f"दर्ज कारण: {history.reason}",
                    _reply_facts(claim.status, history.reason),
                )
            return "दावे के लिए अस्वीकार का कारण रिकॉर्ड में नहीं है।", _reply_facts(claim.status)
        if claim is None:
            return "अभी इस फ़ॉर्म से दावा नहीं बना है।", FactSet()
        return (
            f"आपके दावे की स्थिति: {_STATUS_HI.get(claim.status, 'फॉर्म की जाँच जारी है')}",
            _reply_facts(claim.status),
        )
