"""Photo claims: the stored photo and what was read from it, and the activity alias table."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, TimestampMixin, UTCDateTime, check_in, uuid_pk
from ..enums import ConfigStatus, FormAliasSource, PhotoSubmissionStatus


class PhotoClaimSubmission(TimestampMixin, Base):
    """One photographed form. The photo and the read result are Fernet-encrypted; they are
    cleared when `retain_until` passes and the row stays (it links the claim to its message).
    `message_id` is unique per channel, so a message the channel delivers twice is one row."""

    __tablename__ = "photo_claim_submissions"
    __table_args__ = (
        sa.UniqueConstraint("channel", "message_id"),
        check_in("status", PhotoSubmissionStatus, "status_valid"),
        sa.CheckConstraint("channel IN ('whatsapp', 'demo-bot')", name="channel_valid"),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('ok', 'review', 'incomplete')", name="verdict_valid"
        ),
        sa.Index("ix_photo_claim_submissions_worker_status", "worker_id", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    channel: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    message_id: Mapped[str] = mapped_column(sa.String(128), nullable=False)
    confirm_message_id: Mapped[str | None] = mapped_column(sa.String(128))
    worker_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        sa.String(24), nullable=False, default=PhotoSubmissionStatus.RECEIVED.value,
        server_default=PhotoSubmissionStatus.RECEIVED.value,
    )
    verdict: Mapped[str | None] = mapped_column(sa.String(12))
    period_year: Mapped[int | None] = mapped_column(sa.Integer)
    period_month: Mapped[int | None] = mapped_column(sa.Integer)
    reader: Mapped[str | None] = mapped_column(sa.String(16))
    # "demo" when any rate used was a demo rate; "verified" otherwise. Shown to every reader.
    rate_basis: Mapped[str | None] = mapped_column(sa.String(16))
    media_type: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    photo_sha256: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    encrypted_photo: Mapped[bytes | None] = mapped_column(sa.LargeBinary)
    encrypted_result: Mapped[bytes | None] = mapped_column(sa.LargeBinary)
    claim_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), index=True
    )
    retain_until: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    purged_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class FormActivityAlias(TimestampMixin, Base):
    """A name an ASHA or the reader may use for a form activity, mapped to the form's serial
    (A1 to A74). Only an active row approved by a person is used; a name that matches two
    serials is refused instead of guessed."""

    __tablename__ = "form_activity_aliases"
    __table_args__ = (
        sa.UniqueConstraint("alias", "serial"),
        check_in("status", ConfigStatus, "status_valid"),
        check_in("source_type", FormAliasSource, "source_type_valid"),
        sa.CheckConstraint(
            "status = 'draft' OR (approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)",
            name="active_needs_approval",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    alias: Mapped[str] = mapped_column(sa.String(120), nullable=False, index=True)
    serial: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    source_type: Mapped[str] = mapped_column(
        sa.String(20), nullable=False, default=FormAliasSource.ADMIN_CONFIGURED.value,
        server_default=FormAliasSource.ADMIN_CONFIGURED.value,
    )
    status: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=ConfigStatus.DRAFT.value,
        server_default=ConfigStatus.DRAFT.value,
    )
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
