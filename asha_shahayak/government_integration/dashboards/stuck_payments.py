"""Stuck-payment view: which claim has waited at which stage, for how long, and what is known about why.

Read-only. Nothing here approves, rejects, pays or edits.

Where a claim is comes from stored evidence only:
- stages 1 to 6 (the internal workflow): `Claim.status` and `Claim.status_changed_at`;
- stages 7 to 11 (FAMS, PFMS, bank, reconciliation): the payment ledger, through `build_timeline`.
  Real evidence wins over synthetic, as everywhere else. A demo claim keeps the "डेमो डेटा" badge.

A claim whose position or entry time cannot be established is listed as UNKNOWN. It is never
counted as stuck, because "no evidence" is not "waiting a long time".

Causes are derived from records, never guessed. A claim with no stored reason gets the cause
UNKNOWN, plus who it is waiting on and the usual cycle date marked "सामान्य चक्र, पक्का नहीं"
(the usual cycle is a general pattern, not a promise about this claim).
"""

from collections import Counter
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...auth.principal import Principal
from ...db.base import utcnow
from ...db.enums import ClaimStatus as CS
from ...db.models import (
    ApprovalHistory, Claim, IntegrationConnector, PaymentTransaction, Worker, WorkerIdentityMapping,
)
from ..access import StateScope
from ..demo_marker import badge, demo_claim_ids
from ..synchronization import freshness
from ..tracking.payment_timeline import StageState, build_timeline
from ..tracking.stages import NEGATIVE
from .common import iso, scoped_worker_ids, worker_filters

LIMIT = 500
UNKNOWN = "UNKNOWN"
CYCLE_NOTE_HI = "सामान्य चक्र, पक्का नहीं"
NOTE = ("Read-only. Days are counted from the time the current stage was recorded. A stage with no recorded "
        "time or evidence is shown as UNKNOWN and is never counted as stuck. Causes come only from stored "
        "records; when none is stored the cause is UNKNOWN.")

#: Who a claim waits on, by code. (label, Hindi label)
WAITING_ON: dict[str, tuple[str, str]] = {
    "asha": ("ASHA (submit or correct the claim)", "ASHA (दावा जमा या सुधार)"),
    "anm": ("ANM voucher verification", "ANM voucher सत्यापन"),
    "bcpm": ("BCPM claim entry", "BCPM प्रविष्टि"),
    "moic": ("MOIC approval", "MOIC approval"),
    "bam": ("BAM processing", "BAM प्रोसेसिंग"),
    "fams": ("FAMS", "FAMS"),
    "pfms": ("PFMS", "PFMS"),
    "bank": ("Bank or payment response", "बैंक / भुगतान का जवाब"),
    "reconciliation": ("Reconciliation of the bank response", "बैंक रिकॉर्ड का मिलान"),
}

#: Days at a stage after which a claim is listed as stuck. Override with Settings.stuck_after_days.
DEFAULT_STUCK_AFTER_DAYS: dict[str, int] = {
    "asha": 10, "anm": 7, "bcpm": 7, "moic": 7, "bam": 7, "fams": 10, "pfms": 10, "bank": 10, "reconciliation": 15,
}

_BY_STATUS: dict[str, str] = {
    CS.CLAIM_CREATED.value: "asha", CS.RETURNED_FOR_CORRECTION.value: "asha",
    CS.SUBMITTED.value: "anm", CS.ANM_VERIFICATION_PENDING.value: "anm",
    CS.ANM_VERIFIED.value: "bcpm", CS.BCPM_ENTRY_PENDING.value: "bcpm",
    CS.BCPM_VERIFIED.value: "moic", CS.MOIC_APPROVAL_PENDING.value: "moic",
    CS.MOIC_APPROVED.value: "bam",
    CS.BAM_PROCESSING_PENDING.value: "fams", CS.PAYMENT_BATCH_CREATED.value: "fams", CS.SENT_TO_FAMS.value: "fams",
    CS.FAMS_ACCEPTED.value: "pfms", CS.SENT_TO_PFMS.value: "pfms",
    CS.PFMS_ACCEPTED.value: "bank", CS.PAYMENT_PROCESSING.value: "bank",
    CS.BANK_FAILURE.value: "bam", CS.PAYMENT_RETURNED.value: "bam",
    CS.RECONCILIATION_PENDING.value: "reconciliation",
}
_DONE = (CS.RECONCILED.value, CS.CLOSED.value, CS.REJECTED.value, CS.BANK_SUCCESS.value)
# After a positive ledger stage the claim waits on this source; a negative stage goes back to the BAM.
_AFTER_STAGE = {7: "pfms", 8: "bank", 9: "bank", 10: "reconciliation"}
#: The usual cycle, as already told to workers in whatsapp.build_reply.
_CYCLE_HI = {"anm": "सामान्य तौर पर ANM voucher हर महीने 20 तारीख तक",
             "moic": "सामान्य तौर पर MOIC approval हर महीने 28 तारीख तक",
             "bam": "सामान्य तौर पर BAM payment अगले महीने की 5 तारीख तक"}


