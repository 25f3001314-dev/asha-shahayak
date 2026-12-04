"""POST /api/v1/payments/import: load a payment-status export from a file."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as FormUpload

from ..auth.dependencies import require_permission
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..config import Settings, get_settings
from ..db.engine import session_scope
from ..db.enums import SourceMode
from . import get_connector
from .ingest import IngestRefused, PaymentIngestService

router = APIRouter(prefix="/api/v1", tags=["payments"])
MAX_IMPORT_BYTES = 5 * 1024 * 1024
_TRUE = {"true", "1", "yes", "on"}


class ImportResponse(BaseModel):
    log_id: str
    status: str
    received: int
    accepted: int
    duplicates: int
    rejected: int
    confirmed_payments: int
    errors: list[str]
    replayed: bool


def _run_import(
    settings: Settings,
    principal: Principal,
    content: bytes,
    filename: str,
    attest: bool,
    idempotency_key: str | None,
):
    connector = get_connector(SourceMode.FILE_IMPORT, content=content, filename=filename)
    with session_scope(settings) as db:
        return PaymentIngestService(db, actor=principal).ingest(
            connector, attest=attest, idempotency_key=idempotency_key
        )


@router.post("/payments/import", response_model=ImportResponse)
async def import_payments(
    request: Request,
    principal: Annotated[Principal, Depends(require_permission(Permission.PAYMENTS_IMPORT))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ImportResponse:
    """Form fields: `file` (CSV), `attest` (true to vouch that the file is an authoritative
    payment record; needs the attest permission), `idempotency_key` (optional).

    Importing records what the file says. Only an attested import can mark a payment as
    confirmed, and the attesting officer's name is stored with each confirmation."""
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, FormUpload):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="file is required")
    content = await upload.read(MAX_IMPORT_BYTES + 1)
    if len(content) > MAX_IMPORT_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="file is too large")
    attest = str(form.get("attest") or "").strip().lower() in _TRUE
    key = str(form.get("idempotency_key") or "").strip()[:120] or None
    try:
        result = await run_in_threadpool(
            _run_import, settings, principal, content, upload.filename or "upload.csv", attest, key
        )
    except IngestRefused as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(error)) from error
    if result.status == "failed":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=result.errors)
    return ImportResponse(
        log_id=str(result.log_id),
        status=result.status,
        received=result.received,
        accepted=result.accepted,
        duplicates=result.duplicates,
        rejected=result.rejected,
        confirmed_payments=result.confirmed_payments,
        errors=result.errors,
        replayed=result.replayed,
    )
