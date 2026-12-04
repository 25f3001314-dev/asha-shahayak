"""FastAPI dependencies that turn a request into a verified Principal.

Credential sources, in order: `Authorization: Bearer <token>` (API clients), the
dashboard session cookie (browsers; only on routes that opt in), and the legacy shared
`x-officer-token` header (dashboard routes only, and never from a URL).
"""

import logging
import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from starlette.concurrency import run_in_threadpool

from ..audit import record_audit
from ..config import Settings, get_settings
from ..db.engine import session_scope
from ..db.enums import AuditOutcome, Role
from .permissions import LEGACY_OFFICER_PERMISSIONS, Permission
from .principal import Principal
from .service import AuthService
from .tokens import AuthError, auth_is_configured, csrf_is_valid

logger = logging.getLogger(__name__)

COOKIE_NAME = "asha_dashboard"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_legacy_warning_logged = False


def _bearer_token(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    value = value.strip()
    return value if scheme.lower() == "bearer" and value else None


def _legacy_principal(request: Request, settings: Settings) -> Principal | None:
    global _legacy_warning_logged
    supplied = request.headers.get("x-officer-token")
    if not (settings.legacy_officer_token_enabled and settings.officer_token and supplied):
        return None
    if not secrets.compare_digest(
        supplied.encode("utf-8"), settings.officer_token.encode("utf-8")
    ):
        return None
    if not _legacy_warning_logged:
        logger.warning(
            "The shared ASHA_OFFICER_TOKEN header was used. It identifies no person; "
            "create user accounts and set ASHA_LEGACY_OFFICER_TOKEN_ENABLED=false."
        )
        _legacy_warning_logged = True
    return Principal(
        username="officer-token",
        role=Role.BCPM,
        permissions=LEGACY_OFFICER_PERMISSIONS,
        auth_method="legacy_officer_token",
    )


def _principal_from_tokens(
    settings: Settings, credentials: list[tuple[str, str]]
) -> Principal | None:
    with session_scope(settings) as db:
        service = AuthService(db, settings)
        for token, method in credentials:
            try:
                return service.principal_from_access_token(token, auth_method=method)
            except AuthError:
                continue
    return None


async def authenticate_request(
    request: Request,
    settings: Settings,
    *,
    allow_cookie: bool = False,
    allow_legacy_officer: bool = False,
) -> Principal | None:
    """Return the verified caller, or None. Never raises for bad credentials."""
    credentials: list[tuple[str, str]] = []
    bearer = _bearer_token(request)
    if bearer:
        credentials.append((bearer, "bearer"))
    cookie = request.cookies.get(COOKIE_NAME) if allow_cookie else None
    if cookie:
        credentials.append((cookie, "cookie"))
    if credentials and auth_is_configured(settings):
        principal = await run_in_threadpool(_principal_from_tokens, settings, credentials)
        if principal is not None:
            return principal
    if allow_legacy_officer:
        return _legacy_principal(request, settings)
    return None


def _audit_denied(settings: Settings, principal: Principal, permission: Permission, path: str) -> None:
    with session_scope(settings) as db:
        record_audit(
            db,
            action="authz.denied",
            outcome=AuditOutcome.DENIED,
            principal=principal,
            detail={"permission": permission.value, "path": path},
        )


def require_permission(
    permission: Permission,
    *,
    allow_cookie: bool = False,
    allow_legacy_officer: bool = False,
):
    """Dependency factory: 401 without valid credentials, 403 without the permission,
    and 403 for a cookie-authenticated state change that lacks a valid CSRF token."""

    async def dependency(
        request: Request, settings: Annotated[Settings, Depends(get_settings)]
    ) -> Principal:
        principal = await authenticate_request(
            request,
            settings,
            allow_cookie=allow_cookie,
            allow_legacy_officer=allow_legacy_officer,
        )
        if principal is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                detail="authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not principal.has(permission):
            await run_in_threadpool(_audit_denied, settings, principal, permission, request.url.path)
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="permission denied")
        if principal.auth_method == "cookie" and request.method not in SAFE_METHODS:
            supplied = request.headers.get("x-csrf-token")
            if not supplied:
                form = await request.form()
                value = form.get("csrf_token")
                supplied = value if isinstance(value, str) else None
            if principal.session_id is None or not csrf_is_valid(
                settings, principal.session_id, supplied
            ):
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="invalid CSRF token")
        return principal

    return dependency
