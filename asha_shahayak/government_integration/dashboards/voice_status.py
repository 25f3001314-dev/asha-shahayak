"""Hindi answer to "where is my money?", written from ledger events only.

The reply text is assembled from fixed Hindi templates and values read out of the payment
timeline (stage, outcome, source, date, amount). No language model writes or sees any of it,
and no personal field (name, phone, bank) is read. The answer is also described as a FactSet
and checked by `validate_reply`; if the check fails the caller falls back to a safe sentence.

Only a worker the WhatsApp registry has bound to the sender's phone is answered. For anyone
else the reply says the records cannot be shown. It never guesses a worker.
"""

import logging
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...audit import record_audit
from ...config import Settings
from ...db.base import utcnow
from ...db.engine import session_scope
from ...db.models import Claim, PaymentEventDetail, Worker
from ...factset import EvidenceState, Fact, FactSet
from ...validator import safe_fallback, validate_reply
from ..access import StateScope
from ..demo_marker import BADGE_HI, NOTE_HI
from ..tracking import StageState, build_timeline
from .common import current_stage
from .worker_access import worker_for_registered_asha_id
from .worker_view import parse_period, previous_period

logger = logging.getLogger(__name__)

NOT_SHOWN = "आपकी पहचान इस रिकॉर्ड से जुड़ी नहीं है, इसलिए भुगतान का रिकॉर्ड नहीं दिखाया जा सकता। कृपया अपने ब्लॉक से संपर्क करें।"
LOOKUP_FAILED = "अभी रिकॉर्ड देखा नहीं जा सका। कृपया थोड़ी देर बाद फिर कोशिश करें।"

STAGE_HI = {
    1: "गतिविधि दर्ज", 2: "वाउचर जमा", 3: "ANM सत्यापन", 4: "BCPM द्वारा दावा प्रविष्टि",
    5: "MOIC स्वीकृति", 6: "BAM द्वारा वित्तीय प्रक्रिया", 7: "FAMS का निर्णय", 8: "PFMS का निर्णय",
    9: "भुगतान निर्देश की प्रक्रिया", 10: "बैंक का जवाब", 11: "लेन-देन का मिलान",
}
OUTCOME_HI = {"rejected": "अस्वीकृत", "failed": "विफल", "returned": "वापस लौटा", "reversed": "उलट दिया गया"}
MONTH_HI = ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर",
            "नवंबर", "दिसंबर")
SYSTEM_HI = {"up_asha_incentive_app": "ASHA Incentive App", "up_bcpm_mis": "BCPM MIS",
             "up_bank_response": "बैंक का रिस्पॉन्स फ़ाइल"}
_LAST = ("पिछले", "पिछली", "पिछला", "last", "previous", "pichhle", "pichhla")
_THIS = ("इस महीने", "इस माह", "this month", "is mahine")


def _ddmmyyyy(value: datetime) -> str:
    return f"{value.day:02d}-{value.month:02d}-{value.year:04d}"


def period_from_text(text: str, now: datetime) -> tuple[int, int] | None:
    """Previous month for 'पिछले महीने', this month for 'इस महीने', else None (latest claims)."""
    lowered = text.casefold()
    if any(word in lowered for word in _THIS):
        return now.year, now.month
    if any(word in lowered for word in _LAST):
        return previous_period(now)
    return None


def _demo_answer(month: str, timeline, facts: list[Fact]) -> str:
    """A claim whose only evidence is demo data. It is labelled, it names the demo stage as a
    demo stage, and it never says money was paid. The real status stays UNKNOWN."""
    facts.append(Fact("payment_status", None, EvidenceState.UNKNOWN, "synthetic_only"))
    shown = [s for s in timeline.stages if s.state is StageState.SYNTHETIC]
    parts = [f"{BADGE_HI}: {NOTE_HI}।", f"{month} का यह दावा उदाहरण है।"]
    if shown:
        stage = current_stage(shown)
        parts.append(f"डेमो में यह चरण {stage.number} तक दिखाया गया है: {STAGE_HI[stage.number]}।")
    parts.append("यह असली सरकारी रिकॉर्ड नहीं है, इसलिए असली भुगतान की पुष्टि नहीं है और असली चरण UNKNOWN (अज्ञात) है।")
    return " ".join(parts)


