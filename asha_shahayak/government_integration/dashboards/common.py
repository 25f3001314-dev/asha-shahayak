"""Shared pieces of the payment dashboards: money formatting and officer scoping."""

from datetime import datetime

import sqlalchemy as sa

from ...auth.principal import Principal
from ...db.enums import Role
from ...db.models import Worker
from ..access import StateScope
from ..tracking.stages import NEGATIVE


class ScopeError(PermissionError):
    """The account lacks the assignment (block, district, ANM link) its role needs."""


def current_stage(known: list):
    """The stage that is the claim's position. Normally the highest with evidence, but a negative
    bank response (stage 10) outranks a later `reconciled` marker: a failed payment is not "at stage 11"."""
    last = max(known, key=lambda s: s.number)
    if last.number > 10:
        bank = next((s for s in known if s.number == 10), None)
        if bank is not None and bank.outcome in NEGATIVE:
            return bank
    return last


def rupees(paise: int | None) -> str | None:
    """'300' or '300.50'; None stays None (not determined is not zero)."""
    if paise is None:
        return None
    whole, rest = divmod(int(paise), 100)
    return f"{whole}" if rest == 0 else f"{whole}.{rest:02d}"


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def worker_filters(principal: Principal, scope: StateScope) -> list:
    """Conditions on `Worker` that bound what this officer may see.

    State comes from the scope. The finer limits depend on the role and fail closed: a block
    role with no block, or a district officer with no district, gets nothing (ScopeError),
    because "no limit recorded" must not read as "everything". An ANM sees assigned workers.
    """
    conditions: list = []
    if not scope.all_states:
        conditions.append(Worker.state_code == scope.state_code)
    role = principal.role
    if role is Role.ADMIN and scope.all_states:
        return conditions
    if role is Role.ANM:
        if principal.user_id is None:
            raise ScopeError("an ANM view needs a named account")
        conditions.append(Worker.assigned_anm_user_id == principal.user_id)
    elif role in (Role.BCPM, Role.MOIC):
        if not principal.block_code:
            raise ScopeError("no block is assigned to this account")
    elif role is Role.DISTRICT_OFFICER and not principal.district_code:
        raise ScopeError("no district is assigned to this account")
    if role is not Role.ANM:
        if principal.district_code:
            conditions.append(sa.func.upper(Worker.district_code) == principal.district_code.strip().upper())
        if principal.block_code:
            conditions.append(sa.func.upper(Worker.block_code) == principal.block_code.strip().upper())
    return conditions


def scoped_worker_ids(principal: Principal, scope: StateScope):
    """A subquery of worker ids the officer may see (use with `.in_`)."""
    return sa.select(Worker.id).where(*worker_filters(principal, scope))
