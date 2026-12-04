"""Grievances and their append-only event history."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, TimestampMixin, UTCDateTime, check_in, utcnow, uuid_pk
from ..enums import (
    GrievanceCategory,
    GrievanceChannel,
    GrievanceEventType,
    GrievancePriority,
    GrievanceStatus,
    Role,
)


class Grievance(TimestampMixin, Base):
    """A worker's grievance. AI may classify and draft; it never decides an outcome.

    A resolved grievance must carry a human-written summary and a resolution time.
    """

    __tablename__ = "grievances"
    __table_args__ = (
        check_in("category", GrievanceCategory, "category_valid"),
        check_in("status", GrievanceStatus, "status_valid"),
        check_in("channel", GrievanceChannel, "channel_valid"),
        check_in("priority", GrievancePriority, "priority_valid"),
        check_in("assigned_role", Role, "assigned_role_valid"),
        sa.CheckConstraint("escalation_level >= 0", name="escalation_non_negative"),
        sa.CheckConstraint(
            "feedback_rating IS NULL OR feedback_rating BETWEEN 1 AND 5",
            name="feedback_rating_valid",
        ),
        sa.CheckConstraint(
            "status <> 'resolved' OR (resolved_at IS NOT NULL AND resolution_summary IS NOT NULL)",
            name="resolved_needs_summary",
        ),
        sa.Index("ix_grievances_status_due", "status", "due_at"),
        sa.Index("ix_grievances_worker_created", "worker_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    grievance_number: Mapped[str] = mapped_column(sa.String(40), unique=True, nullable=False)
    worker_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), nullable=False
    )
    claim_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), index=True
    )
    payment_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_transactions.id")
    )
    # The payment event (a row of the append-only ledger) the worker is raising this about.
    ledger_event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_event_ledger.id"), index=True
    )
    category: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=GrievanceStatus.OPEN.value,
        server_default=GrievanceStatus.OPEN.value,
    )
    channel: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    language: Mapped[str | None] = mapped_column(sa.String(16))
    description: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # Link to the prototype's complaint and receipt so old records stay traceable.
    legacy_complaint_id: Mapped[str | None] = mapped_column(sa.String(120), unique=True)
    legacy_receipt_id: Mapped[str | None] = mapped_column(sa.String(120), index=True)
    assigned_to_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id"), index=True
    )
    assigned_role: Mapped[str | None] = mapped_column(sa.String(32))
    priority: Mapped[str] = mapped_column(
        sa.String(8), nullable=False, default=GrievancePriority.NORMAL.value,
        server_default=GrievancePriority.NORMAL.value,
    )
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    escalation_level: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    resolution_summary: Mapped[str | None] = mapped_column(sa.Text)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    feedback_rating: Mapped[int | None] = mapped_column(sa.SmallInteger)
    feedback_comment: Mapped[str | None] = mapped_column(sa.Text)
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(120), unique=True)


class GrievanceEvent(Base):
    """Comment, assignment, escalation, resolution... Append-only."""

    __tablename__ = "grievance_events"
    __table_args__ = (
        check_in("event_type", GrievanceEventType, "event_type_valid"),
        check_in("from_status", GrievanceStatus, "from_status_valid"),
        check_in("to_status", GrievanceStatus, "to_status_valid"),
        check_in("actor_role", Role, "actor_role_valid"),
        sa.CheckConstraint(
            "event_type <> 'comment' OR comment IS NOT NULL", name="comment_has_text"
        ),
        sa.Index("ix_grievance_events_grievance_created", "grievance_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("grievances.id"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    actor_role: Mapped[str | None] = mapped_column(sa.String(32))
    from_status: Mapped[str | None] = mapped_column(sa.String(12))
    to_status: Mapped[str | None] = mapped_column(sa.String(12))
    comment: Mapped[str | None] = mapped_column(sa.Text)
    audit_event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("audit_events.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )
