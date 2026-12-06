"""Closed vocabularies for the platform database.

Every column that stores one of these values carries a CHECK constraint generated from
the enum, so the database (not only the application) rejects an unknown value. Adding a
value therefore needs a migration, which is deliberate: these vocabularies describe a
payment process and should not change by accident.
"""

from enum import StrEnum


class Role(StrEnum):
    ASHA = "asha"
    ANM = "anm"
    BCPM = "bcpm"  # block-level BCPM/BPM data entry and processing
    MOIC = "moic"
    BAM = "bam"
    DISTRICT_OFFICER = "district_officer"
    STATE_OFFICER = "state_officer"
    ADMIN = "admin"


class AuditOutcome(StrEnum):
    SUCCESS = "success"
    DENIED = "denied"
    FAILURE = "failure"


class SessionKind(StrEnum):
    API = "api"
    DASHBOARD = "dashboard"


# --- Workers and activities ----------------------------------------------------------
class RegistrationStatus(StrEnum):
    PENDING = "pending"
    REGISTERED = "registered"
    SUSPENDED = "suspended"
    DEREGISTERED = "deregistered"


class BankVerificationStatus(StrEnum):
    UNVERIFIED = "unverified"
    PENDING = "pending"
    VERIFIED = "verified"
    FAILED = "failed"


class ActivityType(StrEnum):
    MATERNAL_HEALTH = "maternal_health"
    ANTENATAL_CARE = "antenatal_care"
    INSTITUTIONAL_DELIVERY = "institutional_delivery"
    POSTNATAL_CARE = "postnatal_care"
    CHILD_HEALTH = "child_health"
    IMMUNIZATION = "immunization"
    FAMILY_PLANNING = "family_planning"
    COMMUNITY_HEALTH = "community_health"
    NATIONAL_PROGRAMME = "national_programme"
    OTHER_APPROVED = "other_approved"


class ActivitySource(StrEnum):
    OFFICIAL_API = "official_api"
    OFFICIAL_CSV = "official_csv"
    MANUAL_ENTRY = "manual_entry"
    EXTERNAL_CONNECTOR = "external_connector"
    OFFLINE_SYNC = "offline_sync"


