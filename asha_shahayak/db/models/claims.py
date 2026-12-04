"""Claims, claim items, verification records and approval history."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import (
    Base,
    JSONType,
    TimestampMixin,
    UTCDateTime,
    check_in,
    non_negative,
    utcnow,
    uuid_pk,
)
from ..enums import (
    ApprovalDecision,
    ClaimItemStatus,
    ClaimSource,
    ClaimStatus,
    Role,
    VerificationDecision,
    VerificationType,
)


class Claim(TimestampMixin, Base):
    """A worker's monthly incentive claim.

    Amounts are integer paise. A NULL amount means "not determined yet", which is
    different from zero. paid_amount_paise only ever counts confirmed payments.
    """

    __tablename__ = "claims"
    __table_args__ = (
        check_in("status", ClaimStatus, "status_valid"),
        check_in("claim_source", ClaimSource, "claim_source_valid"),
        sa.CheckConstraint("period_month BETWEEN 1 AND 12", name="period_month_valid"),
        sa.CheckConstraint("period_year BETWEEN 2000 AND 2100", name="period_year_valid"),
        non_negative("calculated_amount_paise"),
        non_negative("submitted_amount_paise"),
        non_negative("eligible_amount_paise"),
        non_negative("verified_amount_paise"),
        non_negative("approved_amount_paise"),
        non_negative("paid_amount_paise"),
        sa.Index("ix_claims_worker_period", "worker_id", "period_year", "period_month"),
        sa.Index("ix_claims_state_status", "state_code", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    claim_number: Mapped[str] = mapped_column(sa.String(40), unique=True, nullable=False)
    worker_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), nullable=False
    )
    state_code: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    period_year: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    period_month: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    claim_source: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(32), nullable=False, default=ClaimStatus.CLAIM_CREATED.value,
        server_default=ClaimStatus.CLAIM_CREATED.value,
    )
    status_changed_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )
    calculated_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    submitted_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    eligible_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    verified_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    approved_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    paid_amount_paise: Mapped[int] = mapped_column(
        sa.BigInteger, nullable=False, default=0, server_default="0"
    )
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Replaying a submission with the same key returns the original claim.
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(120), unique=True)
    # Optimistic concurrency: a stale write fails instead of overwriting a newer one.
    version: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=1, server_default="1"
    )
    __mapper_args__ = {"version_id_col": version}


class ClaimItem(TimestampMixin, Base):
    __tablename__ = "claim_items"
    __table_args__ = (
        check_in("status", ClaimItemStatus, "status_valid"),
        sa.CheckConstraint("quantity >= 1", name="quantity_positive"),
        non_negative("unit_rate_paise"),
        non_negative("calculated_amount_paise"),
        non_negative("eligible_amount_paise"),
        non_negative("verified_amount_paise"),
        non_negative("approved_amount_paise"),
        # An amount must say how it was worked out: not NULL, and not an empty shell.
        sa.CheckConstraint(
            "CAST(calculation_evidence AS TEXT) NOT IN ('{}', '[]', 'null', '')",
            name="evidence_not_empty",
        ),
        # The same activity can be paid under the same head only once.
        sa.Index(
            "uq_claim_items_active_activity_head",
            "activity_id",
            "incentive_head_id",
            unique=True,
            postgresql_where=sa.text("status = 'active' AND activity_id IS NOT NULL"),
            sqlite_where=sa.text("status = 'active' AND activity_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    claim_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), nullable=False, index=True
    )
    activity_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("activities.id"), index=True
    )
    incentive_head_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("incentive_heads.id"), nullable=False
    )
    rate_card_version_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("rate_card_versions.id"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    unit_rate_paise: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    calculated_amount_paise: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    eligible_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    verified_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    approved_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    # False when the rate came from a SAMPLE_ONLY or admin-configured card.
    is_official_rate: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    # How the amount was worked out: formula, rate version, rules applied. Required.
    calculation_evidence: Mapped[dict] = mapped_column(JSONType, nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=ClaimItemStatus.ACTIVE.value,
        server_default=ClaimItemStatus.ACTIVE.value,
    )


class VerificationRecord(Base):
    """One verifier's decision. Append-only (database triggers)."""

    __tablename__ = "verification_records"
    __table_args__ = (
        check_in("verification_type", VerificationType, "verification_type_valid"),
        check_in("decision", VerificationDecision, "decision_valid"),
        check_in("verifier_role", Role, "verifier_role_valid"),
        non_negative("verified_amount_paise"),
        sa.CheckConstraint(
            "claim_id IS NOT NULL OR claim_item_id IS NOT NULL OR activity_id IS NOT NULL",
            name="has_subject",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    claim_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), index=True
    )
    claim_item_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("claim_items.id"), index=True
    )
    activity_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("activities.id"), index=True
    )
    verifier_user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id"), nullable=False
    )
    verifier_role: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    verification_type: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    decision: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    verified_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    evidence_ref: Mapped[str | None] = mapped_column(sa.String(255))
    remarks: Mapped[str | None] = mapped_column(sa.Text)
    audit_event_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("audit_events.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )


class ApprovalHistory(Base):
    """Every workflow decision on a claim. Append-only (database triggers)."""

    __tablename__ = "approval_history"
    __table_args__ = (
        check_in("decision", ApprovalDecision, "decision_valid"),
        check_in("approver_role", Role, "approver_role_valid"),
        check_in("previous_status", ClaimStatus, "previous_status_valid"),
        check_in("new_status", ClaimStatus, "new_status_valid"),
        # A rejection or return must say why; the worker can see the reason.
        sa.CheckConstraint(
            "decision NOT IN ('reject', 'return_for_correction') OR reason IS NOT NULL",
            name="negative_decision_needs_reason",
        ),
        sa.Index("ix_approval_history_claim_created", "claim_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    claim_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), nullable=False
    )
    workflow_stage: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    approver_user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id"), nullable=False
    )
    approver_role: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    decision: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    previous_status: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    new_status: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    reason: Mapped[str | None] = mapped_column(sa.String(255))
    remarks: Mapped[str | None] = mapped_column(sa.Text)
    evidence_ref: Mapped[str | None] = mapped_column(sa.String(255))
    audit_event_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("audit_events.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )
