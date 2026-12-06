"""Claim workflow endpoints. Bearer token; every route needs one claims permission.

None of these routes pays, confirms a payment, or touches the payment ledger. The BAM route
records that the financial record was processed and nothing more."""

import uuid
from datetime import date
from typing import Annotated, Callable, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..audit import record_audit
from ..auth.dependencies import require_permission
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..config import Settings, get_settings
from ..db.engine import session_scope
from ..db.enums import AuditOutcome, Role
from ..db.models import Claim, Worker
from ..government_integration.dashboards.worker_access import worker_for_principal
from ..government_integration.dashboards.worker_view import parse_period
from . import service
from .service import STAGES, ClaimError

router = APIRouter(prefix="/api/v1/claims", tags=["claims"])


class ActivityIn(BaseModel):
    asha_id: str | None = Field(default=None, max_length=64)  # officers only; an ASHA is herself
    activity_type: str = Field(max_length=32)
    activity_date: date
    quantity: int = Field(default=1, ge=1, le=50_000)
    beneficiary_ref: str | None = Field(default=None, max_length=120)
    external_ref: str | None = Field(default=None, max_length=160)


class BuildIn(BaseModel):
    asha_id: str | None = Field(default=None, max_length=64)
    period: str = Field(max_length=7)


class DecisionIn(BaseModel):
    decision: Literal["advance", "reject", "return"]
    reason: str | None = Field(default=None, max_length=255)
    remarks: str | None = Field(default=None, max_length=2000)
    amount_rupees: int | None = Field(default=None, ge=0, le=10_000_000)  # lowers the amount; whole rupees
    expected_version: int | None = Field(default=None, ge=1)


class ResubmitIn(BaseModel):
    remarks: str | None = Field(default=None, max_length=2000)


def _run(settings: Settings, principal: Principal, action: str, work: Callable[[Session], dict]) -> dict:
    """Run `work` in one transaction. A refusal is rolled back, audited as DENIED, then raised."""
    refusal: ClaimError | None = None
    with session_scope(settings) as db:
        try:
            result = work(db)
        except ClaimError as error:
            db.rollback()
            record_audit(db, action=f"claims.refused.{action}", outcome=AuditOutcome.DENIED, principal=principal,
                         detail={"code": error.code})
            refusal = error
    if refusal is not None:
        raise HTTPException(refusal.status_code, detail={"code": refusal.code, "message": refusal.message})
    return result


def _worker(db: Session, principal: Principal, asha_id: str | None) -> Worker:
    if principal.role is Role.ASHA:
        worker = worker_for_principal(db, principal)
    else:
        rows = list(db.scalars(sa.select(Worker).where(
            sa.func.upper(Worker.asha_id) == (asha_id or "").strip().upper(),
            Worker.state_code == (principal.state_code or "").upper()).limit(2)))
        worker = rows[0] if len(rows) == 1 else None
    if worker is None:
        raise ClaimError("worker_not_found", "that worker is not in your records", 404)
    return worker


def _claim(db: Session, claim_id: uuid.UUID) -> Claim:
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise ClaimError("claim_not_found", "that claim is not in your records", 404)
    return claim


@router.post("/activities", status_code=201)
async def record_activity(
    body: ActivityIn,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLAIMS_RECORD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    def work(db: Session) -> dict:
        result = service.record_activity(
            db, principal, _worker(db, principal, body.asha_id), activity_type=body.activity_type,
            activity_date=body.activity_date, beneficiary_ref=body.beneficiary_ref,
            external_ref=body.external_ref, quantity=body.quantity)
        return {"activity_id": str(result.activity.id), "created": result.created,
                "already_recorded": result.duplicate_of_existing or not result.created,
                "period": f"{result.activity.period_year}-{result.activity.period_month:02d}",
                "verification_status": result.activity.verification_status}
    return await run_in_threadpool(_run, settings, principal, "record_activity", work)


@router.post("/build")
async def build_claim(
    body: BuildIn,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLAIMS_RECORD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    period = parse_period(body.period)
    if period is None:
        raise HTTPException(422, detail="period must look like 2026-03")

    def work(db: Session) -> dict:
        result = service.build_claim(db, principal, _worker(db, principal, body.asha_id), *period)
        return {"created": result.created, "changed": result.changed, "added_items": result.added_items,
                "cancelled_items": result.cancelled_items, "skipped": result.skipped,
                "claim": service.claim_view(db, result.claim) if result.claim else None}
    return await run_in_threadpool(_run, settings, principal, "build", work)


def _stage_route(key: str) -> None:
    stage = STAGES[key]

    @router.post(f"/{{claim_id}}/{key}", name=f"claim_{key}_decision")
    async def decide(
        claim_id: uuid.UUID, body: DecisionIn,
        principal: Annotated[Principal, Depends(require_permission(stage.permission))],
        settings: Annotated[Settings, Depends(get_settings)],
    ) -> dict:
        def work(db: Session) -> dict:
            claim = _claim(db, claim_id)
            service.transition(
                db, principal, claim, key, body.decision, reason=body.reason, remarks=body.remarks,
                amount_paise=None if body.amount_rupees is None else body.amount_rupees * 100,
                expected_version=body.expected_version)
            return service.claim_view(db, claim)
        return await run_in_threadpool(_run, settings, principal, key, work)


for _key in STAGES:
    _stage_route(_key)


@router.post("/{claim_id}/resubmit")
async def resubmit_claim(
    claim_id: uuid.UUID, body: ResubmitIn,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLAIMS_RECORD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    def work(db: Session) -> dict:
        claim = _claim(db, claim_id)
        service.resubmit(db, principal, claim, remarks=body.remarks)
        return service.claim_view(db, claim)
    return await run_in_threadpool(_run, settings, principal, "resubmit", work)
