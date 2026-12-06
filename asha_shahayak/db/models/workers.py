"""Worker registry and activity registry."""

import uuid
from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, TimestampMixin, UTCDateTime, check_in, uuid_pk
from ..enums import (
    ActivitySource,
    ActivityType,
    ActivityVerificationStatus,
    BankVerificationStatus,
    RegistrationStatus,
)


class Worker(TimestampMixin, Base):
    """An ASHA worker. Holds no Aadhaar number, no phone number and no full bank account.

    The mobile number is kept as a salted hash plus a masked display form. Bank details
    are an approved verification reference and a masked account, never credentials.
    """

    __tablename__ = "workers"
    __table_args__ = (
        sa.UniqueConstraint("state_code", "asha_id"),
        check_in("registration_status", RegistrationStatus, "registration_status_valid"),
        check_in("bank_verification_status", BankVerificationStatus, "bank_status_valid"),
        sa.Index("ix_workers_geography", "state_code", "district_code", "block_code"),
        sa.Index("ix_workers_mobile_hash", "mobile_hash"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()  # internal ID; never reuse the ASHA ID as a key
    asha_id: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    full_name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    state_code: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    district_code: Mapped[str | None] = mapped_column(sa.String(32))
    block_code: Mapped[str | None] = mapped_column(sa.String(32))
    phc_code: Mapped[str | None] = mapped_column(sa.String(64))
    subcentre_code: Mapped[str | None] = mapped_column(sa.String(64))
    village_code: Mapped[str | None] = mapped_column(sa.String(64))
    assigned_anm_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id"), index=True
    )
    assigned_bcpm_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id"), index=True
    )
    registration_status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=RegistrationStatus.PENDING.value,
        server_default=RegistrationStatus.PENDING.value,
    )
    mobile_hash: Mapped[str | None] = mapped_column(sa.String(64))
    mobile_masked: Mapped[str | None] = mapped_column(sa.String(20))
    bank_verification_status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=BankVerificationStatus.UNVERIFIED.value,
        server_default=BankVerificationStatus.UNVERIFIED.value,
    )
    bank_verification_ref: Mapped[str | None] = mapped_column(sa.String(120))
    bank_account_masked: Mapped[str | None] = mapped_column(sa.String(40))
    bank_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )


class Activity(TimestampMixin, Base):
    """A field activity. This is evidence of work, not a payment claim.

    A recorded activity does not become payable by itself: a claim item needs an
    approved activity-to-head mapping and an active rate (see ActivityHeadMapping).
    """

    __tablename__ = "activities"
    __table_args__ = (
        sa.UniqueConstraint("source_system", "external_ref"),
        check_in("activity_type", ActivityType, "activity_type_valid"),
        check_in("source_system", ActivitySource, "source_system_valid"),
        check_in("verification_status", ActivityVerificationStatus, "verification_valid"),
        sa.CheckConstraint("period_month BETWEEN 1 AND 12", name="period_month_valid"),
        sa.CheckConstraint("period_year BETWEEN 2000 AND 2100", name="period_year_valid"),
        sa.CheckConstraint(
            "duplicate_of_id IS NULL OR duplicate_of_id <> id", name="not_own_duplicate"
        ),
        sa.Index("ix_activities_worker_period", "worker_id", "period_year", "period_month"),
        sa.Index("ix_activities_verification_status", "verification_status"),
        # One canonical row per real-world activity. A second source reporting the same
        # activity is stored with duplicate_of_id set, so its evidence is kept but it can
        # never be paid twice.
        sa.Index(
            "uq_activities_dedup_canonical",
            "dedup_key",
            unique=True,
            postgresql_where=sa.text("duplicate_of_id IS NULL"),
            sqlite_where=sa.text("duplicate_of_id IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    worker_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), nullable=False
    )
    activity_type: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    activity_date: Mapped[date | None] = mapped_column(sa.Date)
    # Reporting period (the month the work is reported under). Two integers rather than a
    # "YYYY-MM" string, because only range checks on integers are portable and airtight.
    period_year: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    period_month: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=1, server_default="1"
    )
    beneficiary_ref: Mapped[str | None] = mapped_column(sa.String(120))  # opaque reference
    source_system: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    # Lower number wins when sources disagree. Set from configuration at insert time.
    source_priority: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=100, server_default="100"
    )
    external_ref: Mapped[str | None] = mapped_column(sa.String(160))
    dedup_key: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    duplicate_of_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("activities.id"), index=True
    )
    verification_status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=ActivityVerificationStatus.UNVERIFIED.value,
        server_default=ActivityVerificationStatus.UNVERIFIED.value,
    )
    evidence_ref: Mapped[str | None] = mapped_column(sa.String(255))
