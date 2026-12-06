"""Audit trail helpers: who did what, when, with which request ID.

Rows go into the append-only `audit_events` table. Details must never carry secrets or
raw personal data; `record_audit` redacts the obvious ones as a last line of defence, but
callers should not pass them in the first place.
"""

from contextvars import ContextVar
from typing import Any

from sqlalchemy.orm import Session

from .auth.principal import Principal
from .db.enums import AuditOutcome
from .db.models import AuditEvent

# Set per request by RequestContextMiddleware; worker threads inherit it.
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

_SENSITIVE_KEY_PARTS = ("password", "token", "secret", "authorization", "cookie", "phone")
_REDACTED = "[redacted]"


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _REDACTED
            if any(part in str(key).lower() for part in _SENSITIVE_KEY_PARTS)
            else _clean(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    return value


def record_audit(
    session: Session,
    *,
    action: str,
    outcome: AuditOutcome = AuditOutcome.SUCCESS,
    principal: Principal | None = None,
    actor_label: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    detail: dict | None = None,
) -> AuditEvent:
    """Add an audit row to the session (flushed, not committed) and return it."""
    event = AuditEvent(
        actor_user_id=principal.user_id if principal else None,
        actor_role=principal.role.value if principal else None,
        actor_label=actor_label or (principal.audit_label if principal else "system"),
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        outcome=outcome.value,
        request_id=request_id_var.get(),
        detail=_clean(detail) if detail else None,
    )
    session.add(event)
    session.flush()
    return event
