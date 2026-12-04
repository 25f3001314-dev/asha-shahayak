"""State-level isolation for every integration table.

Build a StateScope from the signed-in principal and run every read through `apply`.
A user with no state sees nothing. An admin with no state is the one deliberate
exception (platform operator): that scope covers all states, and still needs the
permission to reach the code at all.
"""

from dataclasses import dataclass

import sqlalchemy as sa

from ..auth.principal import Principal
from ..db.enums import Role


class StateAccessDenied(PermissionError):
    pass


@dataclass(frozen=True)
class StateScope:
    state_code: str | None
    all_states: bool = False

    @classmethod
    def for_principal(cls, principal: Principal) -> "StateScope":
        if principal.state_code:
            return cls(principal.state_code.strip().upper())
        if principal.role is Role.ADMIN and principal.user_id is not None:
            return cls(None, all_states=True)
        return cls(None)

    @classmethod
    def for_state(cls, state_code: str) -> "StateScope":
        """For system code that works on one named state (a sync run), not for requests."""
        return cls(state_code.strip().upper())

    def allows(self, state_code: str | None) -> bool:
        if self.all_states:
            return True
        return bool(self.state_code) and state_code is not None and (
            state_code.upper() == self.state_code
        )

    def require(self, state_code: str | None) -> None:
        if not self.allows(state_code):
            raise StateAccessDenied("that state is outside your scope")

    def apply(self, statement: sa.Select, model) -> sa.Select:
        """Restrict `statement` to rows of `model` this scope may see."""
        if self.all_states:
            return statement
        if not self.state_code:
            return statement.where(sa.false())
        return statement.where(model.state_code == self.state_code)

    def write_state(self, requested: str | None = None) -> str:
        """The state a new row is written under. A scoped user can only write their own."""
        if self.all_states:
            if not requested:
                raise StateAccessDenied("state_code is required")
            return requested.strip().upper()
        if not self.state_code:
            raise StateAccessDenied("no state is assigned to this account")
        if requested and requested.strip().upper() != self.state_code:
            raise StateAccessDenied("that state is outside your scope")
        return self.state_code
