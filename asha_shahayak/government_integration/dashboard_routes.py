"""Payment transparency endpoints and page: the ASHA's own view and the officer tracking views.

All reads. The only write is an ASHA raising a grievance about her own claim or payment event.
There is no endpoint here that approves, rejects, pays, or changes a claim or a ledger event.

JSON endpoints take a bearer token. The page under /dashboard/payments takes the dashboard
cookie (the cookie is only sent to /dashboard paths) and posts the grievance form with CSRF."""

import re
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
import sqlalchemy as sa

from ..auth.dependencies import authenticate_request, require_permission
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..auth.tokens import csrf_token
from ..config import Settings, get_settings
from ..dashboard import render
from ..db.engine import session_scope
from ..db.enums import ClaimStatus
from ..db.models import Claim, PhotoIntake, Worker
from ..claims_intake.store import PhotoIntakeError, PhotoIntakeStore
from ..claims_service.service import ADVANCE, REJECT, RETURN, ClaimError, transition
from .access import StateScope
from .dashboards.common import ScopeError, worker_filters
from .dashboards.grievance import GrievanceError, raise_grievance
from .dashboards.officer_views import VIEWS
from .dashboards.stuck_payments import stuck_view
from .dashboards.worker_access import worker_for_principal
from .dashboards.worker_view import build_worker_dashboard, parse_period

router = APIRouter(tags=["payment-transparency"])
_GRIEVANCE_NUMBER = re.compile(r"GRV-\d{8}-[0-9A-F]{8}")
_PROBLEMS = {"not_found": "Error: that claim or payment event was not found among your records.",
             "invalid": "Error: the grievance was not recorded. Choose a claim or event, a category, and "
                        "describe the problem in 5 to 2000 characters."}

_VIEW_PERMISSION = {"anm": Permission.TRACKING_ANM, "bcpm": Permission.TRACKING_BCPM,
                    "moic": Permission.TRACKING_MOIC, "bam": Permission.TRACKING_BAM,
                    "region": Permission.TRACKING_REGION}


#: The stuck-claims view is for these tracking roles (BCPM, MOIC, BAM, district and state). No new grant.
_STUCK_PERMISSIONS = (Permission.TRACKING_BCPM, Permission.TRACKING_MOIC, Permission.TRACKING_BAM,
                      Permission.TRACKING_REGION)


def _photo_claims(settings: Settings, principal: Principal) -> list[dict]:
    scope = StateScope.for_principal(principal)
    if not scope.all_states and not scope.state_code:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="no state is assigned to this account")
    try:
        filters = worker_filters(principal, scope)
    except ScopeError as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(error)) from error
    with session_scope(settings) as db:
        statement = (
            sa.select(Claim, PhotoIntake, Worker)
            .join(PhotoIntake, PhotoIntake.claim_id == Claim.id)
            .join(Worker, Worker.id == Claim.worker_id)
            .where(Claim.status == ClaimStatus.BCPM_VERIFIED.value, *filters)
            .order_by(Claim.submitted_at, Claim.claim_number)
        )
        statement = scope.apply(statement, Claim)
        items = []
        store = PhotoIntakeStore(settings)
        for claim, intake, worker in db.execute(statement):
            try:
                extraction = store.decrypt_extraction(intake)
                validation = store.decrypt_validation(intake) or {}
            except PhotoIntakeError:
                extraction = None
                validation = {"flags": ["encrypted_review_data_unavailable"]}
            items.append(
                {
                    "claim": claim,
                    "intake": intake,
                    "worker": worker,
                    "extraction": extraction,
                    "validation": validation,
                }
            )
        return items


