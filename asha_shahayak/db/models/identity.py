"""Users, login sessions and the append-only audit trail."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, JSONType, TimestampMixin, UTCDateTime, check_in, utcnow, uuid_pk
from ..enums import AuditOutcome, Role, SessionKind


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        sa.CheckConstraint("username = lower(username)", name="username_lowercase"),
        check_in("role", Role, "role_valid"),
        sa.CheckConstraint(
            "role <> 'asha' OR asha_id IS NOT NULL", name="asha_role_needs_asha_id"
        ),
        sa.CheckConstraint("failed_login_count >= 0", name="failed_logins_non_negative"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    username: Mapped[str] = mapped_column(sa.String(80), unique=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(sa.String(160))
    password_hash: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    role: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    # Jurisdiction. NULL means "not restricted at this level" for that role, so a block
    # officer carries state/district/block and a state officer carries only state.
    state_code: Mapped[str | None] = mapped_column(sa.String(8))
    district_code: Mapped[str | None] = mapped_column(sa.String(32))
    block_code: Mapped[str | None] = mapped_column(sa.String(32))
    # Official ASHA ID this account may see. Required for the ASHA role.
    asha_id: Mapped[str | None] = mapped_column(sa.String(64))
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    failed_login_count: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AuthSession(Base):
    """One login. Revoking it invalidates its access tokens immediately."""

    __tablename__ = "auth_sessions"
    __table_args__ = (check_in("kind", SessionKind, "kind_valid"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    # SHA-256 of the opaque refresh token; the token itself is never stored.
    # Dashboard sessions have no refresh token.
    refresh_token_hash: Mapped[str | None] = mapped_column(sa.String(64), unique=True)
    # The hash of the token that was just rotated out. Presenting it again means the
    # token leaked or was replayed, and the whole session is revoked.
    previous_refresh_token_hash: Mapped[str | None] = mapped_column(sa.String(64))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_reason: Mapped[str | None] = mapped_column(sa.String(40))


class AuditEvent(Base):
    """Append-only (enforced by database triggers). Holds no secrets and no raw PII."""

    __tablename__ = "audit_events"
    __table_args__ = (
        check_in("outcome", AuditOutcome, "outcome_valid"),
        sa.Index("ix_audit_events_occurred_at", "occurred_at"),
        sa.Index("ix_audit_events_action", "action"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    occurred_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id"), index=True
    )
    actor_role: Mapped[str | None] = mapped_column(sa.String(32))
    # For actors without a user row: "legacy-officer-token", "api-key", "system".
    actor_label: Mapped[str | None] = mapped_column(sa.String(120))
    action: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(sa.String(60))
    resource_id: Mapped[str | None] = mapped_column(sa.String(120))
    outcome: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    request_id: Mapped[str | None] = mapped_column(sa.String(64))
    detail: Mapped[dict | None] = mapped_column(JSONType)
