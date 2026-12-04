"""Connector status rules: which moves are allowed and what each status permits."""

from ..db.enums import ConnectorStatus, SourceMode

S = ConnectorStatus

#: Statuses in which the connector may contact an external system at all.
MAY_CONTACT_EXTERNAL = frozenset(
    {S.CONFIGURED, S.SANDBOX_CONNECTED, S.PRODUCTION_CONNECTED, S.SYNC_FAILED, S.DEGRADED}
)
#: Statuses that mean "verified connection" (and so need authorisation on record).
CONNECTED = frozenset({S.SANDBOX_CONNECTED, S.PRODUCTION_CONNECTED})

_ANY_PRE = {S.NOT_CONFIGURED, S.DOCUMENTATION_PENDING, S.AUTHORIZATION_PENDING}

#: Allowed moves. PRODUCTION_CONNECTED is reachable only from a state that has already
#: been tested (SANDBOX_CONNECTED, DEGRADED, SYNC_FAILED, CONFIGURED), and the service
#: additionally demands a recorded passed production test and an authorisation.
ALLOWED_TRANSITIONS: dict[ConnectorStatus, frozenset[ConnectorStatus]] = {
    S.NOT_CONFIGURED: frozenset({S.DOCUMENTATION_PENDING, S.AUTHORIZATION_PENDING, S.DISABLED}),
    S.DOCUMENTATION_PENDING: frozenset(
        {S.NOT_CONFIGURED, S.AUTHORIZATION_PENDING, S.DISABLED}
    ),
    S.AUTHORIZATION_PENDING: frozenset({S.DOCUMENTATION_PENDING, S.CONFIGURED, S.DISABLED}),
    S.CONFIGURED: frozenset(
        {S.SANDBOX_CONNECTED, S.PRODUCTION_CONNECTED, S.SYNC_FAILED, S.AUTHORIZATION_PENDING,
         S.DISABLED}
    ),
    S.SANDBOX_CONNECTED: frozenset(
        {S.PRODUCTION_CONNECTED, S.SYNC_FAILED, S.DEGRADED, S.CONFIGURED, S.DISABLED}
    ),
    S.PRODUCTION_CONNECTED: frozenset({S.SYNC_FAILED, S.DEGRADED, S.CONFIGURED, S.DISABLED}),
    S.SYNC_FAILED: frozenset(
        {S.SANDBOX_CONNECTED, S.PRODUCTION_CONNECTED, S.DEGRADED, S.CONFIGURED, S.DISABLED}
    ),
    S.DEGRADED: frozenset(
        {S.SANDBOX_CONNECTED, S.PRODUCTION_CONNECTED, S.SYNC_FAILED, S.CONFIGURED, S.DISABLED}
    ),
    # Re-enabling goes back through the start of the process, never straight to connected.
    S.DISABLED: frozenset(_ANY_PRE),
}


class StatusError(Exception):
    """A status change is not allowed. The message is safe to show."""


def may_contact_external(status: ConnectorStatus | str) -> bool:
    return ConnectorStatus(status) in MAY_CONTACT_EXTERNAL


def check_transition(
    current: ConnectorStatus | str,
    new: ConnectorStatus | str,
    *,
    mode: SourceMode | str,
    authorization_reference: str | None = None,
    authorized_by: object | None = None,
    production_test_passed: bool = False,
) -> None:
    """Raise StatusError unless `current` -> `new` is allowed with the evidence given."""
    current, new, mode = ConnectorStatus(current), ConnectorStatus(new), SourceMode(mode)
    if new not in ALLOWED_TRANSITIONS[current]:
        raise StatusError(f"cannot move from {current.value} to {new.value}")
    if new in CONNECTED:
        if mode is not SourceMode.LIVE:
            raise StatusError(f"a {mode.value} connector can never be {new.value}")
        if not authorization_reference or authorized_by is None:
            raise StatusError(f"{new.value} needs a recorded authorisation and who recorded it")
    if new is ConnectorStatus.PRODUCTION_CONNECTED and not production_test_passed:
        raise StatusError("production_connected needs a recorded, passed, authorised production test")