def _scoped_photo_intake(db, principal: Principal, intake_id: uuid.UUID):
    scope = StateScope.for_principal(principal)
    try:
        filters = worker_filters(principal, scope)
    except ScopeError as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(error)) from error
    statement = (
        sa.select(PhotoIntake, Claim, Worker)
        .join(Claim, PhotoIntake.claim_id == Claim.id)
        .join(Worker, Worker.id == Claim.worker_id)
        .where(PhotoIntake.id == intake_id, *filters)
    )
    statement = scope.apply(statement, Claim)
    return db.execute(statement).first()


@router.get("/dashboard/photo-claims", response_class=HTMLResponse)
async def photo_claim_review_page(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
):
    principal = await authenticate_request(request, settings, allow_cookie=True)
    if principal is None:
        return RedirectResponse("/dashboard/login", status_code=303)
    if not principal.has(Permission.TRACKING_MOIC):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="permission denied")
    items = await run_in_threadpool(_photo_claims, settings, principal)
    return render(
        request,
        {
            "signed_in_as": principal.username,
            "csrf_token": csrf_token(settings, principal.session_id) if principal.session_id else "",
            "items": items,
            "can_sign_out": principal.session_id is not None,
        },
        "photo_claim_review.html",
    )


@router.get("/dashboard/photo-claims/{intake_id}/document")
async def photo_claim_document(
    intake_id: uuid.UUID,
    principal: Annotated[
        Principal, Depends(require_permission(Permission.TRACKING_MOIC, allow_cookie=True))
    ],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    with session_scope(settings) as db:
        row = _scoped_photo_intake(db, principal, intake_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="document not found")
        intake, _claim, _worker = row
        if intake.document_ciphertext is None:
            raise HTTPException(status.HTTP_410_GONE, detail="document retention period ended")
        try:
            content = PhotoIntakeStore(settings).decrypt_document(intake)
        except PhotoIntakeError as error:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="document unavailable") from error
        mime_type = intake.mime_type
    extension = {
        "application/pdf": "pdf",
        "image/jpeg": "jpg",
        "image/png": "png",
    }.get(mime_type)
    if extension is None:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="unsupported document type")
    return Response(
        content=content,
        media_type=mime_type,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'inline; filename="claim-review.{extension}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


@router.post("/dashboard/photo-claims/{claim_id}/decision")
async def decide_photo_claim(
    claim_id: uuid.UUID,
    request: Request,
    principal: Annotated[
        Principal, Depends(require_permission(Permission.CLAIMS_APPROVE, allow_cookie=True))
    ],
    settings: Annotated[Settings, Depends(get_settings)],
):
    form = await request.form()
    decision_text = form.get("decision")
    reason_value = form.get("reason")
    version_value = form.get("expected_version")
    decision = {
        "approve": ADVANCE,
        "reject": REJECT,
        "return": RETURN,
    }.get(decision_text if isinstance(decision_text, str) else "")
    reason = reason_value.strip() if isinstance(reason_value, str) else ""
    if decision is None or not reason or len(reason) > 255:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="decision and reason are required")
    try:
        expected_version = int(version_value)
    except (TypeError, ValueError) as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid claim version") from error
    if expected_version < 1:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid claim version")

    scope = StateScope.for_principal(principal)
    try:
        worker_conditions = worker_filters(principal, scope)
    except ScopeError as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(error)) from error
    with session_scope(settings) as db:
        statement = (
            sa.select(Claim)
            .join(Worker, Worker.id == Claim.worker_id)
            .where(Claim.id == claim_id, *worker_conditions)
        )
        statement = scope.apply(statement, Claim)
        claim = db.scalar(statement)
        if claim is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="claim not found")
        linked_photo = db.scalar(
            sa.select(PhotoIntake.id).where(PhotoIntake.claim_id == claim.id)
        )
        if linked_photo is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="photo claim not found")
        try:
            transition(
                db,
                principal,
                claim,
                "moic",
                decision,
                reason=reason,
                expected_version=expected_version,
            )
        except ClaimError as error:
            raise HTTPException(error.status_code, detail=error.message) from error
    return RedirectResponse("/dashboard/photo-claims", status_code=303)


