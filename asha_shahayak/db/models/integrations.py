"""Integration logs: one row per connector operation, success or not."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, JSONType, UTCDateTime, check_in, utcnow, uuid_pk
from ..enums import IntegrationDirection, IntegrationStatus, SourceMode


class IntegrationLog(Base):
    """Never stores credentials, tokens or full payloads. error_message is sanitised."""

    __tablename__ = "integration_logs"
    __table_args__ = (
        check_in("mode", SourceMode, "mode_valid"),
        check_in("direction", IntegrationDirection, "direction_valid"),
        check_in("status", IntegrationStatus, "status_valid"),
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at", name="times_ordered"
        ),
        sa.CheckConstraint(
            "records_received >= 0 AND records_accepted >= 0 AND records_rejected >= 0",
            name="counts_non_negative",
        ),
        sa.Index("ix_integration_logs_connector_started", "connector", "started_at"),
        sa.Index("ix_integration_logs_status", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    connector: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    operation: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    direction: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    status: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    records_received: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    records_accepted: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    records_rejected: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    error_code: Mapped[str | None] = mapped_column(sa.String(60))
    error_message: Mapped[str | None] = mapped_column(sa.Text)
    request_id: Mapped[str | None] = mapped_column(sa.String(64))
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(120), unique=True)
    # SHA-256 of an imported file, so the same export is recognised if re-uploaded.
    source_checksum: Mapped[str | None] = mapped_column(sa.String(64), index=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    detail: Mapped[dict | None] = mapped_column(JSONType)
