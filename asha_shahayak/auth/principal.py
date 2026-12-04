import uuid
from dataclasses import dataclass

from ..db.enums import Role
from .permissions import Permission


@dataclass(frozen=True)
class Principal:
    """Who is calling, resolved from a verified credential. Never built from request input."""

    username: str
    role: Role
    permissions: frozenset[Permission]
    # "bearer" (API token), "cookie" (dashboard session) or "legacy_officer_token".
    auth_method: str
    user_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    state_code: str | None = None
    district_code: str | None = None
    block_code: str | None = None
    asha_id: str | None = None

    def has(self, permission: Permission) -> bool:
        return permission in self.permissions

    @property
    def audit_label(self) -> str:
        return self.username if self.user_id else f"{self.auth_method}:{self.username}"
