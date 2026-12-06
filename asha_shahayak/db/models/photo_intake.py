"""Encrypted WhatsApp photo intake metadata."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, UTCDateTime, uuid_pk


class PhotoIntake(Base):
    """A sender-bound document intake; only ciphertext and non-content metadata persist."""

    __tablename__ = "photo_intakes"
    __table_args__ = (
        sa.UniqueConstraint("external_message_id", name="uq_photo_intakes_message"),
        sa.CheckConstraint(
            "status IN ('received', 'processing', 'incomplete', 'review', "
            "'confirmation_pending', 'cancelled', 'claim_created', 'failed')",
            name="status_valid",
        ),
        sa.CheckConstraint("byte_size > 0", name="byte_size_positive"),
        sa.Index("ix_photo_intakes_worker_status", "worker_id", "status"),
        sa.Index("ix_photo_intakes_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    external_message_id: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    worker_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), nullable=False
    )
    claim_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), nullable=True
    )
    mime_type: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    byte_size: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    content_sha256: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    document_ciphertext: Mapped[bytes | None] = mapped_column(sa.LargeBinary)
    extraction_ciphertext: Mapped[bytes | None] = mapped_column(sa.LargeBinary)
    status: Mapped[str] = mapped_column(sa.String(32), nullable=False, default="received")
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=sa.func.now()
    )
