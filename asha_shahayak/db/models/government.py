"""Government integration layer tables (V3).

Every table here carries `state_code`; queries go through
`government_integration.access.StateScope`, which filters on it. None of these tables
holds Aadhaar, phone numbers or full bank details. Identifiers a person could be
identified by (beneficiary ID, PFMS beneficiary code) are stored as a keyed hash plus a
masked display form. Secrets are stored only as ciphertext (Fernet) or as a reference.
"""

import uuid
from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base, JSONType, TimestampMixin, UTCDateTime, check_in, utcnow, uuid_pk
from ..enums import (
    ConnectorStatus,
    CredentialKind,
    ErrorSeverity,
    ExternalRecordStatus,
    FacilityMappingStatus,
    IdentityMappingStatus,
    IntegrationStatus,
    LedgerEventType,
    DeadLetterStatus,
    PaymentReconciliationStatus,
    ReviewStatus,
    SyncJobStatus,
    SourceMode,
    VerificationResult,
    WebhookStatus,
)


def _state() -> Mapped[str]:
    return mapped_column(sa.String(8), nullable=False, index=True)


def _created() -> Mapped[datetime]:
    return mapped_column(
        UTCDateTime, nullable=False, default=utcnow, server_default=sa.func.now()
    )


class IntegrationConnector(TimestampMixin, Base):
    """One connector for one state. The row is the only source of its status."""

    __tablename__ = "integration_connectors"
    __table_args__ = (
        sa.UniqueConstraint("state_code", "connector_code"),
        check_in("status", ConnectorStatus, "status_valid"),
        check_in("mode", SourceMode, "mode_valid"),
        # A live connection needs written authorisation and a person who recorded it.
        sa.CheckConstraint(
            "status NOT IN ('sandbox_connected', 'production_connected') OR "
            "(mode = 'live' AND authorization_reference IS NOT NULL "
            "AND authorized_by_user_id IS NOT NULL)",
            name="connected_needs_authorization",
        ),
        # Never PRODUCTION_CONNECTED without a successful, authorised production test.
        sa.CheckConstraint(
            "status <> 'production_connected' OR "
            "(production_test_passed_at IS NOT NULL AND production_test_evidence IS NOT NULL)",
            name="production_needs_passed_test",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_code: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    system_name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(24),
        nullable=False,
        default=ConnectorStatus.NOT_CONFIGURED.value,
        server_default=ConnectorStatus.NOT_CONFIGURED.value,
    )
    status_reason: Mapped[str | None] = mapped_column(sa.Text)
    authorization_reference: Mapped[str | None] = mapped_column(sa.String(160))
    authorized_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    production_test_passed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    production_test_evidence: Mapped[str | None] = mapped_column(sa.String(160))
    enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    last_health_ok: Mapped[bool | None] = mapped_column(sa.Boolean)
    last_health_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_health_detail: Mapped[str | None] = mapped_column(sa.String(240))


class ConnectorStatusHistory(Base):
    """Every status transition. Append-only."""

    __tablename__ = "connector_status_history"
    __table_args__ = (
        check_in("new_status", ConnectorStatus, "new_status_valid"),
        sa.Index("ix_connector_status_history_connector", "connector_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_connectors.id"), nullable=False
    )
    previous_status: Mapped[str | None] = mapped_column(sa.String(24))
    new_status: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    reason: Mapped[str | None] = mapped_column(sa.Text)
    evidence_reference: Mapped[str | None] = mapped_column(sa.String(160))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("users.id"))
    occurred_at: Mapped[datetime] = _created()


