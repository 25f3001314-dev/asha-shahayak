"""Read-only tracking views for ANM, BCPM, MOIC, BAM and district/state officers.

Nothing here approves, rejects, pays or edits. Official decisions stay in the government
systems and with the officers who own them; these views only show what has been recorded.

Every query is limited by the officer's state (StateScope) and by the finer limits in
`common.worker_filters` (block, district, assigned workers). Real and synthetic records are
counted separately, and a count of zero is a count, not a claim that the system is healthy:
each view carries `data_origin_note` to say which kinds of records it is looking at.
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...auth.principal import Principal
from ...db.base import utcnow
from ...db.enums import ClaimStatus as CS
from ...db.models import (
    Activity, ApprovalHistory, Claim, ClaimItem, ConnectorSyncRun, DeadLetterItem, IntegrationConnector,
    PaymentBatch, PaymentEventLedger, PaymentReconciliationRecord, PaymentTransaction, ReconciliationReviewItem,
    VerificationRecord, Worker,
)
from ..access import StateScope
from ..demo_marker import badge, demo_claim_ids
from ..synchronization import freshness
from ..tracking.stages import NEGATIVE, stage_for
from .common import iso, rupees, scoped_worker_ids, worker_filters
from .worker_view import DELAY_AFTER, previous_period

LIMIT = 100
_TERMINAL = (CS.RECONCILED.value, CS.CLOSED.value, CS.REJECTED.value)
NOTE = ("Read-only view of recorded data. Approval and payment decisions are made in the government "
        "systems by the responsible officers; nothing here can approve, reject or pay.")


def _origin(event: PaymentEventLedger) -> str:
    return "synthetic" if event.is_synthetic else "real"


def _amount_expr():
    return sa.func.coalesce(Claim.approved_amount_paise, Claim.verified_amount_paise,
                            Claim.submitted_amount_paise, Claim.calculated_amount_paise)


def _claim_rows(db: Session, principal: Principal, scope: StateScope, *conditions, now: datetime,
                limit: int = LIMIT) -> list[dict]:
    rows = db.execute(
        scope.apply(sa.select(Claim, Worker.asha_id, Worker.district_code, Worker.block_code)
                    .join(Worker, Worker.id == Claim.worker_id), Claim)
        .where(Claim.worker_id.in_(scoped_worker_ids(principal, scope)), *conditions)
        .order_by(Claim.status_changed_at).limit(limit)).all()
    synthetic_only = demo_claim_ids(db, [c.id for c, *_ in rows])
    return [{"claim_number": c.claim_number, "asha_id": asha, "district_code": dist, "block_code": block,
             "period": f"{c.period_year:04d}-{c.period_month:02d}", "status": c.status,
             "amount_rupees": rupees(_amount_value(c)), "status_changed_at": iso(c.status_changed_at),
             "age_days": (now - c.status_changed_at).days,
             # Demo data: every ledger event of the claim is synthetic. Any real event removes the badge.
             "is_demo": c.id in synthetic_only, "demo_badge": badge() if c.id in synthetic_only else None}
            for c, asha, dist, block in rows]


def _amount_value(claim: Claim) -> int | None:
    for value in (claim.approved_amount_paise, claim.verified_amount_paise, claim.submitted_amount_paise,
                  claim.calculated_amount_paise):
        if value is not None:
            return value
    return None


def _count(db: Session, principal: Principal, scope: StateScope, *conditions) -> int:
    return db.scalar(scope.apply(sa.select(sa.func.count()).select_from(Claim), Claim).where(
        Claim.worker_id.in_(scoped_worker_ids(principal, scope)), *conditions)) or 0


def _staged_events(db: Session, principal: Principal, scope: StateScope, stages: set[int]) -> list[tuple]:
    """(event, hit, worker) for ledger events that are evidence for one of `stages`.

    A corrected event is left out. Events not tied to a worker are only included when the
    officer has no finer limit than the state (they cannot be placed in a block or district)."""
    fine = len(worker_filters(principal, scope)) > (0 if scope.all_states else 1)
    statement = scope.apply(sa.select(PaymentEventLedger, Worker).outerjoin(
        Worker, Worker.id == PaymentEventLedger.worker_id), PaymentEventLedger)
    if fine:
        statement = statement.where(PaymentEventLedger.worker_id.in_(scoped_worker_ids(principal, scope)))
    rows = db.execute(statement.order_by(PaymentEventLedger.received_at)).all()
    corrected = {e.correction_of_event_id for e, _ in rows if e.correction_of_event_id}
    out = []
    for event, worker in rows:
        hit = stage_for(event.event_type, event.new_status)
        if hit and hit.number in stages and event.id not in corrected:
            out.append((event, hit, worker))
    return out


def _split(events: list[tuple], outcome_filter=None) -> dict[str, int]:
    counter: Counter = Counter()
    for event, hit, _ in events:
        if outcome_filter is None or outcome_filter(hit):
            counter[_origin(event)] += 1
    return {"real": counter["real"], "synthetic": counter["synthetic"]}


def _meta(role: str, principal: Principal, scope: StateScope, now: datetime) -> dict[str, Any]:
    return {"view": role, "read_only": True, "notice": NOTE, "generated_at": iso(now),
            "scope": {"state_code": scope.state_code or "ALL", "district_code": principal.district_code,
                      "block_code": principal.block_code},
            "data_origin_note": "Real and synthetic (demonstration) records are counted separately. "
                                "A zero means no such record was found, not that the step is healthy.",
            "demo_badge": badge()}


# --- ANM -----------------------------------------------------------------------------------
def anm_view(db: Session, principal: Principal, scope: StateScope, *, now: datetime | None = None) -> dict:
    now = now or utcnow()
    queue = _claim_rows(db, principal, scope,
                        Claim.status.in_([CS.SUBMITTED.value, CS.ANM_VERIFICATION_PENDING.value]), now=now)
    with_activity = sa.select(ClaimItem.claim_id).where(ClaimItem.activity_id.is_not(None),
                                                         ClaimItem.status == "active")
    missing = _claim_rows(db, principal, scope, Claim.status.notin_(_TERMINAL), Claim.id.notin_(with_activity),
                          now=now)
    returned = _claim_rows(db, principal, scope, Claim.status == CS.RETURNED_FOR_CORRECTION.value, now=now)
    stamps = db.execute(
        sa.select(VerificationRecord, Claim.claim_number, Worker.asha_id)
        .join(Claim, Claim.id == VerificationRecord.claim_id).join(Worker, Worker.id == Claim.worker_id)
        .where(Claim.state_code == scope.state_code if not scope.all_states else sa.true(),
               Claim.worker_id.in_(scoped_worker_ids(principal, scope)))
        .order_by(VerificationRecord.created_at.desc()).limit(LIMIT)).all()
    return {**_meta("anm", principal, scope, now),
            "verification_queue": queue,
            "missing_activity_records": missing,
            "returned_vouchers": returned,
            "verification_timestamps": [
                {"claim_number": number, "asha_id": asha, "verification_type": v.verification_type,
                 "decision": v.decision, "verifier_role": v.verifier_role, "verified_at": iso(v.created_at),
                 "evidence_reference": v.evidence_ref} for v, number, asha in stamps]}


# --- BCPM ----------------------------------------------------------------------------------
def _connector_runs(db: Session, scope: StateScope, prefix: str) -> list[dict]:
    connectors = list(db.scalars(scope.apply(sa.select(IntegrationConnector), IntegrationConnector).where(
        IntegrationConnector.connector_code.like(f"{prefix}%"))))
    out = []
    for connector in connectors:
        runs = list(db.scalars(sa.select(ConnectorSyncRun).where(ConnectorSyncRun.connector_id == connector.id)
                               .order_by(ConnectorSyncRun.started_at.desc()).limit(5)))
        dead = db.execute(sa.select(DeadLetterItem.reason_code, sa.func.count()).where(
            DeadLetterItem.connector_id == connector.id, DeadLetterItem.status == "open")
            .group_by(DeadLetterItem.reason_code)).all()
        out.append({"connector_code": connector.connector_code, "mode": connector.mode,
                    "is_synthetic": connector.mode == "mock",
                    "recent_runs": [{"status": r.status, "started_at": iso(r.started_at),
                                     "finished_at": iso(r.finished_at), "received": r.records_received,
                                     "accepted": r.records_accepted, "rejected": r.records_rejected}
                                    for r in runs],
                    "open_rejected_records_by_reason": {code: n for code, n in dead}})
    return out


def bcpm_view(db: Session, principal: Principal, scope: StateScope, *, now: datetime | None = None,
              period: tuple[int, int] | None = None) -> dict:
    now = now or utcnow()
    year, month = period or previous_period(now)
    ids = scoped_worker_ids(principal, scope)
    entry = _claim_rows(db, principal, scope, Claim.status.in_(
        [CS.ANM_VERIFIED.value, CS.BCPM_ENTRY_PENDING.value, CS.BCPM_VERIFIED.value]), now=now)
    has_activity = sa.exists().where(Activity.worker_id == Worker.id, Activity.period_year == year,
                                     Activity.period_month == month, Activity.duplicate_of_id.is_(None))
    has_claim = sa.exists().where(Claim.worker_id == Worker.id, Claim.period_year == year,
                                  Claim.period_month == month)
    missing = db.execute(sa.select(Worker.asha_id, Worker.block_code, sa.select(sa.func.count()).where(
        Activity.worker_id == Worker.id, Activity.period_year == year,
        Activity.period_month == month).correlate(Worker).scalar_subquery())
        .where(Worker.id.in_(ids), has_activity, ~has_claim).order_by(Worker.asha_id).limit(LIMIT)).all()
    dup_activities = db.execute(
        sa.select(Activity, Worker.asha_id).join(Worker, Worker.id == Activity.worker_id)
        .where(Activity.duplicate_of_id.is_not(None), Activity.worker_id.in_(ids))
        .order_by(Activity.created_at.desc()).limit(LIMIT)).all()
    dup_claims = db.execute(
        scope.apply(sa.select(Worker.asha_id, Claim.period_year, Claim.period_month, sa.func.count())
                    .join(Worker, Worker.id == Claim.worker_id), Claim)
        .where(Claim.worker_id.in_(ids)).group_by(Worker.asha_id, Claim.period_year, Claim.period_month)
        .having(sa.func.count() > 1).limit(LIMIT)).all()
    pending = [CS.SUBMITTED.value, CS.ANM_VERIFICATION_PENDING.value, CS.ANM_VERIFIED.value,
               CS.BCPM_ENTRY_PENDING.value, CS.BCPM_VERIFIED.value, CS.MOIC_APPROVAL_PENDING.value,
               CS.BAM_PROCESSING_PENDING.value]
    block_rows = db.execute(
        scope.apply(sa.select(Worker.block_code, sa.func.count(), sa.func.sum(_amount_expr()),
                              sa.func.count(sa.case((_amount_expr().is_(None), 1))))
                    .join(Worker, Worker.id == Claim.worker_id), Claim)
        .where(Claim.worker_id.in_(ids), Claim.status.in_(pending)).group_by(Worker.block_code)
        .order_by(Worker.block_code)).all()
    return {**_meta("bcpm", principal, scope, now), "period": f"{year:04d}-{month:02d}",
            "claim_entry": entry,
            "claim_entry_events": _split(_staged_events(db, principal, scope, {4})),
            "import_validation": _connector_runs(db, scope, "bcpm_mis"),
            "missing_claim_report": [{"asha_id": a, "block_code": b, "activities_in_period": n}
                                     for a, b, n in missing],
            "duplicate_detection": {
                "duplicate_activities": [{"asha_id": asha, "activity_type": a.activity_type,
                                          "activity_date": a.activity_date.isoformat(),
                                          "duplicate_of_id": str(a.duplicate_of_id)} for a, asha in dup_activities],
                "workers_with_several_claims_in_a_period": [
                    {"asha_id": a, "period": f"{y:04d}-{m:02d}", "claims": n} for a, y, m, n in dup_claims]},
            "block_wise_pending_claims": [
                {"block_code": b, "claims": n, "amount_rupees": rupees(total) if total is not None else None,
                 "claims_with_unknown_amount": unknown} for b, n, total, unknown in block_rows]}


# --- MOIC ----------------------------------------------------------------------------------
def moic_view(db: Session, principal: Principal, scope: StateScope, *, now: datetime | None = None) -> dict:
    now = now or utcnow()
    ids = scoped_worker_ids(principal, scope)
    queue = _claim_rows(db, principal, scope, Claim.status.in_(
        [CS.MOIC_APPROVAL_PENDING.value, CS.BCPM_VERIFIED.value]), now=now)
    returned = _claim_rows(db, principal, scope, Claim.status == CS.RETURNED_FOR_CORRECTION.value, now=now)
    history = db.execute(
        sa.select(ApprovalHistory, Claim, Worker.asha_id).join(Claim, Claim.id == ApprovalHistory.claim_id)
        .join(Worker, Worker.id == Claim.worker_id)
        .where(Claim.worker_id.in_(ids), *( [] if scope.all_states else [Claim.state_code == scope.state_code]))
        .order_by(ApprovalHistory.created_at.desc()).limit(500)).all()
    rejections = [(h, c, a) for h, c, a in history if h.decision in ("reject", "return_for_correction")]
    durations = [(h.created_at - c.submitted_at) for h, c, _ in history
                 if h.decision == "approve" and c.submitted_at is not None]
    seconds = [d.total_seconds() for d in durations if d >= timedelta(0)]
    return {**_meta("moic", principal, scope, now),
            "approval_queue": queue, "returned_claims": returned,
            "rejection_reasons": {
                "by_reason": dict(Counter(h.reason or "no reason recorded" for h, _, _ in rejections)),
                "recent": [{"claim_number": c.claim_number, "asha_id": a, "decision": h.decision,
                            "reason": h.reason, "decided_at": iso(h.created_at)}
                           for h, c, a in rejections[:LIMIT]]},
            "approval_duration": {
                "approvals_measured": len(seconds),
                "average_days": round(sum(seconds) / len(seconds) / 86400, 2) if seconds else None,
                "longest_days": round(max(seconds) / 86400, 2) if seconds else None,
                "note": "Submission to approval, only where both times are recorded."}}


# --- BAM -----------------------------------------------------------------------------------
def bam_view(db: Session, principal: Principal, scope: StateScope, *, now: datetime | None = None) -> dict:
    now = now or utcnow()
    ids = scoped_worker_ids(principal, scope)
    batches = list(db.scalars(scope.apply(sa.select(PaymentBatch), PaymentBatch)
                              .order_by(PaymentBatch.created_at.desc()).limit(LIMIT)))
    fams = _staged_events(db, principal, scope, {7})
    pfms = _staged_events(db, principal, scope, {8})
    bank = _staged_events(db, principal, scope, {10})
    failed_txn = db.execute(
        sa.select(PaymentTransaction, Claim.claim_number, Worker.asha_id)
        .join(Claim, Claim.id == PaymentTransaction.claim_id).join(Worker, Worker.id == PaymentTransaction.worker_id)
        .where(PaymentTransaction.status.in_(["failed", "returned", "reversed"]),
               PaymentTransaction.worker_id.in_(ids), *([] if scope.all_states else [Claim.state_code == scope.state_code]))
        .order_by(PaymentTransaction.updated_at.desc()).limit(LIMIT)).all()
    recon = db.execute(
        scope.apply(sa.select(PaymentReconciliationRecord.status, sa.func.count()), PaymentReconciliationRecord)
        .where(sa.or_(PaymentReconciliationRecord.worker_id.in_(ids),
                      PaymentReconciliationRecord.worker_id.is_(None) if len(worker_filters(principal, scope)) <= 1
                      else sa.false()))
        .group_by(PaymentReconciliationRecord.status)).all()
    open_reviews = db.scalar(scope.apply(sa.select(sa.func.count()).select_from(ReconciliationReviewItem),
                                         ReconciliationReviewItem).where(ReconciliationReviewItem.status == "open")) or 0
    processing = _claim_rows(db, principal, scope, Claim.status == CS.MOIC_APPROVED.value, now=now)
    return {**_meta("bam", principal, scope, now),
            "processing_queue": processing,
            "financial_batch_status": {
                "by_status": dict(Counter(b.status for b in batches)),
                "batches": [{"batch_number": b.batch_number, "status": b.status, "source_mode": b.source_mode,
                             "is_synthetic": b.source_mode == "mock", "total_rupees": rupees(b.total_amount_paise),
                             "transaction_count": b.transaction_count, "created_at": iso(b.created_at)}
                            for b in batches]},
            "fams_submission_status": {
                "claims_sent_to_fams": _count(db, principal, scope, Claim.status == CS.SENT_TO_FAMS.value),
                "fams_accepted_events": _split(fams, lambda h: h.outcome not in NEGATIVE),
                "fams_rejected_events": _split(fams, lambda h: h.outcome in NEGATIVE)},
            "pfms_response": {
                "accepted_events": _split(pfms, lambda h: h.outcome not in NEGATIVE),
                "rejected_events": _split(pfms, lambda h: h.outcome in NEGATIVE)},
            "failed_transactions": {
                "bank_response_events": {o: _split(bank, lambda h, o=o: h.outcome == o)
                                         for o in ("failed", "returned", "reversed")},
                "transactions": [{"claim_number": number, "asha_id": asha, "status": t.status,
                                  "source_mode": t.source_mode, "is_synthetic": t.source_mode == "mock",
                                  "amount_rupees": rupees(t.amount_paise), "failure_code": t.failure_code,
                                  "failure_reason": t.failure_reason, "response_at": iso(t.response_at)}
                                 for t, number, asha in failed_txn]},
            "reconciliation_reports": {"by_status": {status: n for status, n in recon},
                                       "open_manual_reviews": open_reviews}}


# --- District / state ----------------------------------------------------------------------
def region_view(db: Session, principal: Principal, scope: StateScope, *, now: datetime | None = None) -> dict:
    now = now or utcnow()
    ids = scoped_worker_ids(principal, scope)
    by_status = db.execute(scope.apply(sa.select(Claim.status, sa.func.count()), Claim)
                           .where(Claim.worker_id.in_(ids)).group_by(Claim.status)).all()
    open_conditions = (Claim.status.notin_(_TERMINAL), Claim.paid_amount_paise == 0)
    pending = db.execute(
        scope.apply(sa.select(Worker.district_code, sa.func.count(), sa.func.sum(_amount_expr()),
                              sa.func.count(sa.case((_amount_expr().is_(None), 1))))
                    .join(Worker, Worker.id == Claim.worker_id), Claim)
        .where(Claim.worker_id.in_(ids), *open_conditions).group_by(Worker.district_code)
        .order_by(Worker.district_code)).all()
    delayed = db.execute(
        scope.apply(sa.select(Claim.status, sa.func.count(), sa.func.min(Claim.status_changed_at)), Claim)
        .where(Claim.worker_id.in_(ids), *open_conditions, Claim.status_changed_at < now - DELAY_AFTER)
        .group_by(Claim.status)).all()
    bank = _staged_events(db, principal, scope, {10})
    failed_by: dict[tuple, int] = defaultdict(int)
    for event, hit, worker in bank:
        if hit.outcome in NEGATIVE:
            failed_by[(worker.district_code if worker else None, hit.outcome, _origin(event))] += 1
    partial = db.execute(
        scope.apply(sa.select(Worker.district_code, sa.func.count(),
                              sa.func.sum(PaymentReconciliationRecord.expected_amount_paise
                                          - PaymentReconciliationRecord.observed_amount_paise))
                    .join(Worker, Worker.id == PaymentReconciliationRecord.worker_id), PaymentReconciliationRecord)
        .where(PaymentReconciliationRecord.worker_id.in_(ids),
               PaymentReconciliationRecord.status == "amount_mismatch",
               PaymentReconciliationRecord.observed_amount_paise < PaymentReconciliationRecord.expected_amount_paise)
        .group_by(Worker.district_code)).all()
    connectors = []
    for connector in db.scalars(scope.apply(sa.select(IntegrationConnector), IntegrationConnector)
                                .order_by(IntegrationConnector.connector_code)):
        fresh = freshness(db, StateScope.for_state(connector.state_code), connector, now=now)
        connectors.append({"state_code": connector.state_code, "connector_code": connector.connector_code,
                           "mode": connector.mode, "status": connector.status,
                           "is_synthetic": connector.mode == "mock", "freshness": fresh.state,
                           "last_success_at": iso(fresh.last_success_at), "note": fresh.note})
    newest = db.execute(
        scope.apply(sa.select(PaymentEventLedger.external_system, PaymentEventLedger.is_synthetic,
                              sa.func.max(PaymentEventLedger.received_at), sa.func.count()), PaymentEventLedger)
        .group_by(PaymentEventLedger.external_system, PaymentEventLedger.is_synthetic)
        .order_by(PaymentEventLedger.external_system)).all()
    every = _staged_events(db, principal, scope, set(range(1, 12)))
    stage_counts = {n: _split([row for row in every if row[1].number == n]) for n in range(1, 12)}
    return {**_meta("region", principal, scope, now),
            "payment_pipeline_health": {
                "claims_by_status": {s: n for s, n in by_status},
                "events_by_stage": stage_counts},
            "district_wise_pending_amounts": [
                {"district_code": d, "claims": n, "amount_rupees": rupees(total) if total is not None else None,
                 "claims_with_unknown_amount": unknown,
                 "basis": "approved, else verified, else submitted, else calculated; unconfirmed claims only"}
                for d, n, total, unknown in pending],
            "processing_delays": {"delayed_after_days": DELAY_AFTER.days,
                                  "by_status": [{"status": s, "claims": n, "oldest_change": iso(oldest)}
                                                for s, n, oldest in delayed]},
            "failed_payment_patterns": [{"district_code": d, "outcome": o, "origin": origin, "events": n}
                                        for (d, o, origin), n in sorted(failed_by.items(), key=str)],
            "partial_payment_patterns": [{"district_code": d, "partial_payments": n, "shortfall_rupees": rupees(s)}
                                         for d, n, s in partial],
            "connector_health": connectors,
            "data_freshness": [{"source_system": s, "origin": "synthetic" if syn else "real",
                                "newest_record_received_at": iso(t), "records": n} for s, syn, t, n in newest]}


VIEWS = {"anm": anm_view, "bcpm": bcpm_view, "moic": moic_view, "bam": bam_view, "region": region_view}
