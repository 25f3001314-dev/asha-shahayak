"""Hindi answer to "where is my money?", written from ledger events only.

The reply text is assembled from fixed Hindi templates and values read out of the payment
timeline (stage, outcome, source, date, amount). No language model writes or sees any of it,
and no personal field (name, phone, bank) is read. The answer is also described as a FactSet
and checked by `validate_reply`; if the check fails the caller falls back to a safe sentence.

Only a worker the WhatsApp registry has bound to the sender's phone is answered. For anyone
else the reply says the records cannot be shown. It never guesses a worker.
"""

import logging
import re
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...audit import record_audit
from ...config import Settings
from ...db.base import utcnow
from ...db.engine import session_scope
from ...db.models import Claim, PaymentEventDetail, Worker
from ...factset import EvidenceState, Fact, FactSet
from ...status import STAGE_LABELS, StatusStore, row_is_flagged, stage_words, v2_note_line, voucher_claim_line
from ...validator import safe_fallback, validate_reply
from ..access import StateScope
from ..demo_marker import BADGE_HI, NOTE_HI, demo_claim_ids
from ..tracking import StageState, build_timeline
from .common import current_stage
from .stuck_payments import _BY_STATUS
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
#: The month names a block CSV uses (status.py accepts these), in calendar order.
MONTH_KEYS = ("january", "february", "march", "april", "may", "june", "july", "august", "september",
              "october", "november", "december")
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


# --- multi-month statement -------------------------------------------------------------------
# One line per month, same stage names (STAGE_HI), same evidence states and same validator as the
# single-claim answer above. Each line is validated against its own facts (FactSet.lines).
STATEMENT_DEFAULT_MONTHS = 3
STATEMENT_MAX_MONTHS = 6
STATEMENT_NEXT_STEP = "और जानकारी के लिए 'मेरा हिसाब' लिखें या बोलें, या अपने ब्लॉक से संपर्क करें।"
#: What the claim is waiting for, by who it waits on (names as in STAGE_HI; no status wording).
WAITING_HI = {
    "asha": "आपकी तरफ़ से दावा जमा या सुधार बाकी है",
    "anm": f"{STAGE_HI[3]} का इंतज़ार है",
    "bcpm": f"{STAGE_HI[4]} का इंतज़ार है",
    "moic": f"{STAGE_HI[5]} का इंतज़ार है",
    "bam": f"{STAGE_HI[6]} का इंतज़ार है",
    "fams": f"{STAGE_HI[7]} का इंतज़ार है",
    "pfms": f"{STAGE_HI[8]} का इंतज़ार है",
    "bank": f"{STAGE_HI[10]} का इंतज़ार है",
    "reconciliation": f"{STAGE_HI[11]} का इंतज़ार है",
}
_NUMBER_WORDS = {"दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5, "छह": 6, "two": 2, "three": 3,
                 "four": 4, "five": 5, "six": 6}
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def months_from_text(text: str) -> int:
    """How many months the ASHA asked for ('पिछले 3 महीने'); 3 by default, at most 6."""
    lowered = text.casefold().translate(_DIGITS)
    found = re.search(r"\b(\d{1,2})\b", lowered)
    if found:
        count = int(found.group(1))
    else:
        # whole words only: "दोबारा" (again) must not read as "दो" (two)
        words = re.findall(r"[\w\u0900-\u097F]+", lowered)
        count = next((_NUMBER_WORDS[w] for w in words if w in _NUMBER_WORDS), STATEMENT_DEFAULT_MONTHS)
    return min(max(count, 1), STATEMENT_MAX_MONTHS)