class ConnectorCredentialMetadata(TimestampMixin, Base):
    """Describes a credential. The secret itself is ciphertext or an external reference,
    and no API returns either."""

    __tablename__ = "connector_credentials_metadata"
    __table_args__ = (
        sa.UniqueConstraint("connector_id", "name"),
        check_in("kind", CredentialKind, "kind_valid"),
        sa.CheckConstraint(
            "encrypted_secret IS NOT NULL OR secret_ref IS NOT NULL", name="has_secret_source"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_connectors.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    kind: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    # Name of an environment variable or secret-store key. Never the secret.
    secret_ref: Mapped[str | None] = mapped_column(sa.String(120))
    encrypted_secret: Mapped[bytes | None] = mapped_column(sa.LargeBinary)
    # Short keyed fingerprint so an operator can tell two secrets apart without seeing one.
    fingerprint: Mapped[str | None] = mapped_column(sa.String(16))
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    rotated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )


class ConnectorSyncRun(Base):
    """One synchronisation attempt. Links to the `integration_logs` row that records the
    operation itself, so counts and errors live in one place and the run adds the
    retry and cursor state that integration_logs does not have."""

    __tablename__ = "connector_sync_runs"
    __table_args__ = (
        check_in("status", IntegrationStatus, "status_valid"),
        sa.CheckConstraint("attempt >= 1", name="attempt_positive"),
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at", name="times_ordered"
        ),
        sa.Index("ix_connector_sync_runs_connector", "connector_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_connectors.id"), nullable=False
    )
    integration_log_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_logs.id")
    )
    operation: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    status: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    attempt: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=1, server_default="1"
    )
    started_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    next_retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    cursor_before: Mapped[str | None] = mapped_column(sa.String(240))
    cursor_after: Mapped[str | None] = mapped_column(sa.String(240))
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
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(120), unique=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("users.id"))


class ConnectorSyncCursor(TimestampMixin, Base):
    __tablename__ = "connector_sync_cursors"
    __table_args__ = (sa.UniqueConstraint("connector_id", "stream"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_connectors.id"), nullable=False
    )
    stream: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    cursor_value: Mapped[str | None] = mapped_column(sa.String(240))
    watermark_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ExternalSystemReference(Base):
    """An identifier an external system uses for one of our records (claim, batch,
    transaction, worker). Lets us find our record from a source reference and back."""

    __tablename__ = "external_system_references"
    __table_args__ = (
        sa.UniqueConstraint("state_code", "system_name", "ref_type", "external_ref"),
        sa.CheckConstraint(
            "entity_type IN ('claim', 'payment_batch', 'payment_transaction', 'worker', "
            "'activity')",
            name="entity_type_valid",
        ),
        check_in("source_mode", SourceMode, "source_mode_valid"),
        sa.Index("ix_external_system_references_entity", "entity_type", "entity_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    system_name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    ref_type: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    external_ref: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    entity_type: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, nullable=False)
    source_mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    created_at: Mapped[datetime] = _created()


class WorkerIdentityMapping(TimestampMixin, Base):
    """Which identifiers, in which systems, belong to one worker, and for how long.

    Systems do not share worker identifiers, so nothing is assumed: a mapping is a
    recorded claim with its basis. A second mapping that claims an identifier already
    held is stored as CONFLICTED and linked to the first; it is never merged by code.
    A transfer ends the old mapping (valid_to) and starts a new one that points back.
    """

    __tablename__ = "worker_identity_mappings"
    __table_args__ = (
        check_in("status", IdentityMappingStatus, "status_valid"),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from", name="validity_ordered"
        ),
        sa.CheckConstraint(
            "status <> 'conflicted' OR conflict_with_id IS NOT NULL", name="conflict_linked"
        ),
        sa.CheckConstraint(
            "status <> 'active' OR internal_worker_id IS NOT NULL", name="active_needs_worker"
        ),
        sa.Index("ix_worker_identity_mappings_asha", "state_code", "asha_id"),
        sa.Index("ix_worker_identity_mappings_gov", "state_code", "government_worker_id"),
        sa.Index("ix_worker_identity_mappings_beneficiary", "state_code", "beneficiary_hash"),
        sa.Index("ix_worker_identity_mappings_pfms", "state_code", "pfms_code_hash"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    internal_worker_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), index=True
    )
    asha_id: Mapped[str | None] = mapped_column(sa.String(40))
    government_worker_id: Mapped[str | None] = mapped_column(sa.String(60))
    source_system: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    beneficiary_hash: Mapped[str | None] = mapped_column(sa.String(64))
    beneficiary_masked: Mapped[str | None] = mapped_column(sa.String(24))
    pfms_code_hash: Mapped[str | None] = mapped_column(sa.String(64))
    pfms_code_masked: Mapped[str | None] = mapped_column(sa.String(24))
    facility_code: Mapped[str | None] = mapped_column(sa.String(40))
    hfr_id: Mapped[str | None] = mapped_column(sa.String(40))
    district_code: Mapped[str | None] = mapped_column(sa.String(32))
    block_code: Mapped[str | None] = mapped_column(sa.String(32))
    phc_code: Mapped[str | None] = mapped_column(sa.String(40))
    subcentre_code: Mapped[str | None] = mapped_column(sa.String(40))
    status: Mapped[str] = mapped_column(
        sa.String(12),
        nullable=False,
        default=IdentityMappingStatus.PROPOSED.value,
        server_default=IdentityMappingStatus.PROPOSED.value,
    )
    match_basis: Mapped[str | None] = mapped_column(sa.String(160))
    valid_from: Mapped[date] = mapped_column(sa.Date, nullable=False)
    valid_to: Mapped[date | None] = mapped_column(sa.Date)
    conflict_with_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("worker_identity_mappings.id")
    )
    conflict_reason: Mapped[str | None] = mapped_column(sa.String(240))
    transferred_from_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("worker_identity_mappings.id")
    )
    verified_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )


class FacilityIdentityMapping(TimestampMixin, Base):
    __tablename__ = "facility_identity_mappings"
    __table_args__ = (
        check_in("status", FacilityMappingStatus, "status_valid"),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from", name="validity_ordered"
        ),
        sa.CheckConstraint(
            "status <> 'conflicted' OR conflict_with_id IS NOT NULL", name="conflict_linked"
        ),
        sa.Index("ix_facility_identity_mappings_code", "state_code", "facility_code"),
        sa.Index("ix_facility_identity_mappings_hfr", "state_code", "hfr_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    facility_code: Mapped[str | None] = mapped_column(sa.String(40))
    hfr_id: Mapped[str | None] = mapped_column(sa.String(40))
    facility_name: Mapped[str | None] = mapped_column(sa.String(160))
    district_code: Mapped[str | None] = mapped_column(sa.String(32))
    block_code: Mapped[str | None] = mapped_column(sa.String(32))
    phc_code: Mapped[str | None] = mapped_column(sa.String(40))
    subcentre_code: Mapped[str | None] = mapped_column(sa.String(40))
    source_system: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(12),
        nullable=False,
        default=FacilityMappingStatus.PROPOSED.value,
        server_default=FacilityMappingStatus.PROPOSED.value,
    )
    valid_from: Mapped[date] = mapped_column(sa.Date, nullable=False)
    valid_to: Mapped[date | None] = mapped_column(sa.Date)
    conflict_with_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("facility_identity_mappings.id")
    )


class ExternalActivityRecord(Base):
    """An activity as an external system reported it. Kept apart from our own `activities`
    so a source can never silently overwrite what the worker or ANM recorded."""

    __tablename__ = "external_activity_records"
    __table_args__ = (
        sa.UniqueConstraint("state_code", "source_system", "external_id", "payload_hash"),
        check_in("status", ExternalRecordStatus, "status_valid"),
        check_in("source_mode", SourceMode, "source_mode_valid"),
        sa.CheckConstraint("source_mode <> 'mock' OR is_synthetic", name="mock_is_synthetic"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    source_system: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    external_id: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    worker_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("workers.id"), index=True
    )
    activity_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("activities.id"))
    activity_code: Mapped[str | None] = mapped_column(sa.String(60))
    performed_on: Mapped[date | None] = mapped_column(sa.Date)
    external_status: Mapped[str | None] = mapped_column(sa.String(80))
    status: Mapped[str] = mapped_column(
        sa.String(10),
        nullable=False,
        default=ExternalRecordStatus.RECEIVED.value,
        server_default=ExternalRecordStatus.RECEIVED.value,
    )
    payload_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    normalized: Mapped[dict | None] = mapped_column(JSONType)
    source_mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("connector_sync_runs.id")
    )
    received_at: Mapped[datetime] = _created()


class ExternalClaimRecord(Base):
    __tablename__ = "external_claim_records"
    __table_args__ = (
        sa.UniqueConstraint("state_code", "source_system", "external_claim_ref", "payload_hash"),
        check_in("status", ExternalRecordStatus, "status_valid"),
        check_in("source_mode", SourceMode, "source_mode_valid"),
        sa.CheckConstraint("source_mode <> 'mock' OR is_synthetic", name="mock_is_synthetic"),
        sa.CheckConstraint("amount_paise IS NULL OR amount_paise >= 0", name="amount_non_negative"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    source_system: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    external_claim_ref: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    claim_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("claims.id"), index=True
    )
    worker_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("workers.id"))
    scheme_code: Mapped[str | None] = mapped_column(sa.String(60))
    incentive_head_code: Mapped[str | None] = mapped_column(sa.String(60))
    amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    external_status: Mapped[str | None] = mapped_column(sa.String(80))
    status: Mapped[str] = mapped_column(
        sa.String(10),
        nullable=False,
        default=ExternalRecordStatus.RECEIVED.value,
        server_default=ExternalRecordStatus.RECEIVED.value,
    )
    payload_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    normalized: Mapped[dict | None] = mapped_column(JSONType)
    source_mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("connector_sync_runs.id")
    )
    received_at: Mapped[datetime] = _created()


