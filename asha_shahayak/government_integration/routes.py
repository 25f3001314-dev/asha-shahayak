"""Officer endpoints of the integration layer. Every one is permission checked and state scoped.

Nothing here initiates a payment, edits a claim, or marks anything paid. A user with no state
sees nothing; a user with a state sees that state only."""

import uuid
from typing import Annotated, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as FormUpload

from ..audit import record_audit
from ..auth.dependencies import require_permission
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..config import Settings, get_settings
from ..db.engine import session_scope
from ..db.enums import SourceMode
from ..db.enums import Role
from ..db.models import Claim, IntegrationConnector, PaymentReconciliationRecord, Worker
from .access import StateScope
from .adapters import FILE_ADAPTERS
from .dashboards.common import ScopeError, scoped_worker_ids
from .ledger import LedgerError
from .core.crypto import CryptoUnavailable, SecretBox
from .rate_limit import rate_limited
from .reconciliation import ReconciliationEngine, ReviewError, ReviewService
from .service import ConnectorService
from .synchronization import DeadLetterError, DeadLetterQueue, SyncEngine, SyncRefused, freshness, sync_health
from .tracking import build_timeline, detect
from .transports.webhook_receiver import NOT_AUTHENTICATED, WebhookReceiver, WebhookRejected
from ..connectors.base import InvalidFile

router = APIRouter(prefix="/api/v1/integration", tags=["integration"])
MAX_IMPORT_BYTES = 5 * 1024 * 1024
WEBHOOK_MAX_BYTES = 256 * 1024
_TRUE = {"true", "1", "yes", "on"}


def _scope(principal: Principal) -> StateScope:
    scope = StateScope.for_principal(principal)
    if not scope.all_states and not scope.state_code:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="no state is assigned to this account")
    return scope


def _box(settings: Settings) -> SecretBox:
    try:
        return SecretBox(settings)
    except CryptoUnavailable as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="integration encryption is not configured") from error


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, detail="not found")


def _connector(db, scope: StateScope, code: str, state_code: str | None = None) -> IntegrationConnector:
    """Codes are unique per state only. A caller who sees every state must name one."""
    statement = sa.select(IntegrationConnector).where(IntegrationConnector.connector_code == code.strip().lower())
    if state_code:
        statement = statement.where(IntegrationConnector.state_code == state_code.strip().upper())
    rows = list(db.scalars(scope.apply(statement, IntegrationConnector).limit(2)))
    if not rows:
        raise _not_found()
    if len(rows) > 1:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="several states have this connector; give state_code")
    return rows[0]


def _in_district(db, principal: Principal, scope: StateScope, worker_id: uuid.UUID | None) -> bool:
    """A district officer sees only workers of her own district (fails closed with no district).
    The other roles are limited by state, as their permission grants say."""
    if principal.role is not Role.DISTRICT_OFFICER:
        return True
    try:
        allowed = scoped_worker_ids(principal, scope)
    except ScopeError:
        return False
    return worker_id is not None and db.scalar(
        sa.select(Worker.id).where(Worker.id == worker_id, Worker.id.in_(allowed))) is not None


@router.get("/connectors")
def list_connectors(
    principal: Annotated[Principal, Depends(require_permission(Permission.INTEGRATION_VIEW))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[dict]:
    scope = _scope(principal)
    with session_scope(settings) as db:
        rows = []
        for connector in ConnectorService(db, scope).list():
            fresh = freshness(db, scope, connector)
            rows.append({
                "state_code": connector.state_code, "connector_code": connector.connector_code,
                "system_name": connector.system_name, "mode": connector.mode, "status": connector.status,
                "status_reason": connector.status_reason, "data_origin": fresh.data_origin,
                "is_synthetic": connector.mode == SourceMode.MOCK.value, "freshness": fresh.state,
                "last_success_at": fresh.last_success_at.isoformat() if fresh.last_success_at else None,
                "freshness_note": fresh.note,
            })
        return rows


@router.get("/connectors/{connector_code}/health")
def connector_health(
    connector_code: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.INTEGRATION_VIEW))],
    settings: Annotated[Settings, Depends(get_settings)],
    state_code: str | None = None,
) -> dict:
    scope = _scope(principal)
    with session_scope(settings) as db:
        return sync_health(db, scope, _connector(db, scope, connector_code, state_code))


class ImportResponse(BaseModel):
    status: str
    received: int
    created: int
    duplicates: int
    rejected: int
    already_imported: bool
    attested: bool


@router.post("/connectors/{connector_code}/import", response_model=ImportResponse,
             dependencies=[Depends(rate_limited("import"))])