def _no_worker() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, detail="no worker record is linked to this account")


def _period(text: str | None):
    if text is None:
        return None
    period = parse_period(text)
    if period is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="period must look like 2026-03")
    return period


def _worker_dashboard(settings: Settings, principal: Principal, period) -> dict:
    with session_scope(settings) as db:
        worker = worker_for_principal(db, principal)
        if worker is None:
            raise _no_worker()
        return build_worker_dashboard(db, worker, period=period)


def _officer_view(settings: Settings, principal: Principal, view: str, period=None) -> dict:
    scope = StateScope.for_principal(principal)
    if not scope.all_states and not scope.state_code:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="no state is assigned to this account")
    try:
        with session_scope(settings) as db:
            if view == "bcpm" and period is not None:
                return VIEWS[view](db, principal, scope, period=period)
            return VIEWS[view](db, principal, scope)
    except ScopeError as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(error)) from error


def _stuck_view(settings: Settings, principal: Principal) -> dict:
    scope = StateScope.for_principal(principal)
    if not scope.all_states and not scope.state_code:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="no state is assigned to this account")
    try:
        with session_scope(settings) as db:
            return stuck_view(db, principal, scope, thresholds=settings.stuck_after_days)
    except ScopeError as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(error)) from error


# --- ASHA ------------------------------------------------------------------------------------
@router.get("/api/v1/worker/dashboard")
async def worker_dashboard(
    principal: Annotated[Principal, Depends(require_permission(Permission.WORKER_PAYMENTS_VIEW))],
    settings: Annotated[Settings, Depends(get_settings)],
    period: str | None = None,
) -> dict:
    return await run_in_threadpool(_worker_dashboard, settings, principal, _period(period))


