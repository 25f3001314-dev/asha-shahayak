"""The ASHA's own payment dashboard, built only from her claims and the payment ledger.

Everything shown is read from rows. A stage with no evidence says UNKNOWN, a synthetic record
says SYNTHETIC, and payment is "confirmed" only where the timeline says so. Nothing here asks
a model, estimates, or fills a gap from a neighbouring stage.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.base import utcnow
from ...db.enums import ClaimStatus
from ...db.models import (
    Activity, Claim, ClaimItem, ConnectorSyncRun, Grievance, IncentiveHead, PaymentEventDetail,
    PaymentEventLedger, PaymentReconciliationRecord, Worker,
)
from ..access import StateScope
from ..demo_marker import badge, is_demo_asha_id
from ..tracking import StageState, Timeline, build_timeline
from ..tracking.stages import NEGATIVE
from .common import current_stage, iso, rupees

DELAY_AFTER = timedelta(days=15)
MAX_CLAIMS = 24

STAGE_ROLE = {1: "asha", 2: "asha", 3: "anm", 4: "bcpm", 5: "moic", 6: "bam", 7: "bam", 8: "bam",
              9: "bam", 10: "bank", 11: "bam"}
STAGE_ACTION = {
    1: "record the activity", 2: "submit the voucher", 3: "verify the voucher", 4: "enter the claim",
    5: "approve or reject the claim", 6: "process the financial record",
    7: "submit to FAMS and receive its decision", 8: "receive the PFMS decision",
    9: "process the payment instruction", 10: "receive the bank or payment response",
    11: "reconcile the transaction",
}
_TERMINAL = {ClaimStatus.RECONCILED.value, ClaimStatus.CLOSED.value, ClaimStatus.REJECTED.value}


def parse_period(text: str | None) -> tuple[int, int] | None:
    """'2026-03' -> (2026, 3). Anything else is None (the caller answers 422, not a guess)."""
    if not text:
        return None
    try:
        year, month = text.split("-")
        year, month = int(year), int(month)
    except ValueError:
        return None
    return (year, month) if 2000 <= year <= 2100 and 1 <= month <= 12 else None


def previous_period(now: datetime) -> tuple[int, int]:
    return (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)


def _next_action(timeline: Timeline) -> tuple[int | None, str | None]:
    known = [s for s in timeline.stages if s.state is not StageState.UNKNOWN
             and s.state is not StageState.SYNTHETIC]
    if not known:
        return None, None
    last = current_stage(known)
    if last.outcome in NEGATIVE:
        return last.number, (f"{STAGE_ROLE[last.number]} to review the {last.outcome} result. "
                             "Raise a grievance if you think it is wrong.")
    if last.number >= 11:
        return None, None
    following = last.number + 1
    return following, f"{STAGE_ROLE[following]} to {STAGE_ACTION[following]}"


def stage_rows(db: Session, timeline: Timeline) -> list[dict[str, Any]]:
    events = {e.id: e for e in timeline.events}
    run_ids = {e.sync_run_id for e in events.values() if e.sync_run_id}
    runs = {r.id: r.finished_at for r in db.scalars(
        sa.select(ConnectorSyncRun).where(ConnectorSyncRun.id.in_(run_ids)))} if run_ids else {}
    action_stage, action = _next_action(timeline)
    rows = []
    for view in timeline.stages:
        event = events.get(view.event_id) if view.event_id else None
        negative = view.state is StageState.NEGATIVE
        rows.append({
            "number": view.number, "code": view.code, "label": view.label,
            "status_name": view.state.value if not negative else f"{view.state.value}:{view.outcome}",
            "state": view.state.value, "outcome": view.outcome, "verification": view.verification,
            "source_system": view.source_system, "source_mode": view.source_mode,
            "is_synthetic": view.is_synthetic or view.state is StageState.SYNTHETIC,
            "is_demo": view.is_synthetic or view.state is StageState.SYNTHETIC,
            "source_timestamp": iso(view.source_timestamp), "received_at": iso(view.received_at),
            "last_sync_at": iso(runs.get(event.sync_run_id)) if event and event.sync_run_id else None,
            "ledger_event_id": str(view.event_id) if view.event_id else None,
            "evidence_reference": (f"{event.external_reference or 'no source reference'} "
                                   f"(ledger event {event.id})") if event else None,
            "responsible_role": STAGE_ROLE[view.number],
            "next_action": action if action_stage == view.number else None,
            # The ledger keeps what the source said, not why. Say so rather than invent a reason.
            "error_reason": (f"The source reported {event.new_status or view.outcome}; "
                             "it gave no further reason.") if negative and event else None,
            "note": view.note,
        })
    return rows


def _partial(db: Session, claim_id: uuid.UUID) -> dict | None:
    record = db.scalar(sa.select(PaymentReconciliationRecord).where(
        PaymentReconciliationRecord.claim_id == claim_id,
        PaymentReconciliationRecord.status == "amount_mismatch",
        PaymentReconciliationRecord.observed_amount_paise.is_not(None),
        PaymentReconciliationRecord.expected_amount_paise.is_not(None),
    ).order_by(PaymentReconciliationRecord.created_at.desc()).limit(1))
    if record is None or record.observed_amount_paise >= record.expected_amount_paise:
        return None
    return {"expected_rupees": rupees(record.expected_amount_paise),
            "observed_rupees": rupees(record.observed_amount_paise), "note": record.mismatch_note}


def paid_amount(db: Session, timeline: Timeline) -> int | None:
    """What the verified payment response says was paid, in paise. None unless confirmed."""
    stage = timeline.stage(10)
    if not timeline.payment.confirmed or stage.event_id is None:
        return None
    return db.scalar(sa.select(PaymentEventDetail.amount_paise).where(
        PaymentEventDetail.ledger_event_id == stage.event_id))


def claim_card(db: Session, claim: Claim, *, now: datetime) -> dict[str, Any]:
    timeline = build_timeline(db, StateScope.for_state(claim.state_code), claim.id, now=now)
    partial = _partial(db, claim.id)
    last_activity = max(filter(None, [timeline.as_of, claim.status_changed_at]), default=None)
    status_is_open = claim.status not in _TERMINAL and not timeline.payment.confirmed
    stages = stage_rows(db, timeline)
    flags = []
    if timeline.data_origin == "none":
        flags.append("missing_record")
    if status_is_open and last_activity and now - last_activity > DELAY_AFTER:
        flags.append("delayed_processing")
    if partial:
        flags.append("partial_payment")
    if timeline.payment.status in ("failed", "returned", "reversed"):
        flags.append(f"{timeline.payment.status}_payment")
    if claim.status == ClaimStatus.REJECTED.value or any(
            s["outcome"] == "rejected" for s in stages):
        flags.append("rejected")
    heads = db.execute(
        sa.select(IncentiveHead.code, IncentiveHead.name, sa.func.sum(ClaimItem.quantity),
                  sa.func.sum(ClaimItem.calculated_amount_paise),
                  sa.func.sum(ClaimItem.approved_amount_paise),
                  sa.func.count(ClaimItem.approved_amount_paise))
        .join(ClaimItem, ClaimItem.incentive_head_id == IncentiveHead.id)
        .where(ClaimItem.claim_id == claim.id, ClaimItem.status == "active")
        .group_by(IncentiveHead.code, IncentiveHead.name).order_by(IncentiveHead.code)).all()
    paid = paid_amount(db, timeline)
    # Demo data: the worker is a DEMO worker, or every ledger event of the claim is synthetic.
    # A claim with any real event is never badged as a demo.
    worker = db.get(Worker, claim.worker_id)
    is_demo = timeline.data_origin == "synthetic" or (
        timeline.data_origin == "none" and worker is not None and is_demo_asha_id(worker.asha_id))
    return {
        "claim_id": str(claim.id), "claim_number": claim.claim_number,
        "period": f"{claim.period_year:04d}-{claim.period_month:02d}",
        # The application's own workflow state. It is not government evidence.
        "voucher": {"status": claim.status, "source_system": "asha_shahayak",
                    "submitted_at": iso(claim.submitted_at), "status_changed_at": iso(claim.status_changed_at)},
        "amounts": {"calculated_rupees": rupees(claim.calculated_amount_paise),
                    "submitted_rupees": rupees(claim.submitted_amount_paise),
                    "verified_rupees": rupees(claim.verified_amount_paise),
                    "approved_rupees": rupees(claim.approved_amount_paise),
                    "paid_rupees": rupees(paid) if paid is not None else None},
        "incentive_heads": [
            {"code": c, "name": n, "quantity": int(q or 0), "calculated_rupees": rupees(calc),
             # Approved is shown only when every item has an approved amount.
             "approved_rupees": rupees(appr) if counted else None}
            for c, n, q, calc, appr, counted in heads],
        "payment": {"confirmed": timeline.payment.confirmed, "status": timeline.payment.status,
                    "note": timeline.payment.note},
        "data_origin": timeline.data_origin, "is_synthetic": timeline.data_origin == "synthetic",
        "is_demo": is_demo, "demo_badge": badge() if is_demo else None,
        "stale": timeline.stale, "as_of": iso(timeline.as_of),
        "flags": flags, "partial_payment": partial, "stages": stages,
    }


def build_worker_dashboard(db: Session, worker: Worker, *, period: tuple[int, int] | None = None,
                           now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    year, month = period or (now.year, now.month)
    claims = list(db.scalars(sa.select(Claim).where(Claim.worker_id == worker.id)
                             .order_by(Claim.period_year.desc(), Claim.period_month.desc(),
                                       Claim.created_at.desc()).limit(MAX_CLAIMS)))
    cards = [claim_card(db, c, now=now) for c in claims]
    wanted = f"{year:04d}-{month:02d}"
    activities = list(db.scalars(sa.select(Activity).where(
        Activity.worker_id == worker.id, Activity.period_year == year, Activity.period_month == month,
    ).order_by(Activity.activity_date).limit(200)))
    in_period = [c for c in cards if c["period"] == wanted]
    grievances = list(db.scalars(sa.select(Grievance).where(Grievance.worker_id == worker.id)
                                 .order_by(Grievance.created_at.desc()).limit(50)))
    return {
        "generated_at": iso(now),
        "profile": {"asha_id": worker.asha_id, "name": worker.full_name, "state_code": worker.state_code,
                    "registration_status": worker.registration_status,
                    "bank_verification_status": worker.bank_verification_status,
                    "mobile_masked": worker.mobile_masked, "bank_account_masked": worker.bank_account_masked},
        "facility": {"district_code": worker.district_code, "block_code": worker.block_code,
                     "phc_code": worker.phc_code, "subcentre_code": worker.subcentre_code,
                     "village_code": worker.village_code},
        "period": wanted,
        "activities": [{"activity_type": a.activity_type, "activity_date": a.activity_date.isoformat(),
                        "verification_status": a.verification_status, "source_system": a.source_system,
                        "evidence_reference": a.evidence_ref, "is_duplicate": a.duplicate_of_id is not None}
                       for a in activities],
        "claims_for_period": in_period,
        "has_claim_for_period": bool(in_period),
        "period_note": None if in_period else "No claim is on record for this period (UNKNOWN).",
        "has_synthetic_data": any(c["data_origin"] in ("synthetic", "mixed") for c in cards),
        "has_demo_data": any(c["is_demo"] for c in cards),
        "demo_badge": badge() if any(c["is_demo"] for c in cards) else None,
        "statement": [
            {"claim_number": c["claim_number"], "period": c["period"], "voucher_status": c["voucher"]["status"],
             "approved_rupees": c["amounts"]["approved_rupees"], "paid_rupees": c["amounts"]["paid_rupees"],
             "payment_status": c["payment"]["status"], "payment_confirmed": c["payment"]["confirmed"],
             "data_origin": c["data_origin"], "is_demo": c["is_demo"], "flags": c["flags"]} for c in cards],
        "claims": cards,
        "grievances": [{"grievance_number": g.grievance_number, "status": g.status, "category": g.category,
                        "claim_id": str(g.claim_id) if g.claim_id else None,
                        "ledger_event_id": str(g.ledger_event_id) if g.ledger_event_id else None,
                        "created_at": iso(g.created_at)} for g in grievances],
    }


def own_claim(db: Session, worker: Worker, claim_id: uuid.UUID) -> Claim | None:
    return db.scalar(sa.select(Claim).where(Claim.id == claim_id, Claim.worker_id == worker.id))


def own_event(db: Session, worker: Worker, event_id: uuid.UUID) -> PaymentEventLedger | None:
    """A ledger event about this worker: linked to her directly or through one of her claims."""
    return db.scalar(sa.select(PaymentEventLedger).where(
        PaymentEventLedger.id == event_id, PaymentEventLedger.state_code == worker.state_code,
        sa.or_(PaymentEventLedger.worker_id == worker.id,
               PaymentEventLedger.claim_id.in_(sa.select(Claim.id).where(Claim.worker_id == worker.id)),
               PaymentEventLedger.id.in_(sa.select(PaymentReconciliationRecord.ledger_event_id).where(
                   PaymentReconciliationRecord.claim_id.in_(
                       sa.select(Claim.id).where(Claim.worker_id == worker.id)),
                   PaymentReconciliationRecord.status.in_(["matched", "resolved"]),
                   PaymentReconciliationRecord.ledger_event_id.is_not(None))))))
