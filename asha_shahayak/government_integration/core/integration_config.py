"""Per-state connector configuration (non-secret). Secrets are refused here."""

import re
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.models import StateConnectorConfiguration
from ..access import StateScope

# A key that names a secret may only hold a reference (key ends in _ref or _env).
_SECRETISH = re.compile(r"(password|passwd|secret|token|api_?key|private|credential)", re.I)
_ALLOWED_SUFFIX = ("_ref", "_env", "_name")


class ConfigError(Exception):
    pass


def check_no_secrets(settings: dict[str, Any], path: str = "") -> None:
    for key, value in settings.items():
        where = f"{path}{key}"
        if _SECRETISH.search(str(key)) and not str(key).lower().endswith(_ALLOWED_SUFFIX):
            raise ConfigError(f"{where}: looks like a secret; store a reference ({where}_ref) instead")
        if isinstance(value, dict):
            check_no_secrets(value, f"{where}.")


def save_config(
    db: Session,
    scope: StateScope,
    connector_code: str,
    settings: dict[str, Any],
    *,
    state_code: str | None = None,
    workflow_stages: list[str] | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> StateConnectorConfiguration:
    """Add a new version and make it the active one. Earlier versions stay as history."""
    check_no_secrets(settings)
    state = scope.write_state(state_code)
    code = connector_code.strip().lower()
    previous = db.scalars(
        sa.select(StateConnectorConfiguration).where(
            StateConnectorConfiguration.state_code == state,
            StateConnectorConfiguration.connector_code == code,
        )
    ).all()
    for row in previous:
        row.is_active = False
    row = StateConnectorConfiguration(
        state_code=state, connector_code=code,
        version=max((r.version for r in previous), default=0) + 1, is_active=True,
        settings=settings, workflow_stages=workflow_stages, updated_by_user_id=actor_user_id,
    )
    db.add(row)
    db.flush()
    return row


def load_config(db: Session, scope: StateScope, connector_code: str) -> StateConnectorConfiguration | None:
    return db.scalar(
        scope.apply(
            sa.select(StateConnectorConfiguration).where(
                StateConnectorConfiguration.connector_code == connector_code.strip().lower(),
                StateConnectorConfiguration.is_active.is_(True),
            ),
            StateConnectorConfiguration,
        )
    )
