"""Importing this package registers every table on Base.metadata (Alembic needs that)."""

from .claims import ApprovalHistory, Claim, ClaimItem, VerificationRecord
from .government import (
    ConnectorCredentialMetadata,
    ConnectorStatusHistory,
    ConnectorSyncCursor,
    ConnectorSyncRun,
    DataProvenanceRecord,
    ExternalActivityRecord,
    ExternalClaimRecord,
    ExternalSystemReference,
    FacilityIdentityMapping,
    IntegrationConnector,
    IntegrationErrorLog,
    IntegrationRawPayload,
    IntegrationWebhookEvent,
    PaymentEventLedger,
    PaymentReconciliationRecord,
    SchemeMapping,
    StateConnectorConfiguration,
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
from .workers import Activity, Worker

__all__ = [
    "ConnectorCredentialMetadata",
    "ConnectorStatusHistory",
    "ConnectorSyncCursor",
    "ConnectorSyncRun",
    "DataProvenanceRecord",
    "ExternalActivityRecord",
    "ExternalClaimRecord",
    "ExternalSystemReference",
    "FacilityIdentityMapping",
    "IntegrationConnector",
    "IntegrationErrorLog",
    "IntegrationRawPayload",
    "IntegrationWebhookEvent",
    "PaymentEventLedger",
    "PaymentReconciliationRecord",
    "SchemeMapping",
    "StateConnectorConfiguration",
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
    "RateCardVersion",
    "ReconciliationRecord",
    "User",
    "VerificationRecord",
    "Worker",
]
