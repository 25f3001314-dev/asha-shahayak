"""Bank / payment response adapter (stages 7 to 10 as a feed reports them).

File mode reads the platform's existing payment-status CSV template (connectors/file_import.py)
and maps each row to a ledger event. Mock mode wraps the existing mock connector. Neither is
authoritative: only a file attested by a named officer is recorded as attested, and LIVE mode
is AUTHORIZATION_PENDING. This adapter never initiates, changes or confirms a payment.
"""

from typing import Any, ClassVar

from ...connectors.base import HealthReport, InvalidFile, PaymentStatusRecord
from ...connectors.file_import import FilePaymentStatusConnector
from ...connectors.mock import MockPaymentConnector
from ...db.enums import LedgerEventType, PaymentEventType, SourceMode
from ..contracts.canonical import PaymentContract, SourceInfo
from ..tracking.event_store import ObservedEvent
from .base import MOCK_NOTICE, UpAdapter

SYSTEM = "up_bank_response"
_MAP: dict[PaymentEventType, tuple[LedgerEventType, str | None]] = {
    PaymentEventType.BATCH_CREATED: (LedgerEventType.STATUS_OBSERVED, None),
    PaymentEventType.SENT_TO_FAMS: (LedgerEventType.SENT_TO_PAYMENT_SYSTEM, None),
    PaymentEventType.FAMS_ACCEPTED: (LedgerEventType.STATUS_OBSERVED, "fams_accepted"),
    PaymentEventType.FAMS_REJECTED: (LedgerEventType.STATUS_OBSERVED, "fams_rejected"),
    PaymentEventType.SENT_TO_PFMS: (LedgerEventType.SENT_TO_PAYMENT_SYSTEM, None),
    PaymentEventType.PFMS_ACCEPTED: (LedgerEventType.STATUS_OBSERVED, "pfms_accepted"),
    PaymentEventType.PFMS_REJECTED: (LedgerEventType.STATUS_OBSERVED, "pfms_rejected"),
    PaymentEventType.PAYMENT_PROCESSING: (LedgerEventType.PAYMENT_PROCESSING, None),
    PaymentEventType.BANK_SUCCESS: (LedgerEventType.PAYMENT_SUCCESS, None),
    PaymentEventType.BANK_FAILURE: (LedgerEventType.PAYMENT_FAILED, None),
    PaymentEventType.PAYMENT_RETURNED: (LedgerEventType.PAYMENT_RETURNED, None),
    PaymentEventType.PAYMENT_REVERSED: (LedgerEventType.PAYMENT_REVERSED, None),
}


def to_observed(record: PaymentStatusRecord, mode: SourceMode, system: str = SYSTEM) -> ObservedEvent:
    event_type, marker = _MAP[record.event_type]
    when = record.occurred_at
    return ObservedEvent(
        external_system=system, source_mode=mode, event_type=event_type, stage_marker=marker,
        external_event_id=record.external_event_id, external_status=record.event_type.value,
        claim_ref=record.claim_number, external_transaction_id=record.transaction_reference,
        pfms_reference=record.pfms_reference, batch_reference=record.batch_number,
        amount_paise=record.amount_paise, source_timestamp=when,
        transaction_date=record.payment_file_date or (when.date() if when else None),
        period_year=record.payment_file_date.year if record.payment_file_date else None,
        period_month=record.payment_file_date.month if record.payment_file_date else None,
        raw=dict(record.raw),
    )


class BankResponseFileConnector(UpAdapter):
    name: ClassVar[str] = "bank_response_file"
    mode: ClassVar[SourceMode] = SourceMode.FILE_IMPORT
    system: ClassVar[str] = "bank_response"

    def __init__(self, content: bytes, *, filename: str = "upload.csv") -> None:
        self._inner = FilePaymentStatusConnector(content, filename=filename)
        self.filename, self.checksum = filename, self._inner.checksum

    def health_check(self) -> HealthReport:
        return self._inner.health_check()

    def validate_incoming_data(self, payload: Any = None, **options: Any) -> Any:
        return list(self._inner.fetch_payment_status())

    def fetch_payment_status(self, **options: Any):
        return self._inner.fetch_payment_status()

    fetch_payment_responses = fetch_payment_status

    def normalize_response(self, payload: PaymentStatusRecord, **options: Any) -> PaymentContract:
        return PaymentContract(
            SourceInfo("UP", SYSTEM, self.mode.value, payload.external_event_id, payload.occurred_at),
            event_type=_MAP[payload.event_type][0].value, external_reference=payload.transaction_reference,
            external_claim_ref=payload.claim_number, batch_reference=payload.batch_number,
            new_status=payload.event_type.value, amount_paise=payload.amount_paise,
            source_timestamp=payload.occurred_at, raw=dict(payload.raw))

    def _events(self, cursor: str | None):
        token = f"file:{self.checksum}"
        if cursor == token:
            return [], cursor
        try:
            records = list(self._inner.fetch_payment_status())
        except InvalidFile:
            raise
        return [to_observed(r, self.mode) for r in records], token


class BankResponseMockConnector(UpAdapter):
    name: ClassVar[str] = "bank_response_mock"
    mode: ClassVar[SourceMode] = SourceMode.MOCK
    system: ClassVar[str] = "bank_response"

    def __init__(self, *, outcome: str = "success", claim_numbers: tuple[str, ...] = ()) -> None:
        self._inner = MockPaymentConnector(outcome=outcome, claim_numbers=claim_numbers)

    def health_check(self) -> HealthReport:
        return HealthReport(True, self.mode, MOCK_NOTICE)

    def fetch_payment_status(self, **options: Any):
        return self._inner.fetch_payment_status()

    def _events(self, cursor: str | None):
        return [to_observed(r, self.mode) for r in self._inner.fetch_payment_status()], "mock:all"