async def import_file(
    connector_code: str,
    request: Request,
    principal: Annotated[Principal, Depends(require_permission(Permission.PAYMENTS_IMPORT))],
    settings: Annotated[Settings, Depends(get_settings)],
    state_code: str | None = None,
) -> ImportResponse:
    """Import a file for a file-import connector. Form fields: `file`, `attest` (true to vouch for
    the file; needs the attest permission and records the officer's name)."""
    scope = _scope(principal)
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, FormUpload):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="file is required")
    content = await upload.read(MAX_IMPORT_BYTES + 1)
    if len(content) > MAX_IMPORT_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="file is too large")
    attest = str(form.get("attest") or "").strip().lower() in _TRUE
    if attest and not principal.has(Permission.PAYMENTS_ATTEST):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="attesting a file needs the attest permission")
    if attest and principal.user_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="attesting needs a named, signed-in officer")
    box = _box(settings)

    def work() -> ImportResponse:
        with session_scope(settings) as db:
            connector = _connector(db, scope, connector_code, state_code)
            system = connector.connector_code.removesuffix("_file")
            if connector.mode != SourceMode.FILE_IMPORT.value or system not in FILE_ADAPTERS:
                raise HTTPException(status.HTTP_409_CONFLICT, detail="this connector does not take file imports")
            adapter = FILE_ADAPTERS[system](content, filename=upload.filename or "upload.csv")
            try:
                result = SyncEngine(db, scope, box, settings).run(
                    connector, adapter, actor_identity=principal.audit_label,
                    attested_by=principal.audit_label if attest else None, user_id=principal.user_id)
            except SyncRefused as refusal:
                raise HTTPException(status.HTTP_409_CONFLICT, detail=str(refusal)) from refusal
            if not result.ok and not result.skipped_duplicate_file:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=result.error)
            attested = attest and not result.skipped_duplicate_file
            record_audit(db, action="integration.import", principal=principal, resource_type="connector",
                         resource_id=str(connector.id),
                         detail={"connector": connector.connector_code, "created": result.created,
                                 "duplicates": result.duplicates, "rejected": result.rejected,
                                 "attested": attested, "already_imported": result.skipped_duplicate_file})
            return ImportResponse(
                status=result.status, received=result.received, created=result.created,
                duplicates=result.duplicates, rejected=result.rejected,
                already_imported=result.skipped_duplicate_file, attested=attested)

    return await run_in_threadpool(work)


@router.get("/claims/{claim_id}/timeline")
def claim_timeline(
    claim_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission(Permission.LEDGER_READ))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    scope = _scope(principal)
    with session_scope(settings) as db:
        claim = db.scalar(scope.apply(sa.select(Claim).where(Claim.id == claim_id), Claim))
        if claim is None or not _in_district(db, principal, scope, claim.worker_id):
            raise _not_found()
        timeline = build_timeline(db, scope, claim.id)
        body = timeline.as_dict()
        body["discrepancies"] = [d.__dict__ for d in detect(timeline)]
        return body


