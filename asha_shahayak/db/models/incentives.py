"""Incentive heads, approved activity mappings and versioned rate cards."""

import uuid
from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, TimestampMixin, UTCDateTime, check_in, non_negative, uuid_pk
from ..enums import ActivityType, ConfigStatus, RateSource, RateType


class IncentiveHead(TimestampMixin, Base):
    __tablename__ = "incentive_heads"
    __table_args__ = (sa.UniqueConstraint("state_code", "code"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    code: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    scheme_code: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    # "ALL" marks a head defined for every state; a state code scopes it to that state.
    state_code: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.Text)
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )


class ActivityHeadMapping(TimestampMixin, Base):
    """Which activity type is paid under which head, and on whose authority.

    An eKavach (or any) activity is never assumed to be payable. It maps to a head only
    through a row here that cites a government order and has been approved by a person.
    """

    __tablename__ = "activity_head_mappings"
    __table_args__ = (
        sa.UniqueConstraint("incentive_head_id", "activity_type", "effective_from"),
        check_in("activity_type", ActivityType, "activity_type_valid"),
        check_in("status", ConfigStatus, "status_valid"),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from", name="dates_ordered"
        ),
        sa.CheckConstraint(
            "status = 'draft' OR (approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)",
            name="active_needs_approval",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    incentive_head_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("incentive_heads.id"), nullable=False, index=True
    )
    activity_type: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    authority_ref: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    effective_from: Mapped[date] = mapped_column(sa.Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(sa.Date)
    status: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=ConfigStatus.DRAFT.value,
        server_default=ConfigStatus.DRAFT.value,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class RateCardVersion(TimestampMixin, Base):
    """One immutable rate for one head. A change is a new version, never an edit.

    Database triggers refuse to change the economic columns once a version has left
    DRAFT, so a claim that already used a version can always be explained later.
    """

    __tablename__ = "rate_card_versions"
    __table_args__ = (
        sa.UniqueConstraint("incentive_head_id", "version_no"),
        check_in("rate_type", RateType, "rate_type_valid"),
        check_in("source_type", RateSource, "source_type_valid"),
        check_in("status", ConfigStatus, "status_valid"),
        non_negative("rate_amount_paise"),
        sa.CheckConstraint("version_no >= 1", name="version_positive"),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from", name="dates_ordered"
        ),
        sa.CheckConstraint(
            "source_type <> 'official' OR source_ref IS NOT NULL",
            name="official_needs_source_ref",
        ),
        sa.CheckConstraint(
            "status = 'draft' OR (approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)",
            name="active_needs_approval",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    incentive_head_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("incentive_heads.id"), nullable=False, index=True
    )
    version_no: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    # Money is stored as integer paise everywhere in the platform tables.
    rate_amount_paise: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    rate_type: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    effective_from: Mapped[date] = mapped_column(sa.Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(sa.Date)
    source_type: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    source_ref: Mapped[str | None] = mapped_column(sa.String(255))
    status: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=ConfigStatus.DRAFT.value,
        server_default=ConfigStatus.DRAFT.value,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
