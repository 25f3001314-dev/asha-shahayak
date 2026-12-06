"""Importing this package registers every table on Base.metadata (Alembic needs that)."""

from .claims import ApprovalHistory, Claim, ClaimItem, VerificationRecord
from .government import (
    ConnectorCredentialMetadata,
    ConnectorStatusHistory,
    ConnectorSyncCursor,
    ConnectorSyncRun,
    DataProvenanceRecord,
    DeadLetterItem,
    ExternalActivityRecord,
    ExternalClaimRecord,
    ExternalSystemReference,
    FacilityIdentityMapping,
    IntegrationConnector,
    IntegrationErrorLog,
    IntegrationRawPayload,
    IntegrationWebhookEvent,
    PaymentEventDetail,
    PaymentEventLedger,
    PaymentReconciliationRecord,
    ReconciliationReviewItem,
    SchemeMapping,
    StateConnectorConfiguration,
    SyncJob,
    WorkerIdentityMapping,
)
from .grievances import Grievance, GrievanceEvent
from .identity import AuditEvent, AuthSession, User
from .incentives import ActivityHeadMapping, IncentiveHead, RateCardVersion
from .integrations import IntegrationLog
from .payments import (
    PaymentBatch,
    PaymentStatusEvent,
    PaymentTransaction,
    ReconciliationRecord,
)
from .photo_claim_notice import PhotoClaimNotice
from .photo_intake import PhotoIntake
from .workers import Activity, Worker

__all__ = [
    "ConnectorCredentialMetadata",
    "ConnectorStatusHistory",
    "ConnectorSyncCursor",
    "ConnectorSyncRun",
    "DataProvenanceRecord",
    "DeadLetterItem",
    "ExternalActivityRecord",
    "ExternalClaimRecord",
    "ExternalSystemReference",
    "FacilityIdentityMapping",
    "IntegrationConnector",
    "IntegrationErrorLog",
    "IntegrationRawPayload",
    "IntegrationWebhookEvent",
    "PaymentEventDetail",
    "PaymentEventLedger",
    "PaymentReconciliationRecord",
    "ReconciliationReviewItem",
    "SchemeMapping",
    "StateConnectorConfiguration",
    "SyncJob",
    "WorkerIdentityMapping",
    "Activity",
    "ActivityHeadMapping",
    "ApprovalHistory",
    "AuditEvent",
    "AuthSession",
    "Claim",
    "ClaimItem",
    "Grievance",
    "GrievanceEvent",
    "IncentiveHead",
    "IntegrationLog",
    "PaymentBatch",
    "PaymentStatusEvent",
    "PaymentTransaction",
    "PhotoClaimNotice",
    "PhotoIntake",
    "RateCardVersion",
    "ReconciliationRecord",
    "User",
    "VerificationRecord",
    "Worker",
]
