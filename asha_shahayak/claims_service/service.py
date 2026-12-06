"""Claim workflow inside this platform: record work, build a claim, move it ANM -> BCPM -> MOIC -> BAM.

What this module never does: create a payment, set `paid_amount_paise`, write a ledger event,
or move a claim into a FAMS, PFMS or bank status. The last step (BAM) only records that the
financial record was processed. Whether money reached the bank is known only from an attested
import or a live official connector (see government_integration.ledger), and the claim view
below says so explicitly.

Every refusal is raised before anything is written, so a refused call leaves no partial rows.
Every accepted step writes its history rows and one audit event in the caller's transaction;
the caller commits.

API for later features (WhatsApp statement, officer notices, delay analysis):
`record_activity`, `build_claim`, `transition`, `claim_view`, `STAGES`, `WAITING_FOR`.
"""

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from ..audit import record_audit
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..db.enums import (
    ActivitySource, ActivityType, ApprovalDecision, AuditOutcome, ClaimSource, ClaimStatus,
    ConfigStatus, RateSource, RateType, Role, VerificationDecision, VerificationType,
)
from ..db.models import (
    Activity, ActivityHeadMapping, ApprovalHistory, AuditEvent, Claim, ClaimItem, IncentiveHead,
    RateCardVersion, VerificationRecord, Worker,
)
from ..government_integration.access import StateScope
from ..government_integration.dashboards.common import ScopeError, rupees, worker_filters
from ..government_integration.dashboards.worker_access import worker_for_principal


