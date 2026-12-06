"""Ordered notification outbox for WhatsApp photo-claim status updates."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, UTCDateTime, uuid_pk


class PhotoClaimNotice(Base):
    __tablename__ = "photo_claim_notices"
    __table_args__ = (
        sa.UniqueConstraint("worker_id", "sequence", name="uq_photo_claim_notice_sequence"),
        sa.CheckConstraint("sequence > 0", name="sequence_positive"),
        sa.Index("ix_photo_claim_notices_delivery", "worker_id", "delivered_at", "sequence"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    worker_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), nullable=False
    )
    intake_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("photo_intakes.id"), nullable=False
    )
    claim_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    status: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=sa.func.now()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
