"""Which worker a signed-in ASHA, or a verified WhatsApp sender, is.

There are two independent identity stores and they are not linked by any key we trust more
than the ASHA ID itself:

* Web: `users.asha_id` (an ASHA user account is required to carry one) is matched to
  `workers.asha_id` inside the user's own state. A user with no state matches only when
  exactly one worker holds that ASHA ID in the whole database.
* WhatsApp: the legacy `asha_registry` binds a phone hash to an ASHA ID after the number has
  matched the officer-uploaded list. That bound ASHA ID is matched to `workers.asha_id` the
  same way, across states, and only when exactly one active worker holds it.

Anything else (no match, two matches, an inactive or suspended worker) resolves to nothing,
and the caller says the records cannot be shown. A phone number is never matched to a worker
directly, and `worker_identity_mappings` is deliberately not consulted: those rows say which
identifiers a *government system* uses for a worker, and widening who may read a worker's
payment records on the strength of a mapping that an integration wrote would let a data
import change access.
"""

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...auth.principal import Principal
from ...db.enums import RegistrationStatus, Role
from ...db.models import Worker

_ALLOWED = (RegistrationStatus.REGISTERED.value, RegistrationStatus.PENDING.value)


def _unique_worker(db: Session, asha_id: str, state_code: str | None) -> Worker | None:
    statement = sa.select(Worker).where(
        sa.func.upper(Worker.asha_id) == asha_id.strip().upper(),
        Worker.is_active.is_(True),
        Worker.registration_status.in_(_ALLOWED),
    )
    if state_code:
        statement = statement.where(Worker.state_code == state_code.strip().upper())
    rows = list(db.scalars(statement.limit(2)))
    return rows[0] if len(rows) == 1 else None


def worker_for_principal(db: Session, principal: Principal) -> Worker | None:
    """The one worker an ASHA user may see, or None. Only the ASHA role resolves."""
    if principal.role is not Role.ASHA or not principal.asha_id:
        return None
    return _unique_worker(db, principal.asha_id, principal.state_code)


def worker_for_registered_asha_id(db: Session, asha_id: str | None) -> Worker | None:
    """The worker for an ASHA ID the WhatsApp registry has bound to the sender's phone."""
    if not asha_id:
        return None
    return _unique_worker(db, asha_id, None)