class PaymentEventLedger(Base):
    """Immutable history of what external systems reported about a payment.

    Append-only (triggers). A wrong event is answered by a CORRECTION event that points
    at it, never by editing it. This ledger records observations and gives no authority:
    whether a transaction counts as paid is still decided by `payment_status_events` and
    the `payment_transactions` rules, which a ledger row can link to but not replace.
    """

    __tablename__ = "payment_event_ledger"
    __table_args__ = (
        sa.UniqueConstraint("idempotency_key"),
        check_in("event_type", LedgerEventType, "event_type_valid"),
        check_in("verification_result", VerificationResult, "verification_valid"),
        check_in("source_mode", SourceMode, "source_mode_valid"),
        sa.CheckConstraint(
            "worker_id IS NOT NULL OR claim_id IS NOT NULL OR payment_batch_id IS NOT NULL "
            "OR external_reference IS NOT NULL",
            name="has_subject",
        ),
        sa.CheckConstraint(
            "(event_type = 'correction') = (correction_of_event_id IS NOT NULL)",
            name="correction_links_event",
        ),
        # A synthetic event can never look verified or attested.
        sa.CheckConstraint(
            "NOT is_synthetic OR verification_result = 'unverified'",
            name="synthetic_never_verified",
        ),
        sa.CheckConstraint("source_mode <> 'mock' OR is_synthetic", name="mock_is_synthetic"),
        sa.Index("ix_payment_event_ledger_claim", "claim_id", "received_at"),
        sa.Index("ix_payment_event_ledger_worker", "worker_id", "received_at"),
        sa.Index("ix_payment_event_ledger_state", "state_code", "received_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    worker_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("workers.id"))
    claim_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("claims.id"))
    payment_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_batches.id")
    )
    payment_status_event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_status_events.id")
    )
    external_system: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    external_reference: Mapped[str | None] = mapped_column(sa.String(160))
    event_type: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(sa.String(80))
    new_status: Mapped[str | None] = mapped_column(sa.String(80))
    source_timestamp: Mapped[datetime | None] = mapped_column(UTCDateTime)
    received_at: Mapped[datetime] = _created()
    verification_result: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default="unverified", server_default="unverified"
    )
    source_payload_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(sa.String(64))
    idempotency_key: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    actor_identity: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    source_mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    correction_of_event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_event_ledger.id")
    )
    correction_reason: Mapped[str | None] = mapped_column(sa.String(240))
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("connector_sync_runs.id")
    )


class IntegrationRawPayload(Base):
    """Encrypted raw payload for a ledger or webhook event, with a retention date.

    This table is deliberately not append-only: when `retain_until` passes the row is
    deleted, and the ledger keeps only the payload hash."""

    __tablename__ = "integration_raw_payloads"
    __table_args__ = (
        sa.CheckConstraint(
            "ledger_event_id IS NOT NULL OR webhook_event_id IS NOT NULL", name="has_owner"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    ledger_event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_event_ledger.id"), index=True
    )
    webhook_event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_webhook_events.id"), index=True
    )
    encrypted_payload: Mapped[bytes] = mapped_column(sa.LargeBinary, nullable=False)
    payload_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    retain_until: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    created_at: Mapped[datetime] = _created()