class ActivityVerificationStatus(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    REJECTED = "rejected"
    NEEDS_EVIDENCE = "needs_evidence"


# --- Incentive heads and rates -------------------------------------------------------
class ConfigStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"


class RateType(StrEnum):
    PER_UNIT = "per_unit"
    PER_VISIT = "per_visit"
    FLAT_MONTHLY = "flat_monthly"


class RateSource(StrEnum):
    # OFFICIAL needs a source reference. SAMPLE_ONLY and ADMIN_CONFIGURED results must
    # never be presented to a worker as an official entitlement.
    OFFICIAL = "official"
    SAMPLE_ONLY = "sample_only"
    ADMIN_CONFIGURED = "admin_configured"


# --- Claims, verification, approval --------------------------------------------------
class ClaimSource(StrEnum):
    ASHA_SUBMITTED = "asha_submitted"
    VOUCHER_CSV = "voucher_csv"
    CONNECTOR = "connector"
    SYSTEM_GENERATED = "system_generated"


class ClaimStatus(StrEnum):
    CLAIM_CREATED = "claim_created"
    SUBMITTED = "submitted"
    ANM_VERIFICATION_PENDING = "anm_verification_pending"
    ANM_VERIFIED = "anm_verified"
    BCPM_ENTRY_PENDING = "bcpm_entry_pending"
    BCPM_VERIFIED = "bcpm_verified"
    MOIC_APPROVAL_PENDING = "moic_approval_pending"
    MOIC_APPROVED = "moic_approved"
    RETURNED_FOR_CORRECTION = "returned_for_correction"
    REJECTED = "rejected"
    BAM_PROCESSING_PENDING = "bam_processing_pending"
    PAYMENT_BATCH_CREATED = "payment_batch_created"
    SENT_TO_FAMS = "sent_to_fams"
    FAMS_ACCEPTED = "fams_accepted"
    SENT_TO_PFMS = "sent_to_pfms"
    PFMS_ACCEPTED = "pfms_accepted"
    PAYMENT_PROCESSING = "payment_processing"
    BANK_SUCCESS = "bank_success"
    BANK_FAILURE = "bank_failure"
    PAYMENT_RETURNED = "payment_returned"
    RECONCILIATION_PENDING = "reconciliation_pending"
    RECONCILED = "reconciled"
    CLOSED = "closed"


# These states describe something that happened in a government or banking system.
# An approver inside this application must never be able to set them by decision; they
# may only follow an event from an authoritative source (see PaymentStatusEvent).
EXTERNALLY_EVIDENCED_CLAIM_STATUSES = frozenset(
    {
        ClaimStatus.FAMS_ACCEPTED,
        ClaimStatus.PFMS_ACCEPTED,
        ClaimStatus.PAYMENT_PROCESSING,
        ClaimStatus.BANK_SUCCESS,
        ClaimStatus.BANK_FAILURE,
        ClaimStatus.PAYMENT_RETURNED,
    }
)
# Everything else is an internal workflow state of this application.
INTERNAL_CLAIM_STATUSES = frozenset(ClaimStatus) - EXTERNALLY_EVIDENCED_CLAIM_STATUSES


class ClaimItemStatus(StrEnum):
    ACTIVE = "active"
    CANCELLED = "cancelled"


class VerificationType(StrEnum):
    ACTIVITY_EVIDENCE = "activity_evidence"
    VOUCHER = "voucher"
    BANK_DETAILS = "bank_details"
    AMOUNT = "amount"


class VerificationDecision(StrEnum):
    VERIFIED = "verified"
    REJECTED = "rejected"
    RETURNED = "returned"
    EVIDENCE_REQUESTED = "evidence_requested"


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    RETURN_FOR_CORRECTION = "return_for_correction"
    REQUEST_EVIDENCE = "request_evidence"
    RESUBMIT = "resubmit"
    ESCALATE = "escalate"
    REOPEN = "reopen"


# --- Payments ------------------------------------------------------------------------
class SourceMode(StrEnum):
    MOCK = "mock"
    FILE_IMPORT = "file_import"
    LIVE = "live"


class BatchStatus(StrEnum):
    DRAFT = "draft"
    CREATED = "created"
    SENT = "sent"
    ACCEPTED = "accepted"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TransactionKind(StrEnum):
    PAYMENT = "payment"
    REVERSAL = "reversal"


class TransactionStatus(StrEnum):
    CREATED = "created"
    SUBMITTED = "submitted"
    PROCESSING = "processing"
    SUCCESS = "success"
    FAILED = "failed"
    RETURNED = "returned"
    REVERSED = "reversed"


class ConfirmationSource(StrEnum):
    """Who vouches that money reached the account. NONE means nobody does.

    BANK_RESPONSE / PFMS_RESPONSE are only possible through a live official connector.
    ATTESTED_FILE_IMPORT is an authorised officer vouching for an imported export.
    RECONCILIATION is an approved reconciliation against such a source.
    """

    NONE = "none"
    BANK_RESPONSE = "bank_response"
    PFMS_RESPONSE = "pfms_response"
    ATTESTED_FILE_IMPORT = "attested_file_import"
    RECONCILIATION = "reconciliation"


class TransactionReconciliationStatus(StrEnum):
    PENDING = "pending"
    MATCHED = "matched"
    MISMATCH = "mismatch"
    RESOLVED = "resolved"


class PaymentEventType(StrEnum):
    BATCH_CREATED = "batch_created"
    SENT_TO_FAMS = "sent_to_fams"
    FAMS_ACCEPTED = "fams_accepted"
    FAMS_REJECTED = "fams_rejected"
    SENT_TO_PFMS = "sent_to_pfms"
    PFMS_ACCEPTED = "pfms_accepted"
    PFMS_REJECTED = "pfms_rejected"
    PAYMENT_PROCESSING = "payment_processing"
    BANK_SUCCESS = "bank_success"
    BANK_FAILURE = "bank_failure"
    PAYMENT_RETURNED = "payment_returned"
    PAYMENT_REVERSED = "payment_reversed"


class ReconciliationRecordStatus(StrEnum):
    PENDING = "pending"
    MATCHED = "matched"
    AMOUNT_MISMATCH = "amount_mismatch"
    MISSING_IN_SOURCE = "missing_in_source"
    MISSING_INTERNAL = "missing_internal"
    RESOLVED = "resolved"


# --- Grievances ----------------------------------------------------------------------
class GrievanceCategory(StrEnum):
    MISSING_PAYMENT = "missing_payment"
    PARTIAL_PAYMENT = "partial_payment"
    REJECTED_CLAIM = "rejected_claim"
    INCORRECT_WORKER_INFO = "incorrect_worker_info"
    BANK_VALIDATION = "bank_validation"
    DELAYED_APPROVAL = "delayed_approval"
    OTHER = "other"


class GrievanceStatus(StrEnum):
    DRAFT = "draft"
    OPEN = "open"
    ASSIGNED = "assigned"
    IN_REVIEW = "in_review"
    ESCALATED = "escalated"
    RESOLVED = "resolved"
    CLOSED = "closed"
    REOPENED = "reopened"


class GrievanceChannel(StrEnum):
    WHATSAPP_VOICE = "whatsapp_voice"
    WHATSAPP_TEXT = "whatsapp_text"
    WEB = "web"
    OFFICER_ENTRY = "officer_entry"
    IMPORT = "import"


class GrievancePriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class GrievanceEventType(StrEnum):
    CREATED = "created"
    ASSIGNED = "assigned"
    COMMENT = "comment"
    STATUS_CHANGE = "status_change"
    ESCALATED = "escalated"
    RESOLVED = "resolved"
    CLOSED = "closed"
    REOPENED = "reopened"
    FEEDBACK = "feedback"


# --- Integrations --------------------------------------------------------------------
class IntegrationDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class IntegrationStatus(StrEnum):
    STARTED = "started"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"


# --- Government integration layer (V3) --------------------------------------------------
class ConnectorStatus(StrEnum):
    """Where a government connector stands. Only the first three never touch the outside."""

    NOT_CONFIGURED = "not_configured"
    DOCUMENTATION_PENDING = "documentation_pending"
    AUTHORIZATION_PENDING = "authorization_pending"
    CONFIGURED = "configured"
    SANDBOX_CONNECTED = "sandbox_connected"
    PRODUCTION_CONNECTED = "production_connected"
    SYNC_FAILED = "sync_failed"
    DEGRADED = "degraded"
    DISABLED = "disabled"


class CredentialKind(StrEnum):
    API_KEY = "api_key"
    HMAC_SECRET = "hmac_secret"
    OAUTH_CLIENT = "oauth_client"
    CERTIFICATE = "certificate"


class IdentityMappingStatus(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    CONFLICTED = "conflicted"  # two records claim one identifier; a person must resolve it
    SUPERSEDED = "superseded"  # replaced by a later mapping (for example after a transfer)
    REJECTED = "rejected"


class FacilityMappingStatus(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    CONFLICTED = "conflicted"
    SUPERSEDED = "superseded"


class LedgerEventType(StrEnum):
    """What a source reported. Never what this application decided."""

    ACTIVITY_REPORTED = "activity_reported"
    CLAIM_SUBMITTED = "claim_submitted"
    CLAIM_VERIFIED = "claim_verified"
    CLAIM_APPROVED = "claim_approved"
    CLAIM_REJECTED = "claim_rejected"
    SENT_TO_PAYMENT_SYSTEM = "sent_to_payment_system"
    PAYMENT_PROCESSING = "payment_processing"
    PAYMENT_SUCCESS = "payment_success"
    PAYMENT_FAILED = "payment_failed"
    PAYMENT_RETURNED = "payment_returned"
    PAYMENT_REVERSED = "payment_reversed"
    RECONCILED = "reconciled"
    STATUS_OBSERVED = "status_observed"
    CORRECTION = "correction"


class VerificationResult(StrEnum):
    UNVERIFIED = "unverified"
    SCHEMA_VALID = "schema_valid"
    SIGNATURE_VALID = "signature_valid"
    ATTESTED = "attested"
    REJECTED = "rejected"


class ExternalRecordStatus(StrEnum):
    RECEIVED = "received"
    MAPPED = "mapped"
    UNMAPPED = "unmapped"
    REJECTED = "rejected"


class PaymentReconciliationStatus(StrEnum):
    MATCHED = "matched"
    AMOUNT_MISMATCH = "amount_mismatch"
    MISSING_EXTERNAL = "missing_external"
    MISSING_INTERNAL = "missing_internal"
    DUPLICATE = "duplicate"
    UNRESOLVED = "unresolved"
    RESOLVED = "resolved"


class ErrorSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class WebhookStatus(StrEnum):
    RECEIVED = "received"
    VERIFIED = "verified"
    REJECTED = "rejected"
    PROCESSED = "processed"


class SyncJobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"  # failed this attempt; will be retried at run_after
    DEAD = "dead"  # retries exhausted; an item is in the dead-letter queue


class DeadLetterStatus(StrEnum):
    OPEN = "open"
    REPLAYED = "replayed"
    DISCARDED = "discarded"


class ReviewStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


# --- Photo claims --------------------------------------------------------------------
class PhotoSubmissionStatus(StrEnum):
    RECEIVED = "received"  # stored, not yet read
    AWAITING_CONFIRMATION = "awaiting_confirmation"  # read and checked, waiting for the ASHA's yes or no
    INCOMPLETE = "incomplete"  # the checks stopped it; the ASHA is asked to send a better photo
    READ_FAILED = "read_failed"  # the reader timed out or returned nothing usable
    DECLINED = "declined"  # the ASHA said no; nothing was recorded
    CONFIRMED = "confirmed"  # the ASHA said yes and a claim was made
    FAILED = "failed"  # the claim could not be made; nothing was recorded
    SUPERSEDED = "superseded"  # a newer photo replaced it before the ASHA answered
    EXPIRED = "expired"  # the ASHA did not answer in time


class FormAliasSource(StrEnum):
    ADMIN_CONFIGURED = "admin_configured"