@router.get("/api/v1/worker/statement")
async def worker_statement(
    principal: Annotated[Principal, Depends(require_permission(Permission.WORKER_PAYMENTS_VIEW))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    data = await run_in_threadpool(_worker_dashboard, settings, principal, None)
    return {"asha_id": data["profile"]["asha_id"], "generated_at": data["generated_at"],
            "has_synthetic_data": data["has_synthetic_data"], "has_demo_data": data["has_demo_data"],
            "demo_badge": data["demo_badge"], "statement": data["statement"]}


class GrievanceIn(BaseModel):
    claim_id: uuid.UUID | None = None
    ledger_event_id: uuid.UUID | None = None
    category: str = Field(max_length=24)
    description: str = Field(max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=80)


def _raise(settings: Settings, principal: Principal, body: GrievanceIn) -> tuple[dict, bool]:
    with session_scope(settings) as db:
        worker = worker_for_principal(db, principal)
        if worker is None:
            raise _no_worker()
        try:
            raised = raise_grievance(
                db, principal, worker, category=body.category, description=body.description,
                claim_id=body.claim_id, ledger_event_id=body.ledger_event_id,
                idempotency_key=body.idempotency_key)
        except GrievanceError as error:
            raise HTTPException(error.status_code, detail=error.message) from error
        g = raised.grievance
        return {"grievance_number": g.grievance_number, "status": g.status, "category": g.category,
                "claim_id": str(g.claim_id) if g.claim_id else None,
                "ledger_event_id": str(g.ledger_event_id) if g.ledger_event_id else None}, raised.created


@router.post("/api/v1/worker/grievances", status_code=status.HTTP_201_CREATED)
async def create_grievance(
    body: GrievanceIn,
    principal: Annotated[Principal, Depends(require_permission(Permission.WORKER_GRIEVANCE_RAISE))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    result, _created = await run_in_threadpool(_raise, settings, principal, body)
    return result


# --- Officers --------------------------------------------------------------------------------
def _officer_route(view: str):
    async def endpoint(
        principal: Annotated[Principal, Depends(require_permission(_VIEW_PERMISSION[view]))],
        settings: Annotated[Settings, Depends(get_settings)],
        period: str | None = None,
    ) -> dict:
        return await run_in_threadpool(_officer_view, settings, principal, view, _period(period))

    endpoint.__name__ = f"tracking_{view}"
    return endpoint


for _view in _VIEW_PERMISSION:
    router.add_api_route(f"/api/v1/tracking/{_view}", _officer_route(_view), methods=["GET"])


@router.get("/api/v1/tracking/stuck")
async def tracking_stuck(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    principal = await authenticate_request(request, settings)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="authentication required")
    if not any(principal.has(p) for p in _STUCK_PERMISSIONS):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="permission denied")
    return await run_in_threadpool(_stuck_view, settings, principal)


# --- Page ------------------------------------------------------------------------------------
@router.get("/dashboard/payments", response_class=HTMLResponse)
async def payments_page(
    request: Request, settings: Annotated[Settings, Depends(get_settings)],
    view: Literal["anm", "bcpm", "moic", "bam", "region", "stuck"] | None = None, period: str | None = None,
    recorded: str | None = None, problem: str | None = None,
):
    principal = await authenticate_request(request, settings, allow_cookie=True)
    if principal is None:
        return RedirectResponse("/dashboard/login", status_code=303)
    # Notices come from a fixed list or a strictly formatted number, never from the URL's own text.
    message = None
    if recorded and _GRIEVANCE_NUMBER.fullmatch(recorded):
        message = f"Grievance {recorded} was recorded."
    elif problem in _PROBLEMS:
        message = _PROBLEMS[problem]
    data = {"signed_in_as": principal.username, "message": message, "kind": None, "view": None,
            "can_sign_out": principal.session_id is not None, "worker": None, "officer": None,
            "officer_views": [v for v, p in _VIEW_PERMISSION.items() if principal.has(p)]
            + (["stuck"] if any(principal.has(p) for p in _STUCK_PERMISSIONS) else []),
            "csrf_token": csrf_token(settings, principal.session_id) if principal.session_id else "",
            "warnings": []}
    if principal.has(Permission.WORKER_PAYMENTS_VIEW):
        data["kind"] = "worker"
        try:
            data["worker"] = await run_in_threadpool(_worker_dashboard, settings, principal, _period(period))
        except HTTPException as error:
            if error.status_code != 404:
                raise
            data["message"] = "No worker record is linked to this account, so no payment records can be shown."
    elif data["officer_views"]:
        chosen = view or data["officer_views"][0]
        if chosen not in data["officer_views"]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="permission denied")
        data.update(kind="officer", view=chosen)
        if chosen == "stuck":
            data["officer"] = await run_in_threadpool(_stuck_view, settings, principal)
        else:
            data["officer"] = await run_in_threadpool(_officer_view, settings, principal, chosen, _period(period))
    else:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="permission denied")
    return render(request, data, "payment_tracking.html")


@router.post("/dashboard/payments/grievance")
async def payments_grievance(
    request: Request,
    principal: Annotated[Principal, Depends(require_permission(
        Permission.WORKER_GRIEVANCE_RAISE, allow_cookie=True))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    form = await request.form()

    def field(name: str) -> str | None:
        value = form.get(name)
        return value.strip() if isinstance(value, str) and value.strip() else None

    try:
        body = GrievanceIn(claim_id=field("claim_id"), ledger_event_id=field("ledger_event_id"),
                           category=field("category") or "", description=field("description") or "",
                           idempotency_key=field("idempotency_key"))
        result, _ = await run_in_threadpool(_raise, settings, principal, body)
        target = f"/dashboard/payments?recorded={result['grievance_number']}"
    except HTTPException as error:
        target = f"/dashboard/payments?problem={'not_found' if error.status_code == 404 else 'invalid'}"
    except ValueError:
        target = "/dashboard/payments?problem=invalid"
    response = RedirectResponse(target, status_code=303)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response