class PaymentReconciliationRecord(TimestampMixin, Base):
    """Comparison of what we expected with what an external system reported. Links to the
    existing `reconciliation_records` for payment-level reconciliation instead of repeating it."""

    __tablename__ = "payment_reconciliation_records"
    __table_args__ = (
        check_in("status", PaymentReconciliationStatus, "status_valid"),
        sa.CheckConstraint(
            "expected_amount_paise IS NULL OR expected_amount_paise >= 0", name="expected_non_negative"
        ),
        sa.CheckConstraint(
            "observed_amount_paise IS NULL OR observed_amount_paise >= 0", name="observed_non_negative"
        ),
        sa.Index("ix_payment_reconciliation_records_claim", "claim_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    claim_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("claims.id"))
    worker_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("workers.id"))
    external_claim_record_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("external_claim_records.id")
    )
    ledger_event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_event_ledger.id")
    )
    reconciliation_record_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("reconciliation_records.id")
    )
    expected_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    observed_amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    mismatch_note: Mapped[str | None] = mapped_column(sa.String(240))
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class IntegrationErrorLog(Base):
    """One row per error, with a sanitised message and no payload. Append-only."""

    __tablename__ = "integration_error_logs"
    __table_args__ = (
        check_in("severity", ErrorSeverity, "severity_valid"),
        sa.Index("ix_integration_error_logs_state", "state_code", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_connectors.id")
    )
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("connector_sync_runs.id")
    )
    integration_log_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_logs.id")
    )
    error_code: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    severity: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default="error", server_default="error"
    )
    message: Mapped[str] = mapped_column(sa.Text, nullable=False)
    retryable: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    correlation_id: Mapped[str | None] = mapped_column(sa.String(64))
    occurred_at: Mapped[datetime] = _created()


