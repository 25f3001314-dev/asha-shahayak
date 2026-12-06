"""Payment batches, transactions, status events and reconciliation.

The central rule of this module, enforced by CHECK constraints rather than by convention:
approval, submission to a payment system and money reaching an account are different
facts. A transaction is only ever "confirmed" when a named source vouches for it, and a
mock source can never vouch for anything.
"""

import uuid
from datetime import date, datetime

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
    BatchStatus,
    ConfirmationSource,
    PaymentEventType,
    ReconciliationRecordStatus,
    SourceMode,
    TransactionKind,
    TransactionReconciliationStatus,
    TransactionStatus,
)


class PaymentBatch(TimestampMixin, Base):
    __tablename__ = "payment_batches"
    __table_args__ = (
        check_in("status", BatchStatus, "status_valid"),
        check_in("source_mode", SourceMode, "source_mode_valid"),
        non_negative("total_amount_paise"),
        sa.CheckConstraint("transaction_count >= 0", name="count_non_negative"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    batch_number: Mapped[str] = mapped_column(sa.String(40), unique=True, nullable=False)
    state_code: Mapped[str] = mapped_column(sa.String(8), nullable=False, index=True)
    source_mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(24), nullable=False, default=BatchStatus.DRAFT.value,
        server_default=BatchStatus.DRAFT.value,
    )
    payment_file_date: Mapped[date | None] = mapped_column(sa.Date)
    file_sha256: Mapped[str | None] = mapped_column(sa.String(64))
    total_amount_paise: Mapped[int] = mapped_column(
        sa.BigInteger, nullable=False, default=0, server_default="0"
    )
    transaction_count: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    fams_reference: Mapped[str | None] = mapped_column(sa.String(120))
    pfms_reference: Mapped[str | None] = mapped_column(sa.String(120))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(120), unique=True)


class PaymentTransaction(TimestampMixin, Base):
    """One attempt to pay (or one reversal of a payment) against a claim.

    A claim may have several: partial payments, retries after failure, reversals.
    """

    __tablename__ = "payment_transactions"
    __table_args__ = (
        sa.UniqueConstraint("source_mode", "transaction_reference"),
        check_in("kind", TransactionKind, "kind_valid"),
        check_in("status", TransactionStatus, "status_valid"),
        check_in("source_mode", SourceMode, "source_mode_valid"),
        check_in("confirmation_source", ConfirmationSource, "confirmation_source_valid"),
        check_in(
            "reconciliation_status",
            TransactionReconciliationStatus,
            "reconciliation_status_valid",
        ),
        sa.CheckConstraint("amount_paise > 0", name="amount_positive"),
        non_negative("approved_amount_paise"),
        non_negative("submitted_amount_paise"),
        sa.CheckConstraint(
            "(kind = 'reversal') = (reverses_transaction_id IS NOT NULL)",
            name="reversal_links_original",
        ),
        # --- "Approved" is not "paid" -------------------------------------------------
        sa.CheckConstraint(
            "status <> 'success' OR confirmation_source <> 'none'",
            name="success_needs_confirmation",
        ),
        sa.CheckConstraint(
            "source_mode <> 'mock' OR confirmation_source = 'none'",
            name="mock_never_confirmed",
        ),
        sa.CheckConstraint(
            "confirmation_source <> 'attested_file_import' OR source_mode = 'file_import'",
            name="attestation_needs_file_import",
        ),
        sa.CheckConstraint(
            "confirmation_source NOT IN ('bank_response', 'pfms_response') "
            "OR source_mode = 'live'",
            name="official_response_needs_live",
        ),
        sa.CheckConstraint(
            "confirmation_source <> 'attested_file_import' OR confirmed_by_user_id IS NOT NULL",
            name="attestation_names_person",
        ),
        sa.CheckConstraint(
            "confirmation_source = 'none' OR confirmed_at IS NOT NULL",
            name="confirmation_has_time",
        ),
        sa.Index("ix_payment_transactions_claim_status", "claim_id", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_batches.id"), index=True
    )
    claim_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), nullable=False
    )
    worker_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=TransactionKind.PAYMENT.value,
        server_default=TransactionKind.PAYMENT.value,
    )
    reverses_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_transactions.id")
    )
    amount_paise: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    # Snapshots taken when the payment was created, for later reconciliation.
    approved_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    submitted_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=TransactionStatus.CREATED.value,
        server_default=TransactionStatus.CREATED.value,
    )
    source_mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    confirmation_source: Mapped[str] = mapped_column(
        sa.String(24), nullable=False, default=ConfirmationSource.NONE.value,
        server_default=ConfirmationSource.NONE.value,
    )
    confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    transaction_reference: Mapped[str | None] = mapped_column(sa.String(120))
    pfms_reference: Mapped[str | None] = mapped_column(sa.String(120))
    fams_reference: Mapped[str | None] = mapped_column(sa.String(120))
    payment_file_date: Mapped[date | None] = mapped_column(sa.Date)
    processing_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    response_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    bank_response: Mapped[dict | None] = mapped_column(JSONType)
    failure_code: Mapped[str | None] = mapped_column(sa.String(60))
    failure_reason: Mapped[str | None] = mapped_column(sa.Text)
    reconciliation_status: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=TransactionReconciliationStatus.PENDING.value,
        server_default=TransactionReconciliationStatus.PENDING.value,
    )
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(120), unique=True)