def thresholds_from(overrides: dict[str, int] | None) -> dict[str, int]:
    merged = dict(DEFAULT_STUCK_AFTER_DAYS)
    for key, days in (overrides or {}).items():
        if key in merged and isinstance(days, int) and days > 0:
            merged[key] = days
    return merged


def _position(db: Session, scope: StateScope, claim: Claim, now: datetime) -> dict[str, Any] | None:
    """Where the claim is, from stored evidence: {waiting_on, since, source, ledger}. None if unknown."""
    ledger_scope = scope if not scope.all_states else StateScope.for_state(claim.state_code)
    timeline = build_timeline(db, ledger_scope, claim.id, now=now)
    external = [s for s in timeline.stages if s.number >= 7 and s.state is not StageState.UNKNOWN]
    if external:
        top = max(external, key=lambda s: s.number)
        bank = next((s for s in external if s.number == 10), None)
        if top.number > 10 and bank is not None and bank.outcome in NEGATIVE:
            top = bank  # a failed payment is not "at stage 11"
        since = top.source_timestamp or top.received_at
        if top.number >= 11 and top.outcome not in NEGATIVE:
            return {"done": True}
        waiting = "bam" if top.outcome in NEGATIVE else _AFTER_STAGE.get(top.number)
        if waiting is None:
            return None
        return {"waiting_on": waiting, "since": since, "stage": top.number, "outcome": top.outcome,
                "source": f"ledger stage {top.number}", "origin": timeline.data_origin,
                "ledger_stages": [s.number for s in external]}
    waiting = _BY_STATUS.get(claim.status)
    if waiting is None or claim.status_changed_at is None:
        return None
    return {"waiting_on": waiting, "since": claim.status_changed_at, "stage": None, "outcome": None,
            "source": f"claim status {claim.status}", "origin": timeline.data_origin, "ledger_stages": []}


def _causes(db: Session, scope: StateScope, claim: Claim, position: dict, worker_id, fresh_cache: dict,
            mapped_cache: dict, now: datetime) -> list[dict[str, Any]]:
    """Causes found in stored records. An empty list means none is stored."""
    found: list[dict[str, Any]] = []
    waiting = position["waiting_on"]
    # A stored decision reason (internal return or rejection, then correction).
    last = db.scalar(sa.select(ApprovalHistory).where(
        ApprovalHistory.claim_id == claim.id, ApprovalHistory.decision.in_(["reject", "return_for_correction"]))
        .order_by(ApprovalHistory.created_at.desc()).limit(1))
    if last is not None and claim.status == CS.RETURNED_FOR_CORRECTION.value:
        reason = (last.reason or "").strip()
        found.append({"code": "returned_with_reason" if reason else "returned_without_reason",
                      "text": f"Returned for correction by {last.approver_role}: {reason}" if reason else
                      "Returned for correction but no reason is stored",
                      "evidence": {"approval_history": last.workflow_stage, "recorded_at": iso(last.created_at)}})
    if position.get("outcome") in NEGATIVE:
        txn = db.scalar(sa.select(PaymentTransaction).where(PaymentTransaction.claim_id == claim.id)
                        .order_by(PaymentTransaction.updated_at.desc()).limit(1))
        code = (txn.failure_code if txn else None) or None
        reason = ((txn.failure_reason if txn else None) or "").strip()
        if code or reason:
            found.append({"code": "source_reported_failure",
                          "text": f"The source reported {position['outcome']}: {reason or code}",
                          "evidence": {"failure_code": code, "ledger_stage": position["stage"]}})
        else:
            found.append({"code": "rejection_reason_not_stored",
                          "text": f"The source reported {position['outcome']} but no reason is stored",
                          "evidence": {"ledger_stage": position["stage"]}})
    if waiting in ("fams", "pfms", "bank", "reconciliation") and not position["ledger_stages"]:
        found.append({"code": "no_payment_event_recorded",
                      "text": "The claim is past BAM processing but no FAMS, PFMS or bank event is recorded for it",
                      "evidence": {"claim_status": claim.status}})
        if worker_id not in mapped_cache:
            mapped_cache[worker_id] = db.scalar(sa.select(sa.func.count()).select_from(WorkerIdentityMapping).where(
                WorkerIdentityMapping.internal_worker_id == worker_id, WorkerIdentityMapping.status == "active")) or 0
        if not mapped_cache[worker_id]:
            found.append({"code": "identity_unmapped",
                          "text": "No active identity mapping links this worker to the government systems, so "
                                  "their responses cannot be matched to her",
                          "evidence": {"active_identity_mappings": 0}})
    if waiting in ("fams", "pfms", "bank", "reconciliation"):
        if claim.state_code not in fresh_cache:
            states = StateScope.for_state(claim.state_code)
            rows = [freshness(db, states, c, now=now) for c in db.scalars(
                states.apply(sa.select(IntegrationConnector), IntegrationConnector))]
            fresh_cache[claim.state_code] = rows
        rows = fresh_cache[claim.state_code]
        if not rows:
            found.append({"code": "no_source_connected", "text": "No data source is registered for this state",
                          "evidence": {"connectors": 0}})
        elif not any(r.state == "fresh" for r in rows):
            newest = max((r.last_success_at for r in rows if r.last_success_at), default=None)
            found.append({"code": "source_stale",
                          "text": "No source for this state has synchronised recently, so a newer status may exist "
                                  "that has not been received",
                          "evidence": {"last_success_at": iso(newest), "connectors": len(rows)}})
    return found


def stuck_view(db: Session, principal: Principal, scope: StateScope, *, now: datetime | None = None,
               thresholds: dict[str, int] | None = None) -> dict:
    now = now or utcnow()
    limits = thresholds_from(thresholds)
    worker_filters(principal, scope)  # raises ScopeError when the account has no valid scope
    ids = scoped_worker_ids(principal, scope)
    rows = db.execute(
        scope.apply(sa.select(Claim, Worker.asha_id, Worker.district_code, Worker.block_code, Worker.id)
                    .join(Worker, Worker.id == Claim.worker_id), Claim)
        .where(Claim.worker_id.in_(ids), Claim.status.notin_(_DONE))
        .order_by(Claim.status_changed_at).limit(LIMIT)).all()
    demo = demo_claim_ids(db, [c.id for c, *_ in rows])
    fresh_cache: dict = {}
    mapped_cache: dict = {}
    stuck, unknown, open_by_stage = [], [], Counter()
    for claim, asha, district, block, worker_id in rows:
        base = {"claim_number": claim.claim_number, "asha_id": asha, "district_code": district, "block_code": block,
                "period": f"{claim.period_year:04d}-{claim.period_month:02d}", "claim_status": claim.status,
                "is_demo": claim.id in demo, "demo_badge": badge() if claim.id in demo else None}
        position = _position(db, scope, claim, now)
        if position is not None and position.get("done"):
            continue
        if position is None or position["since"] is None:
            unknown.append({**base, "stage": UNKNOWN, "days_at_stage": None,
                            "note": "The stage or the time it was recorded is not known, so this claim is not "
                                    "counted as stuck."})
            continue
        waiting = position["waiting_on"]
        open_by_stage[waiting] += 1
        days = max((now - position["since"]).days, 0)
        if days < limits[waiting]:
            continue
        causes = _causes(db, scope, claim, position, worker_id, fresh_cache, mapped_cache, now)
        label, label_hi = WAITING_ON[waiting]
        cycle = _CYCLE_HI.get(waiting)
        stuck.append({
            **base, "stage": waiting, "stage_label": label, "days_at_stage": days, "at_stage_since": iso(position["since"]),
            "stuck_after_days": limits[waiting], "evidence": position["source"],
            "waiting_on": {"code": waiting, "label": label, "label_hi": label_hi},
            "cause": causes[0] if causes else {"code": UNKNOWN, "text": "No reason is recorded for this wait",
                                              "evidence": {}},
            "other_causes": causes[1:],
            "usual_cycle": {"text_hi": cycle, "certainty_hi": CYCLE_NOTE_HI} if cycle else None})
    stuck.sort(key=lambda r: (-r["days_at_stage"], r["claim_number"]))
    by_stage = Counter(r["stage"] for r in stuck)
    return {"view": "stuck", "read_only": True, "notice": NOTE, "generated_at": iso(now),
            "scope": {"state_code": scope.state_code or "ALL", "district_code": principal.district_code,
                      "block_code": principal.block_code},
            "data_origin_note": "Demonstration claims carry the डेमो डेटा badge and are never a confirmed payment.",
            "demo_badge": badge(),
            "thresholds_days": limits,
            "stuck_by_stage": {k: {"stuck": by_stage.get(k, 0), "open": open_by_stage.get(k, 0)}
                               for k in WAITING_ON if open_by_stage.get(k) or by_stage.get(k)},
            "stuck_claims": stuck,
            "unknown_stage": unknown}