class IntegrationWebhookEvent(Base):
    """A verified-or-rejected inbound call. The raw body is in `integration_raw_payloads`.
    The replay key makes a repeated delivery recognisable."""

    __tablename__ = "integration_webhook_events"
    __table_args__ = (
        sa.UniqueConstraint("state_code", "connector_code", "replay_key"),
        check_in("status", WebhookStatus, "status_valid"),
        sa.CheckConstraint(
            "status <> 'verified' OR signature_valid", name="verified_needs_signature"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_code: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    replay_key: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    signature_valid: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    status: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    source_timestamp: Mapped[datetime | None] = mapped_column(UTCDateTime)
    received_at: Mapped[datetime] = _created()
    payload_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(sa.String(64))
    ledger_event_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_event_ledger.id")
    )
    reject_reason: Mapped[str | None] = mapped_column(sa.String(160))


class StateConnectorConfiguration(TimestampMixin, Base):
    """Non-secret settings for one state's connector: endpoint reference names, timeouts,
    schedule, field-mapping version. Keys that look like secrets are refused by the service."""

    __tablename__ = "state_connector_configurations"
    __table_args__ = (
        sa.UniqueConstraint("state_code", "connector_code", "version"),
        sa.CheckConstraint("version >= 1", name="version_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_code: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    version: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1, server_default="1")
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    settings: Mapped[dict] = mapped_column(JSONType, nullable=False)
    workflow_stages: Mapped[list | None] = mapped_column(JSONType)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id")
    )


class SchemeMapping(TimestampMixin, Base):
    """Maps a state's scheme and incentive head codes to ours."""

    __tablename__ = "scheme_mappings"
    __table_args__ = (
        sa.UniqueConstraint("state_code", "source_system", "external_scheme_code", "external_head_code", "valid_from"),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from", name="validity_ordered"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    source_system: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    scheme_code: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    incentive_head_code: Mapped[str | None] = mapped_column(sa.String(60))
    incentive_head_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("incentive_heads.id")
    )
    external_scheme_code: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    external_head_code: Mapped[str] = mapped_column(
        sa.String(60), nullable=False, default="", server_default=""
    )
    valid_from: Mapped[date] = mapped_column(sa.Date, nullable=False)
    valid_to: Mapped[date | None] = mapped_column(sa.Date)


class DataProvenanceRecord(Base):
    """Where one imported field came from. Written for every field an import sets. Append-only."""

    __tablename__ = "data_provenance_records"
    __table_args__ = (
        check_in("source_mode", SourceMode, "source_mode_valid"),
        sa.Index("ix_data_provenance_records_entity", "entity_type", "entity_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    entity_type: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, nullable=False)
    field_name: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    source_system: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    source_mode: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    source_field: Mapped[str | None] = mapped_column(sa.String(120))
    source_record_ref: Mapped[str | None] = mapped_column(sa.String(160))
    source_payload_hash: Mapped[str | None] = mapped_column(sa.String(64))
    transformation: Mapped[str | None] = mapped_column(sa.String(160))
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("connector_sync_runs.id")
    )
    imported_by: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    imported_at: Mapped[datetime] = _created()


class PaymentEventDetail(Base):
    """The matchable facts of one ledger event (amount, references, period, date).

    Kept beside the ledger row because the ledger is append-only and has no amount column.
    One row per ledger event at most, also append-only."""

    __tablename__ = "payment_event_details"
    __table_args__ = (
        sa.UniqueConstraint("ledger_event_id"),
        sa.CheckConstraint("amount_paise IS NULL OR amount_paise >= 0", name="amount_non_negative"),
        sa.Index("ix_payment_event_details_claim_ref", "state_code", "external_claim_ref"),
        sa.Index("ix_payment_event_details_txn", "state_code", "external_transaction_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    ledger_event_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_event_ledger.id"), nullable=False
    )
    amount_paise: Mapped[int | None] = mapped_column(sa.BigInteger)
    asha_id: Mapped[str | None] = mapped_column(sa.String(40))
    external_claim_ref: Mapped[str | None] = mapped_column(sa.String(160))
    external_transaction_id: Mapped[str | None] = mapped_column(sa.String(160))
    pfms_reference: Mapped[str | None] = mapped_column(sa.String(160))
    batch_reference: Mapped[str | None] = mapped_column(sa.String(160))
    period_year: Mapped[int | None] = mapped_column(sa.Integer)
    period_month: Mapped[int | None] = mapped_column(sa.Integer)
    transaction_date: Mapped[date | None] = mapped_column(sa.Date)


class SyncJob(Base):
    """A unit of background work in the database-backed job queue (no extra infrastructure).

    Workers claim the oldest due job; a job whose lease expired is put back. Retries use
    exponential backoff (`run_after`); a job out of attempts is DEAD and has a dead-letter item."""

    __tablename__ = "sync_jobs"
    __table_args__ = (
        check_in("status", SyncJobStatus, "status_valid"),
        sa.CheckConstraint("attempt >= 0 AND max_attempts >= 1", name="attempts_valid"),
        sa.Index("ix_sync_jobs_due", "status", "run_after"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_connectors.id"), nullable=False
    )
    job_type: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    stream: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default="queued", server_default="queued"
    )
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=5, server_default="5")
    run_after: Mapped[datetime] = _created()
    locked_by: Mapped[str | None] = mapped_column(sa.String(80))
    locked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    params: Mapped[dict | None] = mapped_column(JSONType)
    last_error: Mapped[str | None] = mapped_column(sa.String(240))
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class DeadLetterItem(Base):
    """A record or job that could not be processed. Nothing is dropped: it waits here for a
    person to replay or discard it, with the reason."""

    __tablename__ = "dead_letter_items"
    __table_args__ = (
        check_in("status", DeadLetterStatus, "status_valid"),
        sa.CheckConstraint(
            "status = 'open' OR (resolved_by_user_id IS NOT NULL AND resolution_reason IS NOT NULL)",
            name="resolution_recorded",
        ),
        sa.Index("ix_dead_letter_items_state", "state_code", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    connector_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("integration_connectors.id"), nullable=False
    )
    sync_job_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("sync_jobs.id"))
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("connector_sync_runs.id")
    )
    item_key: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    reason_code: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    reason: Mapped[str] = mapped_column(sa.String(240), nullable=False)
    encrypted_payload: Mapped[bytes | None] = mapped_column(sa.LargeBinary)
    payload_hash: Mapped[str | None] = mapped_column(sa.String(64))
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default="open", server_default="open"
    )
    created_at: Mapped[datetime] = _created()
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    resolution_reason: Mapped[str | None] = mapped_column(sa.String(240))


class ReconciliationReviewItem(Base):
    """A match the engine would not decide. Waits for an authorised person, who must give a
    reason. Deciding changes this row and the reconciliation record, and writes an audit event."""

    __tablename__ = "reconciliation_review_items"
    __table_args__ = (
        check_in("status", ReviewStatus, "status_valid"),
        sa.CheckConstraint(
            "status = 'open' OR (decided_by_user_id IS NOT NULL AND decision_reason IS NOT NULL "
            "AND decided_at IS NOT NULL)",
            name="decision_recorded",
        ),
        sa.UniqueConstraint("ledger_event_id"),
        sa.Index("ix_reconciliation_review_items_state", "state_code", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    state_code: Mapped[str] = _state()
    reconciliation_record_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_reconciliation_records.id"), nullable=False
    )
    ledger_event_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("payment_event_ledger.id"), nullable=False
    )
    reason_code: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    candidates: Mapped[list | None] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default="open", server_default="open"
    )
    decision: Mapped[str | None] = mapped_column(sa.String(16))
    decision_reason: Mapped[str | None] = mapped_column(sa.String(240))
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = _created()