def _claim_answer(db: Session, claim: Claim, now: datetime, facts: list[Fact]) -> str:
    month = f"{MONTH_HI[claim.period_month - 1]} {claim.period_year}"
    timeline = build_timeline(db, StateScope.for_state(claim.state_code), claim.id, now=now)
    if timeline.data_origin == "none":
        facts.append(Fact("payment_status", None, EvidenceState.UNKNOWN, "no_ledger_event"))
        return (f"{month} के दावे के लिए सरकारी सिस्टम का कोई रिकॉर्ड उपलब्ध नहीं है, "
                "इसलिए चरण UNKNOWN (अज्ञात) है।")
    known = [s for s in timeline.stages if s.state not in (StageState.UNKNOWN, StageState.SYNTHETIC)]
    if not known:
        if timeline.data_origin == "synthetic":
            return _demo_answer(month, timeline, facts)
        facts.append(Fact("payment_status", None, EvidenceState.UNKNOWN, "no_stage_evidence"))
        return f"{month} के दावे के किसी चरण का प्रमाण उपलब्ध नहीं है, इसलिए चरण UNKNOWN (अज्ञात) है।"
    stage = current_stage(known)
    state = EvidenceState.VERIFIED if stage.authoritative else EvidenceState.REPORTED
    facts.append(Fact("payment_status", stage.code, state, f"ledger:{stage.event_id}"))
    facts.append(Fact("stage_number", stage.number, state, f"ledger:{stage.event_id}"))
    source = SYSTEM_HI.get(stage.source_system or "", "सरकारी स्रोत")
    parts = [f"{month} के दावे का भुगतान चरण {stage.number} पर है: {STAGE_HI[stage.number]}।"]
    if stage.outcome in OUTCOME_HI:
        parts.append(f"इस चरण पर स्रोत ने {OUTCOME_HI[stage.outcome]} बताया है।")
    when = stage.source_timestamp or stage.received_at
    if when is not None:
        facts.append(Fact("date", when.date().isoformat(), state, f"ledger:{stage.event_id}"))
        parts.append(f"स्रोत: {source}, तारीख {_ddmmyyyy(when)}।")
    else:
        parts.append(f"स्रोत: {source}।")
    amount = db.scalar(sa.select(PaymentEventDetail.amount_paise).where(
        PaymentEventDetail.ledger_event_id == stage.event_id))
    if amount is not None and amount % 100 == 0:
        facts.append(Fact("event_amount", amount // 100, state, f"ledger:{stage.event_id}"))
        parts.append(f"इस रिकॉर्ड में राशि ₹{amount // 100} है।")
    if timeline.payment.confirmed:
        parts.append("बैंक के सत्यापित जवाब में भुगतान की पुष्टि दर्ज है।")
    else:
        parts.append("बैंक से भुगतान की पुष्टि अभी दर्ज नहीं है।")
    if state is EvidenceState.REPORTED:
        parts.append("यह जानकारी स्रोत ने बताई है, अलग से सत्यापित नहीं है।")
    if timeline.stale and timeline.as_of:
        facts.append(Fact("date", timeline.as_of.date().isoformat(), state, "ledger_as_of"))
        parts.append(f"यह जानकारी {_ddmmyyyy(timeline.as_of)} तक की है और पुरानी हो सकती है।")
    return " ".join(parts)


def payment_stage_reply(db: Session, worker: Worker, text: str, *, now: datetime | None = None) -> tuple[str, FactSet]:
    now = now or utcnow()
    period = period_from_text(text, now)
    query = sa.select(Claim).where(Claim.worker_id == worker.id)
    if period:
        query = query.where(Claim.period_year == period[0], Claim.period_month == period[1])
    claims = list(db.scalars(query.order_by(Claim.period_year.desc(), Claim.period_month.desc(),
                                            Claim.created_at.desc()).limit(3 if period else 1)))
    if not claims:
        label = f"{MONTH_HI[period[1] - 1]} {period[0]} के लिए" if period else "आपके लिए"
        facts = FactSet((Fact("payment_status", None, EvidenceState.UNKNOWN, "no_claim"),))
        return f"{label} कोई दावा रिकॉर्ड में दर्ज नहीं है, इसलिए चरण UNKNOWN (अज्ञात) है।", facts
    collected: list[Fact] = []
    reply = " ".join(_claim_answer(db, claim, now, collected) for claim in claims)
    return reply, FactSet(tuple(collected))


def whatsapp_payment_stage_reply(
    text: str, settings: Settings, asha_id: str | None, receipt_id: str = "", *, now: datetime | None = None
) -> tuple[str, FactSet]:
    """Entry point for the WhatsApp flow. `asha_id` must come from the registry binding."""
    if not asha_id:
        return NOT_SHOWN, FactSet()
    try:
        with session_scope(settings) as db:
            worker = worker_for_registered_asha_id(db, asha_id)
            if worker is None:
                return NOT_SHOWN, FactSet()
            reply, facts = payment_stage_reply(db, worker, text, now=now)
            record_audit(db, action="whatsapp.payment_stage_query", actor_label="whatsapp-verified-asha",
                         resource_type="worker", resource_id=str(worker.id))
    except Exception as error:
        logger.warning("payment stage lookup failed: %s", type(error).__name__)
        return LOOKUP_FAILED, FactSet()
    ok, reasons = validate_reply(reply, facts)
    if not ok:
        logger.warning("payment stage reply blocked: %s", ",".join(reasons))
        return safe_fallback(receipt_id), FactSet()
    return reply, facts