class ClaimError(Exception):
    """A refused request. `code` is stable for callers; `message` is for people."""

    def __init__(self, code: str, message: str, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


# --- the officer chain -----------------------------------------------------------------------
@dataclass(frozen=True)
class Stage:
    key: str  # "anm", "bcpm", "moic", "bam"
    number: int  # stage number in tracking/stages.py (3 to 6)
    role: Role
    permission: Permission
    from_status: ClaimStatus
    to_status: ClaimStatus
    workflow_stage: str
    amount_field: str | None  # claim column this step fixes (never above the previous amount)


STAGES: dict[str, Stage] = {
    s.key: s for s in (
        Stage("anm", 3, Role.ANM, Permission.CLAIMS_VERIFY, ClaimStatus.ANM_VERIFICATION_PENDING,
              ClaimStatus.ANM_VERIFIED, "anm_verification", "verified_amount_paise"),
        Stage("bcpm", 4, Role.BCPM, Permission.CLAIMS_ENTER, ClaimStatus.ANM_VERIFIED,
              ClaimStatus.BCPM_VERIFIED, "bcpm_entry", "eligible_amount_paise"),
        Stage("moic", 5, Role.MOIC, Permission.CLAIMS_APPROVE, ClaimStatus.BCPM_VERIFIED,
              ClaimStatus.MOIC_APPROVED, "moic_approval", "approved_amount_paise"),
        Stage("bam", 6, Role.BAM, Permission.CLAIMS_PROCESS, ClaimStatus.MOIC_APPROVED,
              ClaimStatus.BAM_PROCESSING_PENDING, "bam_processing", None),
    )
}
_STAGE_BY_FROM = {s.from_status.value: s for s in STAGES.values()}

#: Who must act next, by claim status. A status that no internal officer acts on maps to None.
WAITING_FOR: dict[str, Role | None] = {
    ClaimStatus.CLAIM_CREATED.value: Role.ASHA,
    ClaimStatus.RETURNED_FOR_CORRECTION.value: Role.ASHA,
    ClaimStatus.ANM_VERIFICATION_PENDING.value: Role.ANM,
    ClaimStatus.ANM_VERIFIED.value: Role.BCPM,
    ClaimStatus.BCPM_VERIFIED.value: Role.MOIC,
    ClaimStatus.MOIC_APPROVED.value: Role.BAM,
}
_EDITABLE = frozenset({
    ClaimStatus.CLAIM_CREATED.value, ClaimStatus.ANM_VERIFICATION_PENDING.value,
    ClaimStatus.RETURNED_FOR_CORRECTION.value,
})
#: The number of the last internal stage a claim has completed (0 = none). Stages 7 to 11 are
#: external and are known only from the ledger.
_COMPLETED_STAGE = {
    ClaimStatus.ANM_VERIFIED.value: 3, ClaimStatus.BCPM_VERIFIED.value: 4,
    ClaimStatus.MOIC_APPROVED.value: 5, ClaimStatus.BAM_PROCESSING_PENDING.value: 6,
}

ADVANCE, REJECT, RETURN = "advance", "reject", "return"
_DECISIONS = {ADVANCE, REJECT, RETURN}


# --- who may reach which worker --------------------------------------------------------------
def _require_named(principal: Principal) -> None:
    if principal.auth_method == "whatsapp-intake":
        if (
            principal.user_id is None
            and principal.role is Role.ASHA
            and principal.permissions == frozenset({Permission.CLAIMS_RECORD})
            and principal.asha_id
        ):
            return
        raise ClaimError("forbidden", "invalid WhatsApp intake principal", 403)
    if principal.user_id is None:
        raise ClaimError("named_account_required", "this action needs a named officer account", 403)


def _reaches_worker(db: Session, principal: Principal, worker: Worker) -> bool:
    """ASHA: only herself. Officers: a worker inside their state and assignment (fails closed)."""
    if principal.role is Role.ASHA:
        own = worker_for_principal(db, principal)
        return own is not None and own.id == worker.id
    scope = StateScope.for_principal(principal)
    if not scope.allows(worker.state_code):
        return False
    try:
        conditions = worker_filters(principal, scope)
    except ScopeError:
        return False
    return db.scalar(sa.select(Worker.id).where(Worker.id == worker.id, *conditions)) is not None


def _require_reach(db: Session, principal: Principal, worker: Worker) -> None:
    if not worker.is_active or not _reaches_worker(db, principal, worker):
        # One message for "does not exist" and "not yours": do not reveal other blocks' workers.
        raise ClaimError("worker_not_found", "that worker is not in your records", 404)


def _require_record_rights(principal: Principal) -> None:
    if principal.role not in (Role.ASHA, Role.BCPM) or not principal.has(Permission.CLAIMS_RECORD):
        raise ClaimError("forbidden", "your role cannot record work or build claims", 403)
    _require_named(principal)


# --- recording work --------------------------------------------------------------------------
@dataclass
class ActivityResult:
    activity: Activity
    created: bool
    duplicate_of_existing: bool = False


def activity_dedup_key(worker_id: uuid.UUID, activity_type: str, activity_date: date | None,
                       beneficiary_ref: str | None, *, period_year: int | None = None,
                       period_month: int | None = None) -> str:
    on = activity_date.isoformat() if activity_date is not None else f"{period_year}-{period_month}"
    raw = f"{worker_id}|{activity_type}|{on}|{(beneficiary_ref or '').strip().lower()}"
    return hashlib.sha256(raw.encode()).hexdigest()


def record_activity(
    db: Session, principal: Principal, worker: Worker, *, activity_type: str,
    activity_date: date | None,
    beneficiary_ref: str | None = None, external_ref: str | None = None,
    evidence_ref: str | None = None, quantity: int = 1,
    period_year: int | None = None, period_month: int | None = None,
) -> ActivityResult:
    """Record one piece of work as UNVERIFIED evidence. It is not payable until a claim is built
    from it and officers verify the claim. Recording the same work again returns the first row."""
    _require_record_rights(principal)
    _require_reach(db, principal, worker)
    try:
        kind = ActivityType(activity_type)
    except ValueError as error:
        raise ClaimError("invalid_activity_type", "unknown activity type", 422) from error
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 50_000:
        raise ClaimError("invalid_quantity", "quantity must be a positive whole number", 422)
    if activity_date is None:
        if (
            principal.auth_method != "whatsapp-intake"
            or period_year is None
            or period_month is None
            or not 1 <= period_month <= 12
            or not 2000 <= period_year <= 2100
        ):
            raise ClaimError("invalid_period_summary", "monthly summary period is invalid", 422)
        if (period_year, period_month) > (
            datetime.now(timezone.utc).year,
            datetime.now(timezone.utc).month,
        ):
            raise ClaimError("future_activity", "work cannot be recorded for a future period", 422)
    else:
        if activity_date > datetime.now(timezone.utc).date():
            raise ClaimError("future_activity", "work cannot be recorded for a future date", 422)
        if not 2000 <= activity_date.year <= 2100:
            raise ClaimError("invalid_date", "activity date is out of range", 422)
        period_year, period_month = activity_date.year, activity_date.month

    source = ActivitySource.MANUAL_ENTRY.value
    if external_ref:
        same_ref = db.scalar(sa.select(Activity).where(
            Activity.source_system == source, Activity.external_ref == external_ref))
        if same_ref is not None:
            if same_ref.worker_id != worker.id:
                raise ClaimError("external_ref_conflict", "that reference belongs to other work", 409)
            return ActivityResult(same_ref, created=False)
    key = activity_dedup_key(
        worker.id, kind.value, activity_date, beneficiary_ref,
        period_year=period_year, period_month=period_month,
    )
    canonical = db.scalar(sa.select(Activity).where(
        Activity.dedup_key == key, Activity.duplicate_of_id.is_(None)))
    if canonical is not None:
        return ActivityResult(canonical, created=False, duplicate_of_existing=True)

    activity = Activity(
        worker_id=worker.id, activity_type=kind.value, activity_date=activity_date,
        period_year=period_year, period_month=period_month,
        quantity=quantity,
        beneficiary_ref=beneficiary_ref, source_system=source, external_ref=external_ref,
        dedup_key=key, evidence_ref=evidence_ref,
    )
    db.add(activity)
    db.flush()
    record_audit(db, action="claims.activity_recorded", principal=principal,
                 resource_type="activity", resource_id=str(activity.id),
                 detail={"activity_type": kind.value, "period": f"{activity.period_year}-{activity.period_month:02d}",
                         "quantity": quantity})
    return ActivityResult(activity, created=True)


# --- building a claim ------------------------------------------------------------------------
@dataclass
class BuildResult:
    claim: Claim | None
    created: bool = False
    changed: bool = False
    added_items: int = 0
    cancelled_items: int = 0
    skipped: list[dict] = field(default_factory=list)


def _active_mapping(db: Session, worker: Worker, activity: Activity):
    """(mapping, head) rows approved and in force on the activity date."""
    if activity.activity_date is None:
        from calendar import monthrange
        from datetime import date

        period_start = date(activity.period_year, activity.period_month, 1)
        period_end = date(
            activity.period_year,
            activity.period_month,
            monthrange(activity.period_year, activity.period_month)[1],
        )
    else:
        period_start = period_end = activity.activity_date
    return db.execute(
        sa.select(ActivityHeadMapping, IncentiveHead)
        .join(IncentiveHead, IncentiveHead.id == ActivityHeadMapping.incentive_head_id)
        .where(
            ActivityHeadMapping.activity_type == activity.activity_type,
            ActivityHeadMapping.status == ConfigStatus.ACTIVE.value,
            ActivityHeadMapping.effective_from <= period_start,
            sa.or_(
                ActivityHeadMapping.effective_to.is_(None),
                ActivityHeadMapping.effective_to >= period_end,
            ),
            IncentiveHead.is_active.is_(True),
            IncentiveHead.state_code.in_([worker.state_code, "ALL"]),
        ).order_by(IncentiveHead.code)
    ).all()


def _active_rate(
    db: Session, head_id: uuid.UUID, period_start: date, period_end: date | None = None
) -> RateCardVersion | None:
    period_end = period_end or period_start
    return db.scalar(
        sa.select(RateCardVersion).where(
            RateCardVersion.incentive_head_id == head_id,
            RateCardVersion.status == ConfigStatus.ACTIVE.value,
            RateCardVersion.effective_from <= period_start,
            sa.or_(
                RateCardVersion.effective_to.is_(None),
                RateCardVersion.effective_to >= period_end,
            ),
        ).order_by(RateCardVersion.version_no.desc()).limit(1))


def _item_for(claim: Claim, activity: Activity | None, head: IncentiveHead, rate: RateCardVersion,
              mapping: ActivityHeadMapping, on: date, flat_activity_count: int | None = None) -> ClaimItem:
    official = rate.source_type == RateSource.OFFICIAL.value
    quantity = 1 if flat_activity_count is not None or activity is None else activity.quantity
    evidence = {
        "formula": "rate x quantity" if flat_activity_count is None else "flat monthly rate",
        "rate_paise": rate.rate_amount_paise, "rate_type": rate.rate_type,
        "rate_card_version_id": str(rate.id), "rate_version_no": rate.version_no,
        "rate_source": rate.source_type, "rate_source_ref": rate.source_ref,
        "mapping_authority_ref": mapping.authority_ref, "head_code": head.code,
        "rate_is_official": official,
        "quantity": quantity,
    }
    if activity is not None and activity.activity_date is None:
        evidence["reporting_period"] = f"{activity.period_year}-{activity.period_month:02d}"
    else:
        evidence["activity_date"] = on.isoformat()
    if flat_activity_count is not None:
        evidence["activities_in_month"] = flat_activity_count
    return ClaimItem(
        claim_id=claim.id, activity_id=activity.id if activity else None,
        incentive_head_id=head.id, rate_card_version_id=rate.id, quantity=quantity,
        unit_rate_paise=rate.rate_amount_paise,
        calculated_amount_paise=rate.rate_amount_paise * quantity,
        is_official_rate=official, calculation_evidence=evidence,
    )


def _retotal(db: Session, claim: Claim) -> None:
    total = db.scalar(sa.select(sa.func.coalesce(sa.func.sum(ClaimItem.calculated_amount_paise), 0))
                      .where(ClaimItem.claim_id == claim.id, ClaimItem.status == "active"))
    claim.calculated_amount_paise = int(total)
    claim.submitted_amount_paise = int(total)


def build_claim(db: Session, principal: Principal, worker: Worker, year: int, month: int,
                *, now: datetime | None = None) -> BuildResult:
    """Create (or refresh) the one claim of a worker for a month from her recorded work.

    Only activities with an approved head mapping and an active rate become items; the rest are
    listed in `skipped` with the reason and are never guessed at. SAMPLE_ONLY rates produce
    items flagged `is_official_rate = False`. A claim past the ASHA's hands is not touched.
    """
    _require_record_rights(principal)
    _require_reach(db, principal, worker)
    if not 1 <= month <= 12 or not 2000 <= year <= 2100:
        raise ClaimError("invalid_period", "period must be a real month", 422)
    now = now or datetime.now(timezone.utc)

    claim = db.scalar(sa.select(Claim).where(
        Claim.worker_id == worker.id, Claim.period_year == year, Claim.period_month == month))
    if claim is not None and claim.status not in _EDITABLE:
        return BuildResult(claim, skipped=[{"reason": "claim_already_in_review"}])

    activities = list(db.scalars(sa.select(Activity).where(
        Activity.worker_id == worker.id, Activity.period_year == year, Activity.period_month == month,
        Activity.duplicate_of_id.is_(None), Activity.verification_status != "rejected",
    ).order_by(Activity.activity_date, Activity.created_at)))

    held = {}
    if claim is not None:
        for item in db.scalars(sa.select(ClaimItem).where(ClaimItem.claim_id == claim.id,
                                                          ClaimItem.status == "active")):
            held[(item.activity_id, item.incentive_head_id)] = item
    taken = {(a, h) for a, h in db.execute(sa.select(ClaimItem.activity_id, ClaimItem.incentive_head_id).where(
        ClaimItem.status == "active", ClaimItem.activity_id.is_not(None),
        ClaimItem.activity_id.in_([a.id for a in activities] or [uuid.uuid4()]),
    )).all()} - set(held)

    planned: list[tuple] = []  # (activity|None, head, rate, mapping, on, flat_count)
    skipped: list[dict] = []
    flat_heads: dict[uuid.UUID, list] = {}
    for activity in activities:
        mappings = _active_mapping(db, worker, activity)
        if not mappings:
            skipped.append({"activity_id": str(activity.id), "reason": "no_approved_head_mapping"})
            continue
        for mapping, head in mappings:
            if activity.activity_date is None:
                from calendar import monthrange
                from datetime import date

                on = date(activity.period_year, activity.period_month, 1)
                period_end = date(
                    activity.period_year,
                    activity.period_month,
                    monthrange(activity.period_year, activity.period_month)[1],
                )
            else:
                on = period_end = activity.activity_date
            rate = _active_rate(db, head.id, on, period_end)
            if rate is None:
                skipped.append({"activity_id": str(activity.id), "reason": "no_active_rate"})
            elif (activity.id, head.id) in taken:
                skipped.append({"activity_id": str(activity.id), "reason": "already_in_another_claim"})
            elif rate.rate_type == RateType.FLAT_MONTHLY.value:
                flat_heads.setdefault(head.id, []).append((activity, head, rate, mapping))
            elif (activity.id, head.id) not in held:
                planned.append((activity, head, rate, mapping, on, None))
    held_flat = {k[1] for k in held if k[0] is None}
    for head_id, rows in flat_heads.items():
        if head_id not in held_flat:
            activity, head, rate, mapping = rows[0]
            planned.append((None, head, rate, mapping, activity.activity_date or on, len(rows)))

    # Items whose work was rejected since the last build no longer count.
    stale = [item for (act_id, _), item in held.items() if act_id is not None and act_id not in
             {a.id for a in activities}]

    if claim is None and not planned:
        return BuildResult(None, skipped=skipped or [{"reason": "no_recorded_work"}])
    created = claim is None
    if created:
        claim = Claim(
            claim_number=f"CLM-{worker.state_code}-{year}{month:02d}-{uuid.uuid4().hex[:8].upper()}",
            worker_id=worker.id, state_code=worker.state_code, period_year=year, period_month=month,
            claim_source=(ClaimSource.ASHA_SUBMITTED if principal.role is Role.ASHA
                          else ClaimSource.SYSTEM_GENERATED).value,
            status=ClaimStatus.ANM_VERIFICATION_PENDING.value, submitted_at=now, status_changed_at=now,
            idempotency_key=f"build:{worker.id}:{year}-{month:02d}",
        )
        db.add(claim)
        db.flush()
    for activity, head, rate, mapping, on, flat_count in planned:
        db.add(_item_for(claim, activity, head, rate, mapping, on, flat_count))
    for item in stale:
        item.status = "cancelled"
    db.flush()
    changed = created or bool(planned) or bool(stale)
    if changed:
        _retotal(db, claim)
        record_audit(db, action="claims.claim_built", principal=principal, resource_type="claim",
                     resource_id=str(claim.id),
                     detail={"claim_number": claim.claim_number, "added": len(planned),
                             "cancelled": len(stale), "created": created})
        db.flush()
    return BuildResult(claim, created=created, changed=changed, added_items=len(planned),
                       cancelled_items=len(stale), skipped=skipped)


# --- moving a claim --------------------------------------------------------------------------
@dataclass
class TransitionResult:
    claim: Claim
    previous_status: str
    new_status: str
    decision: str


def _history_row(db: Session, principal: Principal, claim: Claim, stage_name: str, decision: ApprovalDecision,
                 previous: str, new: str, audit_id: uuid.UUID, reason: str | None, remarks: str | None) -> None:
    db.add(ApprovalHistory(
        claim_id=claim.id, workflow_stage=stage_name, approver_user_id=principal.user_id,
        approver_role=principal.role.value, decision=decision.value, previous_status=previous,
        new_status=new, reason=reason, remarks=remarks, audit_event_id=audit_id))


def _clean_text(value: str | None, limit: int) -> str | None:
    value = (value or "").strip()
    return value[:limit] if value else None


def _made_claim(db: Session, principal: Principal, claim: Claim) -> bool:
    """Did this account build the claim, or record any activity that one of its items rests on?"""
    mine = [AuditEvent.actor_user_id == principal.user_id]
    built = db.scalar(sa.select(sa.func.count()).select_from(AuditEvent).where(
        *mine, AuditEvent.action == "claims.claim_built", AuditEvent.resource_id == str(claim.id)))
    if built:
        return True
    activity_ids = [str(i) for i in db.scalars(sa.select(ClaimItem.activity_id).where(
        ClaimItem.claim_id == claim.id, ClaimItem.activity_id.is_not(None)))]
    if not activity_ids:
        return False
    return bool(db.scalar(sa.select(sa.func.count()).select_from(AuditEvent).where(
        *mine, AuditEvent.action == "claims.activity_recorded", AuditEvent.resource_id.in_(activity_ids))))


def transition(
    db: Session, principal: Principal, claim: Claim, stage_key: str, decision: str, *,
    reason: str | None = None, remarks: str | None = None, amount_paise: int | None = None,
    expected_version: int | None = None,
) -> TransitionResult:
    """One officer decision on one stage. `advance` moves the claim to the stage's completed
    status; `reject` ends it; `return` sends it back to the ASHA. Reject and return need a reason."""
    stage = STAGES.get(stage_key)
    if stage is None or decision not in _DECISIONS:
        raise ClaimError("invalid_request", "unknown stage or decision", 422)
    if principal.role is not stage.role or not principal.has(stage.permission):
        raise ClaimError("forbidden", f"only the {stage.role.value.upper()} can act at this stage", 403)
    _require_named(principal)
    worker = db.get(Worker, claim.worker_id)
    if worker is None or not _reaches_worker(db, principal, worker):
        raise ClaimError("claim_not_found", "that claim is not in your records", 404)
    if expected_version is not None and expected_version != claim.version:
        raise ClaimError("stale_version", "the claim changed; reload it and try again", 409)
    if claim.status != stage.from_status.value:
        raise ClaimError("wrong_order", f"this claim is not waiting for the {stage.role.value.upper()}", 409)
    reason = _clean_text(reason, 255)
    if decision != ADVANCE and not reason:
        raise ClaimError("reason_required", "a reason is required to reject or return a claim", 422)
    # Maker-checker: nobody decides two stages of the same claim, and nobody who recorded its
    # work or built it decides any stage of it.
    earlier = db.scalar(sa.select(sa.func.count()).select_from(ApprovalHistory).where(
        ApprovalHistory.claim_id == claim.id, ApprovalHistory.approver_user_id == principal.user_id,
        ApprovalHistory.workflow_stage != stage.workflow_stage))
    if earlier:
        raise ClaimError("same_person", "the same person cannot decide two stages of one claim", 403)
    if _made_claim(db, principal, claim):
        raise ClaimError("same_person", "the person who recorded or built a claim cannot decide it", 403)

    previous = claim.status
    if decision == ADVANCE:
        new_status, approval = stage.to_status, ApprovalDecision.APPROVE
        if stage.amount_field:
            ceiling = {"anm": claim.calculated_amount_paise, "bcpm": claim.verified_amount_paise,
                       "moic": claim.eligible_amount_paise}[stage.key]
            if ceiling is None:
                raise ClaimError("amount_unknown", "the claim has no amount to carry forward", 409)
            amount = ceiling if amount_paise is None else amount_paise
            if amount < 0 or amount > ceiling:
                raise ClaimError("amount_above_previous", "an amount can be lowered at a stage, never raised", 422)
            if amount < ceiling and not reason:
                raise ClaimError("reason_required", "a reason is required to lower the amount", 422)
    elif decision == REJECT:
        new_status, approval = ClaimStatus.REJECTED, ApprovalDecision.REJECT
    else:
        new_status, approval = ClaimStatus.RETURNED_FOR_CORRECTION, ApprovalDecision.RETURN_FOR_CORRECTION

    audit = record_audit(
        db, action=f"claims.{stage.key}.{decision}", principal=principal, resource_type="claim",
        resource_id=str(claim.id),
        detail={"claim_number": claim.claim_number, "from": previous, "to": new_status.value,
                "reason": reason})
    if decision == ADVANCE and stage.amount_field:
        setattr(claim, stage.amount_field, amount)
    claim.status = new_status.value
    claim.status_changed_at = datetime.now(timezone.utc)
    _history_row(db, principal, claim, stage.workflow_stage, approval, previous, new_status.value,
                 audit.id, reason, _clean_text(remarks, 2000))
    if stage.key == "anm":
        db.add(VerificationRecord(
            claim_id=claim.id, verifier_user_id=principal.user_id, verifier_role=principal.role.value,
            verification_type=VerificationType.VOUCHER.value,
            decision={ADVANCE: VerificationDecision.VERIFIED, REJECT: VerificationDecision.REJECTED,
                      RETURN: VerificationDecision.RETURNED}[decision].value,
            verified_amount_paise=claim.verified_amount_paise if decision == ADVANCE else None,
            remarks=reason or _clean_text(remarks, 2000), audit_event_id=audit.id))
    try:
        db.flush()
    except StaleDataError as error:
        raise ClaimError("stale_version", "someone else changed this claim at the same time", 409) from error
    from ..claims_intake.notifications import queue_status_notice

    queue_status_notice(db, claim)
    return TransitionResult(claim, previous, new_status.value, decision)


def resubmit(db: Session, principal: Principal, claim: Claim, *, remarks: str | None = None) -> TransitionResult:
    """The ASHA (or her BCPM) sends a returned claim back to the ANM after correcting it."""
    _require_record_rights(principal)
    worker = db.get(Worker, claim.worker_id)
    if worker is None:
        raise ClaimError("claim_not_found", "that claim is not in your records", 404)
    _require_reach(db, principal, worker)
    if claim.status != ClaimStatus.RETURNED_FOR_CORRECTION.value:
        raise ClaimError("wrong_order", "only a returned claim can be sent again", 409)
    previous = claim.status
    audit = record_audit(db, action="claims.resubmit", principal=principal, resource_type="claim",
                         resource_id=str(claim.id), detail={"claim_number": claim.claim_number})
    claim.status = ClaimStatus.ANM_VERIFICATION_PENDING.value
    claim.status_changed_at = datetime.now(timezone.utc)
    _history_row(db, principal, claim, "resubmission", ApprovalDecision.RESUBMIT, previous, claim.status,
                 audit.id, None, _clean_text(remarks, 2000))
    try:
        db.flush()
    except StaleDataError as error:
        raise ClaimError("stale_version", "someone else changed this claim at the same time", 409) from error
    from ..claims_intake.notifications import queue_status_notice

    queue_status_notice(db, claim)
    return TransitionResult(claim, previous, claim.status, "resubmit")


# --- reading a claim -------------------------------------------------------------------------
def claim_view(db: Session, claim: Claim) -> dict:
    """A claim as other features should read it. Internal workflow only: `payment.confirmed` is
    always False here, because only the ledger can say money was paid. Amounts are rupees text;
    a null amount is "not determined", not zero."""
    items = list(db.scalars(sa.select(ClaimItem).where(ClaimItem.claim_id == claim.id,
                                                        ClaimItem.status == "active")))
    official = [i.is_official_rate for i in items]
    basis = "unknown" if not items else "official" if all(official) else "sample_only" if not any(official) else "mixed"
    history = list(db.scalars(sa.select(ApprovalHistory).where(ApprovalHistory.claim_id == claim.id)
                              .order_by(ApprovalHistory.created_at, ApprovalHistory.id)))
    waiting = WAITING_FOR.get(claim.status)
    return {
        "claim_id": str(claim.id), "claim_number": claim.claim_number,
        "period": f"{claim.period_year}-{claim.period_month:02d}", "status": claim.status,
        "version": claim.version, "waiting_for_role": waiting.value if waiting else None,
        "completed_internal_stage": _COMPLETED_STAGE.get(claim.status, 2 if claim.status in (
            ClaimStatus.ANM_VERIFICATION_PENDING.value, ClaimStatus.RETURNED_FOR_CORRECTION.value) else 0),
        "status_changed_at": claim.status_changed_at.isoformat() if claim.status_changed_at else None,
        "amounts": {"calculated": rupees(claim.calculated_amount_paise), "verified": rupees(claim.verified_amount_paise),
                    "eligible": rupees(claim.eligible_amount_paise), "approved": rupees(claim.approved_amount_paise)},
        "amount_basis": basis,
        "amount_is_official": basis == "official",
        "item_count": len(items),
        "payment": {"confirmed": False, "paid_amount": rupees(claim.paid_amount_paise),
                    "note": "Approval inside the platform is not a payment. Payment is known only from the payment ledger."},
        "history": [{"stage": h.workflow_stage, "decision": h.decision, "role": h.approver_role,
                     "from": h.previous_status, "to": h.new_status, "reason": h.reason,
                     "at": h.created_at.isoformat() if h.created_at else None} for h in history],
    }
