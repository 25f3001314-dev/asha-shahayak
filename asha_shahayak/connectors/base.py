"""The connector contract: how payment information gets into the platform.

Every external system (BCPM MIS, FAMS, PFMS, a bank, eKavach) is reached through a
Connector, and every connector runs in exactly one mode:

  MOCK         synthetic data for demonstration. Never authoritative. Never.
  FILE_IMPORT  an export a person with the authority to do so uploads. It becomes
               authoritative only when a named officer attests it.
  LIVE         an officially approved API. Nothing in this repository implements one, and
               asking for it raises LiveModeUnavailable instead of returning anything.

A connector returns normalised PaymentStatusRecords. It never writes to the database;
ingest.py validates the records and records them, so the rules about what counts as a
confirmed payment live in one place.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, ClassVar, Iterable

from ..db.enums import ConfirmationSource, PaymentEventType, SourceMode, TransactionStatus


class ConnectorError(Exception):
    """A connector could not do what was asked. The message is safe to log and show."""

    code = "connector_error"


class NotSupported(ConnectorError):
    code = "not_supported"


class LiveModeUnavailable(ConnectorError):
    code = "live_mode_unavailable"


class InvalidFile(ConnectorError):
    code = "invalid_file"


@dataclass(frozen=True)
class PaymentStatusRecord:
    """One payment fact reported by a source, in the platform's own vocabulary.

    `claim_number` and/or `transaction_reference` say which payment it is about. Amounts
    are integer paise. Nothing here is trusted until ingest validates it.
    """

    event_type: PaymentEventType
    external_event_id: str
    claim_number: str | None = None
    transaction_reference: str | None = None
    batch_number: str | None = None
    amount_paise: int | None = None
    occurred_at: datetime | None = None
    payment_file_date: date | None = None
    pfms_reference: str | None = None
    fams_reference: str | None = None
    failure_code: str | None = None
    failure_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)  # the source row, secrets removed

    @property
    def is_success(self) -> bool:
        return self.event_type is PaymentEventType.BANK_SUCCESS

    @property
    def resulting_status(self) -> TransactionStatus | None:
        """What this event does to a transaction's status, or None if it doesn't."""
        return {
            PaymentEventType.PAYMENT_PROCESSING: TransactionStatus.PROCESSING,
            PaymentEventType.BANK_SUCCESS: TransactionStatus.SUCCESS,
            PaymentEventType.BANK_FAILURE: TransactionStatus.FAILED,
            PaymentEventType.PAYMENT_RETURNED: TransactionStatus.RETURNED,
            PaymentEventType.PAYMENT_REVERSED: TransactionStatus.REVERSED,
        }.get(self.event_type)


@dataclass(frozen=True)
class HealthReport:
    ok: bool
    mode: SourceMode
    detail: str


class Connector(ABC):
    """Base class. A subclass fixes its `name`, its `mode`, and overrides what it supports."""

    name: ClassVar[str]
    mode: ClassVar[SourceMode]
    #: True only for a LIVE connector to an official system whose own response is the
    #: authority. No connector in this repository sets it: MOCK never can, and FILE_IMPORT
    #: needs a named officer to attest the file.
    self_authenticating: ClassVar[bool] = False
    #: What a self-authenticating connector's confirmations are recorded as.
    confirmation_source: ClassVar[ConfirmationSource] = ConfirmationSource.NONE

    @abstractmethod
    def health_check(self) -> HealthReport:
        """Is the connector usable? Must not need credentials a mock/file mode lacks."""

    def authenticate(self) -> None:
        """Open a session with the external system. Mock and file modes have none."""

    def fetch_payment_status(self, **options: Any) -> Iterable[PaymentStatusRecord]:
        raise NotSupported(f"{self.name} does not provide payment status")

    # The rest of the StateConnector contract. Implemented by a connector only when the
    # external system really offers it; otherwise it says so rather than returning nothing.
    def fetch_workers(self, **options: Any) -> Iterable[Any]:
        raise NotSupported(f"{self.name} does not provide workers")

    def fetch_activities(self, **options: Any) -> Iterable[Any]:
        raise NotSupported(f"{self.name} does not provide activities")

    def fetch_claims(self, **options: Any) -> Iterable[Any]:
        raise NotSupported(f"{self.name} does not provide claims")

    def fetch_approvals(self, **options: Any) -> Iterable[Any]:
        raise NotSupported(f"{self.name} does not provide approvals")

    def fetch_payment_batches(self, **options: Any) -> Iterable[Any]:
        raise NotSupported(f"{self.name} does not provide payment batches")

    def fetch_payment_responses(self, **options: Any) -> Iterable[Any]:
        raise NotSupported(f"{self.name} does not provide payment responses")

    def fetch_facility_mappings(self, **options: Any) -> Iterable[Any]:
        raise NotSupported(f"{self.name} does not provide facility mappings")

    def validate_incoming_data(self, payload: Any, **options: Any) -> Any:
        raise NotSupported(f"{self.name} cannot validate incoming data")

    def normalize_response(self, payload: Any, **options: Any) -> Any:
        raise NotSupported(f"{self.name} cannot normalize responses")

    def synchronize(self, **options: Any) -> Any:
        raise NotSupported(f"{self.name} cannot synchronize")

    def get_last_sync_status(self, **options: Any) -> Any:
        raise NotSupported(f"{self.name} keeps no sync status")

    def submit_authorized_records(self, records: Iterable[Any]) -> Any:
        raise NotSupported(f"{self.name} cannot submit records")

    def reconcile_payments(self, **options: Any) -> Any:
        raise NotSupported(f"{self.name} cannot reconcile payments")
