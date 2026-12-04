"""Administration console routes. Administrators only; every action is audited.

Secret values are accepted by `credentials` and never returned. No route here changes a
connector to a connected status, approves a claim or starts a payment."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..audit import record_audit
from ..auth.dependencies import authenticate_request, require_permission
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..config import Settings, get_settings
from ..dashboard import render
from ..db.engine import session_scope
from ..db.enums import CredentialKind
from .access import StateAccessDenied
from .console import ConsoleError, ConsoleService
from .core.credential_manager import CredentialError
from .rate_limit import rate_limited
from .routes import _box, _scope
from .status import StatusError
from .transports.rest_client import HttpTransport, HttpxTransport

router = APIRouter(prefix="/api/v1/integration/console", tags=["integration-console"],
                   dependencies=[Depends(rate_limited("console"))])
page_router = APIRouter()
Manage = Annotated[Principal, Depends(require_permission(Permission.INTEGRATION_MANAGE))]
Credentials = Annotated[Principal, Depends(require_permission(Permission.INTEGRATION_CREDENTIALS))]
AppSettings = Annotated[Settings, Depends(get_settings)]


def http_transport() -> HttpTransport:
    """The transport used to test connectivity. Tests replace this dependency."""
    return HttpxTransport()


def _service(db, principal: Principal, settings: Settings) -> ConsoleService:
    return ConsoleService(db, _scope(principal), _box(settings), settings)


def _guard(error: Exception) -> HTTPException:
    if isinstance(error, LookupError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail="not found")
    return HTTPException(status.HTTP_409_CONFLICT if not isinstance(error, StateAccessDenied)
                         else status.HTTP_403_FORBIDDEN, detail=str(error))


_HANDLED = (LookupError, ConsoleError, CredentialError, StatusError, StateAccessDenied)


@router.get("/connectors")
def connectors(principal: Manage, settings: AppSettings) -> list[dict]:
    with session_scope(settings) as db:
        return _service(db, principal, settings).list_connectors()


class ConfigurationBody(BaseModel):
    settings: dict[str, Any]
    state_code: str | None = None


@router.put("/connectors/{code}/configuration")
def configure(code: str, body: ConfigurationBody, principal: Manage, settings: AppSettings) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            connector = service.connector(code, body.state_code)
            row = service.configure(connector, body.settings, actor_user_id=principal.user_id)
        except _HANDLED as error:
            raise _guard(error) from error
        record_audit(db, action="integration.console.configure", principal=principal, resource_type="connector",
                     resource_id=str(connector.id), detail={"connector": connector.connector_code, "version": row.version})
        return {"version": row.version, "problems": []}


class ScheduleBody(BaseModel):
    interval_minutes: int | None = Field(default=None, ge=5, le=10080)
    state_code: str | None = None


@router.put("/connectors/{code}/schedule")
def schedule(code: str, body: ScheduleBody, principal: Manage, settings: AppSettings) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            connector = service.connector(code, body.state_code)
            row = service.set_schedule(connector, body.interval_minutes, actor_user_id=principal.user_id)
        except _HANDLED as error:
            raise _guard(error) from error
        record_audit(db, action="integration.console.schedule", principal=principal, resource_type="connector",
                     resource_id=str(connector.id), detail={"interval_minutes": body.interval_minutes})
        return {"version": row.version, "interval_minutes": body.interval_minutes}


class CredentialBody(BaseModel):
    name: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_.\-]+$")
    kind: CredentialKind
    secret: str | None = Field(default=None, max_length=8192)
    secret_ref: str | None = Field(default=None, max_length=120)
    expires_at: datetime | None = None
    state_code: str | None = None


def _credential_view(info) -> dict:
    return {"name": info.name, "kind": info.kind, "storage": info.storage, "fingerprint": info.fingerprint,
            "expires_at": info.expires_at.isoformat() if info.expires_at else None, "revoked": info.revoked}


@router.post("/connectors/{code}/credentials", status_code=status.HTTP_201_CREATED)
def store_credential(code: str, body: CredentialBody, principal: Credentials, settings: AppSettings) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            connector = service.connector(code, body.state_code)
            info = service.store_secret(connector, body.name, body.kind, secret=body.secret,
                                        secret_ref=body.secret_ref, expires_at=body.expires_at,
                                        actor_user_id=principal.user_id)
        except _HANDLED as error:
            raise _guard(error) from error
        # The audit detail names the credential, never its value.
        record_audit(db, action="integration.console.credential_stored", principal=principal,
                     resource_type="connector", resource_id=str(connector.id),
                     detail={"name": body.name, "kind": body.kind.value, "storage": info.storage})
        return _credential_view(info)


class CertificateBody(BaseModel):
    name: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_.\-]+$")
    pem: str = Field(max_length=16384)
    state_code: str | None = None


@router.post("/connectors/{code}/certificate", status_code=status.HTTP_201_CREATED)
def upload_certificate(code: str, body: CertificateBody, principal: Credentials, settings: AppSettings) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            connector = service.connector(code, body.state_code)
            info = service.upload_certificate(connector, body.name, body.pem, actor_user_id=principal.user_id)
        except _HANDLED as error:
            raise _guard(error) from error
        record_audit(db, action="integration.console.certificate_uploaded", principal=principal,
                     resource_type="connector", resource_id=str(connector.id), detail={"name": body.name})
        return _credential_view(info)


class StateBody(BaseModel):
    state_code: str | None = None


@router.post("/connectors/{code}/test")
def test_connectivity(code: str, body: StateBody, principal: Manage, settings: AppSettings,
                      transport: Annotated[HttpTransport, Depends(http_transport)]) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            connector = service.connector(code, body.state_code)
            result = service.test_connectivity(connector, transport)
        except _HANDLED as error:
            raise _guard(error) from error
        record_audit(db, action="integration.console.test_connectivity", principal=principal,
                     resource_type="connector", resource_id=str(connector.id),
                     detail={"result": result.get("result"), "contacted": result.get("contacted"),
                             "synthetic": result.get("synthetic", False)})
        return result


@router.post("/connectors/{code}/retry-failed")
def retry_failed(code: str, body: StateBody, principal: Manage, settings: AppSettings) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            connector = service.connector(code, body.state_code)
            count = service.retry_failed_jobs(connector)
        except _HANDLED as error:
            raise _guard(error) from error
        record_audit(db, action="integration.console.retry_failed", principal=principal,
                     resource_type="connector", resource_id=str(connector.id), detail={"jobs": count})
        return {"requeued": count}


class DisableBody(BaseModel):
    reason: str = Field(min_length=10, max_length=240)
    state_code: str | None = None


@router.post("/connectors/{code}/disable")
def disable(code: str, body: DisableBody, principal: Manage, settings: AppSettings) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            connector = service.connector(code, body.state_code)
            service.disable(connector, body.reason, actor_user_id=principal.user_id)
        except _HANDLED as error:
            raise _guard(error) from error
        record_audit(db, action="integration.console.disable", principal=principal, resource_type="connector",
                     resource_id=str(connector.id), detail={"reason": body.reason})
        return {"status": connector.status, "enabled": connector.enabled}


@router.get("/connectors/{code}/logs")
def logs(code: str, principal: Manage, settings: AppSettings, state_code: str | None = None) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            return service.logs(service.connector(code, state_code))
        except _HANDLED as error:
            raise _guard(error) from error


@router.get("/connectors/{code}/diagnostics")
def diagnostics(code: str, principal: Manage, settings: AppSettings, state_code: str | None = None) -> dict:
    with session_scope(settings) as db:
        service = _service(db, principal, settings)
        try:
            connector = service.connector(code, state_code)
            report = service.diagnostics(connector)
        except _HANDLED as error:
            raise _guard(error) from error
        record_audit(db, action="integration.console.export_diagnostics", principal=principal,
                     resource_type="connector", resource_id=str(connector.id), detail={})
        return report


@page_router.get("/dashboard/integration", response_class=HTMLResponse)
async def console_page(request: Request, settings: AppSettings):
    """Read-only overview. Actions use the JSON API above."""
    principal = await authenticate_request(request, settings, allow_cookie=True)
    if principal is None:
        return RedirectResponse("/dashboard/login", status_code=303)
    if not principal.has(Permission.INTEGRATION_MANAGE):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="permission denied")

    def load() -> list[dict]:
        with session_scope(settings) as db:
            return _service(db, principal, settings).list_connectors()

    data = {"signed_in_as": principal.username, "message": None, "rows": await run_in_threadpool(load)}
    return render(request, data, "integration_console.html")


__all__ = ["page_router", "router"]