@router.get("/dead-letters")
def list_dead_letters(
    principal: Annotated[Principal, Depends(require_permission(Permission.INTEGRATION_VIEW))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[dict]:
    scope = _scope(principal)
    with session_scope(settings) as db:
        return [
            {"id": str(i.id), "connector_id": str(i.connector_id), "item_key": i.item_key,
             "reason_code": i.reason_code, "reason": i.reason, "created_at": i.created_at.isoformat()}
            for i in DeadLetterQueue(db, scope, _box(settings)).list_open()
        ]


class DeadLetterAction(BaseModel):
    action: Literal["replay", "discard"]
    reason: str = Field(min_length=10, max_length=240)


@router.post("/dead-letters/{item_id}/resolve")
def resolve_dead_letter(
    item_id: uuid.UUID, body: DeadLetterAction,
    principal: Annotated[Principal, Depends(require_permission(Permission.INTEGRATION_MANAGE))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    scope = _scope(principal)
    box = _box(settings)
    if principal.user_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="a named, signed-in user is required")
    with session_scope(settings) as db:
        queue = DeadLetterQueue(db, scope, box)
        item = queue.get(item_id)
        if item is None:
            raise _not_found()
        try:
            if body.action == "discard":
                queue.discard(item, principal.user_id, body.reason)
            else:
                connector = db.get(IntegrationConnector, item.connector_id)
                SyncEngine(db, scope, box, settings).replay_dead_letter(
                    connector, item, user_id=principal.user_id, reason=body.reason,
                    actor_identity=principal.audit_label)
        except (DeadLetterError, SyncRefused, LedgerError) as error:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=str(error)) from error
        record_audit(db, action=f"integration.dead_letter.{body.action}", principal=principal,
                     resource_type="dead_letter_item", resource_id=str(item.id),
                     detail={"reason": body.reason, "item_key": item.item_key})
        return {"id": str(item.id), "status": item.status}


@router.post("/reconciliation/run")
def run_reconciliation(
    principal: Annotated[Principal, Depends(require_permission(Permission.RECONCILE_RUN))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    scope = _scope(principal)
    with session_scope(settings) as db:
        summary = ReconciliationEngine(db, scope, _box(settings), settings).run()
        record_audit(db, action="integration.reconciliation.run", principal=principal,
                     detail={"examined": summary.examined, "matched": summary.matched,
                             "queued_for_review": summary.queued_for_review})
        return summary.__dict__


@router.get("/reconciliation/review")
def review_queue(
    principal: Annotated[Principal, Depends(require_permission(Permission.RECONCILE_VIEW))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[dict]:
    scope = _scope(principal)
    with session_scope(settings) as db:
        items = ReviewService(db, scope, _box(settings), settings).list()
        if principal.role is Role.DISTRICT_OFFICER:  # only items whose matched claim is in her district
            records = {r.id: r for r in db.scalars(sa.select(PaymentReconciliationRecord).where(
                PaymentReconciliationRecord.id.in_([i.reconciliation_record_id for i in items])))}
            claims = {c.id: c.worker_id for c in db.scalars(sa.select(Claim).where(
                Claim.id.in_([r.claim_id for r in records.values() if r.claim_id])))}
            items = [i for i in items if _in_district(
                db, principal, scope, claims.get(records[i.reconciliation_record_id].claim_id))]
        return [
            {"id": str(i.id), "state_code": i.state_code, "reason_code": i.reason_code,
             "ledger_event_id": str(i.ledger_event_id), "candidates": i.candidates or [],
             "created_at": i.created_at.isoformat()}
            for i in items
        ]


class ReviewDecision(BaseModel):
    decision: Literal["accept", "reject"]
    reason: str = Field(min_length=10, max_length=240)
    claim_id: uuid.UUID | None = None


@router.post("/reconciliation/review/{item_id}/resolve")
def resolve_review(
    item_id: uuid.UUID, body: ReviewDecision,
    principal: Annotated[Principal, Depends(require_permission(Permission.RECONCILE_RESOLVE))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    scope = _scope(principal)
    with session_scope(settings) as db:
        service = ReviewService(db, scope, _box(settings), settings)
        item = service.get(item_id)
        if item is None:
            raise _not_found()
        try:
            service.decide(item, principal, decision=body.decision, reason=body.reason, claim_id=body.claim_id)
        except ReviewError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=str(error)) from error
        return {"id": str(item.id), "status": item.status, "decision": item.decision}


# --- inbound webhooks -----------------------------------------------------------------------------------------
class WebhookResponse(BaseModel):
    accepted: int
    duplicates: int
    rejected: int = 0


@router.post("/webhooks/{state_code}/{connector_code}", response_model=WebhookResponse,
             dependencies=[Depends(rate_limited("webhook"))], tags=["integration-webhook"])
async def receive_webhook(state_code: str, connector_code: str, request: Request,
                          settings: Annotated[Settings, Depends(get_settings)]) -> WebhookResponse:
    """Inbound event delivery from a state system that really offers webhooks. There is no session:
    the HMAC signature (headers X-Asha-Timestamp, X-Asha-Nonce, X-Asha-Signature over method, path,
    timestamp, nonce and body hash) is the credential. Only a LIVE connector in an authorised connected
    status accepts a call. Every refusal before authentication answers 401 with one generic reason."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > WEBHOOK_MAX_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="the body is too large")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > WEBHOOK_MAX_BYTES:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="the body is too large")
    box = _box(settings)
    path, headers = request.url.path, request.headers

    def work():
        scope = StateScope.for_state(state_code)
        with session_scope(settings) as db:  # commits the refusal record too, so do not raise inside
            connector = db.scalar(scope.apply(
                sa.select(IntegrationConnector).where(
                    IntegrationConnector.connector_code == connector_code.strip().lower()),
                IntegrationConnector).limit(1))
            if connector is None:
                return None, NOT_AUTHENTICATED
            try:
                result = WebhookReceiver(db, scope, box, settings).receive(
                    connector, method=request.method, path=path, body=body,
                    timestamp=headers.get("x-asha-timestamp", ""), nonce=headers.get("x-asha-nonce", ""),
                    signature=headers.get("x-asha-signature", ""))
            except WebhookRejected as refusal:
                return None, refusal.reason
            return result, None

    result, reason = await run_in_threadpool(work)
    if result is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=reason)
    return WebhookResponse(accepted=result.created, duplicates=result.duplicates, rejected=result.rejected)