class PaymentStatusEvent(Base):
    """What a payment system or a person reported, and when. Append-only."""

    __tablename__ = "payment_status_events"
    __table_args__ = (
        sa.UniqueConstraint("source", "external_event_id"),
        check_in("event_type", PaymentEventType, "event_type_valid"),
        check_in("source_mode", SourceMode, "source_mode_valid"),
        sa.CheckConstraint(
            "transaction_id IS NOT NULL OR batch_id IS NOT NULL OR claim_id IS NOT NULL",
            name="has_subject",
        ),
        sa.CheckConstraint(
            "source_mode <> 'mock' OR NOT is_authoritative", name="mock_not_authoritative"
        ),
        sa.CheckConstraint(
            "NOT is_authoritative OR source_mode <> 'file_import' "
            "OR attested_by_user_id IS NOT NULL",
            name="file_import_needs_attester",
        ),
        sa.Index("ix_payment_status_events_transaction", "transaction_id", "recorded_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_transactions.id")
    )
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_batches.id"), index=True
    )
    claim_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), index=True
    )
    event_type: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    source: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    source_mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    is_authoritative: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    attested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    # Idempotency: the same event from the same source is recorded once.
    external_event_id: Mapped[str | None] = mapped_column(sa.String(160))
    occurred_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    recorded_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )
    failure_code: Mapped[str | None] = mapped_column(sa.String(60))
    failure_reason: Mapped[str | None] = mapped_column(sa.Text)
    payload: Mapped[dict | None] = mapped_column(JSONType)
    integration_log_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_logs.id")
    )


class ReconciliationRecord(TimestampMixin, Base):
    __tablename__ = "reconciliation_records"
    __table_args__ = (
        check_in("status", ReconciliationRecordStatus, "status_valid"),
        sa.CheckConstraint(
            "batch_id IS NOT NULL OR transaction_id IS NOT NULL OR claim_id IS NOT NULL",
            name="has_subject",
        ),
        non_negative("expected_amount_paise"),
        non_negative("observed_amount_paise"),
        sa.Index("ix_reconciliation_records_status", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_batches.id"), index=True
    )
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_transactions.id"), index=True
    )
    claim_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), index=True
    )
    expected_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    observed_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    # observed - expected; negative means the source shows less than we expected.
    difference_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    status: Mapped[str] = mapped_column(
        sa.String(20), nullable=False, default=ReconciliationRecordStatus.PENDING.value,
        server_default=ReconciliationRecordStatus.PENDING.value,
    )
    source: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    source_reference: Mapped[str | None] = mapped_column(sa.String(255))
    reconciled_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    reconciled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    notes: Mapped[str | None] = mapped_column(sa.Text)
    integration_log_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_logs.id")
    )