def _statement_line(db: Session, claim: Claim, now: datetime) -> tuple[str, FactSet]:
    """One short line for one month: the same evidence rules as `_claim_answer`, without dates or amounts."""
    month = f"{MONTH_HI[claim.period_month - 1]} {claim.period_year}"
    timeline = build_timeline(db, StateScope.for_state(claim.state_code), claim.id, now=now)
    known = [s for s in timeline.stages if s.state not in (StageState.UNKNOWN, StageState.SYNTHETIC)]
    if known:
        stage = current_stage(known)
        state = EvidenceState.VERIFIED if stage.authoritative else EvidenceState.REPORTED
        facts = [Fact("payment_status", stage.code, state, f"ledger:{stage.event_id}"),
                 Fact("stage_number", stage.number, state, f"ledger:{stage.event_id}")]
        text = f"{month}: चरण {stage.number}, {STAGE_HI[stage.number]}।"
        if stage.outcome in OUTCOME_HI:
            text += f" स्रोत ने {OUTCOME_HI[stage.outcome]} बताया है।"
        text += (" बैंक के सत्यापित जवाब में भुगतान की पुष्टि दर्ज है।" if timeline.payment.confirmed
                 else " बैंक से भुगतान की पुष्टि अभी दर्ज नहीं है।")
        if state is EvidenceState.REPORTED:
            text += " यह स्रोत ने बताया है, अलग से सत्यापित नहीं।"
        return text, FactSet(tuple(facts))
    if timeline.data_origin == "synthetic":
        shown = [s for s in timeline.stages if s.state is StageState.SYNTHETIC]
        upto = f" डेमो में चरण {current_stage(shown).number} तक दिखाया गया है।" if shown else ""
        facts = FactSet((Fact("payment_status", None, EvidenceState.UNKNOWN, "synthetic_only"),))
        return f"{month}: {BADGE_HI}।{upto} असली भुगतान की पुष्टि नहीं है, असली चरण UNKNOWN (अज्ञात) है।", facts
    waiting = _BY_STATUS.get(claim.status)
    if waiting in WAITING_HI:
        facts = FactSet((Fact("payment_status", f"claim:{claim.status}", EvidenceState.VERIFIED,
                              f"claim_status:{claim.id}"),))
        return f"{month}: ब्लॉक के रिकॉर्ड के अनुसार {WAITING_HI[waiting]}।", facts
    if claim.status == "rejected":
        facts = FactSet((Fact("payment_status", "rejected", EvidenceState.VERIFIED, f"claim_status:{claim.id}"),))
        return f"{month}: यह दावा अस्वीकृत दर्ज है। कारण के लिए अपने ब्लॉक से पूछें।", facts
    facts = FactSet((Fact("payment_status", None, EvidenceState.UNKNOWN, "no_stage_evidence"),))
    return f"{month}: इस दावे का चरण UNKNOWN (अज्ञात) है, कोई प्रमाण उपलब्ध नहीं।", facts


def officer_status_lines(rows: list[dict], limit: int = STATEMENT_MAX_MONTHS) -> list[tuple[str, FactSet]]:
    """Lines from the block's own status CSV (StatusStore rows of ONE ASHA), same wording as build_reply."""
    month_names = dict(zip(MONTH_KEYS, MONTH_HI))
    out: list[tuple[str, FactSet]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:  # newest first
        key = (row["month"], row["head"])
        if key in seen or row["stage"] not in STAGE_LABELS and row["stage"] != "paid":
            continue
        seen.add(key)
        label = f"{row['head']} ({month_names.get(row['month'], row['month'])})"
        facts = [Fact("payment_status", row["stage"], EvidenceState.VERIFIED, "block_csv"),
                 Fact("block_stage", row["stage"], EvidenceState.VERIFIED, "block_csv"),
                 Fact("block_head", row["head"], EvidenceState.VERIFIED, "block_csv")]
        if row["stage"] == "paid" and not row_is_flagged(row):
            facts.append(Fact("approved_amount", row["approved_amount"], EvidenceState.VERIFIED, "block_csv"))
            line = f"{label}: ब्लॉक रिकॉर्ड में भुगतान हो चुका है: ₹{row['approved_amount']}।"
        else:
            line = f"{label}: ब्लॉक रिकॉर्ड में स्थिति: {stage_words(row)}।"
            claim = voucher_claim_line(row)
            if claim:
                facts.append(Fact("claimed_amount", row["claimed_amount"], EvidenceState.VERIFIED, "block_csv"))
                line = f"{line} {claim}"
            note = v2_note_line(row)
            if note:
                line = f"{line} {note}"
        out.append((line, FactSet(tuple(facts))))
        if len(out) >= limit:
            break
    return out


DROPPED_NOTE = "कुछ महीनों की जानकारी अभी नहीं दिखा पा रहे हैं, उसके लिए अपने ब्लॉक से पूछें।"


def statement_reply(db: Session, worker: Worker, text: str, *, now: datetime | None = None,
                    extra: list[tuple[str, FactSet]] | None = None,
                    receipt_id: str = "") -> tuple[str, FactSet]:
    """The last N months, one Hindi line per month, for one registry-bound worker.

    Each line is checked against its own facts. A line that fails is dropped and the reply says
    that some months are not shown; only when every line fails does the generic fallback go out."""
    now = now or utcnow()
    count = months_from_text(text)
    claims = list(db.scalars(sa.select(Claim).where(Claim.worker_id == worker.id)
                             .order_by(Claim.period_year.desc(), Claim.period_month.desc(),
                                       Claim.created_at.desc()).limit(count * 2)))
    seen: set[tuple[int, int]] = set()
    chosen: list[Claim] = []
    for claim in claims:  # newest claim of each month only
        if (claim.period_year, claim.period_month) not in seen and len(chosen) < count:
            seen.add((claim.period_year, claim.period_month))
            chosen.append(claim)
    if not chosen and extra:
        out = ["आपके हिसाब की ब्लॉक रिकॉर्ड वाली जानकारी:", *[line for line, _ in extra], STATEMENT_NEXT_STEP]
        return "\n".join(out), FactSet(lines=tuple(extra))
    if not chosen:
        line = "आपके लिए कोई दावा रिकॉर्ड में दर्ज नहीं है, इसलिए चरण UNKNOWN (अज्ञात) है।"
        facts = FactSet((Fact("payment_status", None, EvidenceState.UNKNOWN, "no_claim"),))
        return "\n".join((line, STATEMENT_NEXT_STEP)), FactSet(lines=((line, facts),))
    demo = demo_claim_ids(db, [c.id for c in chosen])
    pairs = [_statement_line(db, claim, now) for claim in chosen]
    pairs = pairs + list(extra or [])
    good = [(line, facts) for line, facts in pairs if validate_reply(line, facts)[0]]
    if not good:
        logger.warning("payment statement: every line failed validation")
        return safe_fallback(receipt_id), FactSet()
    if len(good) < len(pairs):
        logger.warning("payment statement: %d line(s) dropped by validator", len(pairs) - len(good))
        good.append((DROPPED_NOTE, FactSet()))
    pairs = good
    lines = [text_line for text_line, _ in pairs]
    header = f"आपके पिछले {len(chosen)} महीनों का हिसाब:"
    out = [header]
    if demo:
        out.append(f"{BADGE_HI}: {NOTE_HI}।")
    out.extend(lines)
    out.append(STATEMENT_NEXT_STEP)
    return "\n".join(out), FactSet(lines=tuple(pairs))


def whatsapp_statement_reply(
    text: str, settings: Settings, asha_id: str | None, receipt_id: str = "", *, now: datetime | None = None
) -> tuple[str, FactSet]:
    """WhatsApp entry for the multi-month statement. `asha_id` must come from the registry binding."""
    if not asha_id:
        return NOT_SHOWN, FactSet()
    try:
        with session_scope(settings) as db:
            worker = worker_for_registered_asha_id(db, asha_id)
            if worker is None:
                return NOT_SHOWN, FactSet()
            extra = officer_status_lines(StatusStore(settings.database_path).for_asha(asha_id))
            reply, facts = statement_reply(db, worker, text, now=now, extra=extra, receipt_id=receipt_id)
            record_audit(db, action="whatsapp.payment_statement_query", actor_label="whatsapp-verified-asha",
                         resource_type="worker", resource_id=str(worker.id))
    except Exception as error:
        logger.warning("payment statement lookup failed: %s", type(error).__name__)
        return LOOKUP_FAILED, FactSet()
    ok, reasons = validate_reply(reply, facts)
    if not ok:
        logger.warning("payment statement blocked: %s", ",".join(reasons))
        return safe_fallback(receipt_id), FactSet()
    return reply, facts
