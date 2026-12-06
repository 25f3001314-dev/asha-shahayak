"""EXAMPLE connector for a made-up state system, to copy when writing a real one.

It reads a CSV in a made-up layout (NOT a real government format) and turns each row into a ledger
event. It shows the whole pattern: declare the columns, validate the whole file first, map each row to
an `ObservedEvent`, give every event a stable external id, implement only the operations the source
really offers, and leave the rest to raise `NotSupported`.

What a connector must NOT do, and this one does not:
* return a payment fact it was not given (a missing status stays missing);
* write to the database (the sync engine does, through `EventStore`);
* contact anything (this is a FILE_IMPORT connector; a LIVE one needs written authorisation);
* store or log a phone, Aadhaar or bank account number (the layout has no such column).

Template columns: event_id (unique), claim_number, status (processing|paid|failed), amount_rupees,
occurred_at (ISO 8601 with a UTC offset)
"""

from typing import Any, ClassVar

from ...connectors.base import HealthReport, InvalidFile
from ...db.enums import ConnectorStatus, LedgerEventType, SourceMode
from ..adapters.base import UpAdapter, checksum
from ..tracking.event_store import ObservedEvent
from ..transports.csv_importer import Column, CsvSpec, import_csv, parse_choice, parse_moment, parse_paise

SYSTEM = "example_state_payments"
SPEC = CsvSpec(
    columns=(
        Column("event_id", True), Column("claim_number", True),
        Column("status", True, parse_choice("processing", "paid", "failed")),
        Column("amount_rupees", False, parse_paise), Column("occurred_at", True, parse_moment),
    ),
    unique_key="event_id",
)
#: The source's word for what happened, mapped to the platform's event vocabulary.
STATUS_TO_EVENT = {
    "processing": LedgerEventType.PAYMENT_PROCESSING,
    "paid": LedgerEventType.PAYMENT_SUCCESS,
    "failed": LedgerEventType.PAYMENT_FAILED,
}


class ExampleStateFileConnector(UpAdapter):
    name: ClassVar[str] = "example_state_payments_file"
    mode: ClassVar[SourceMode] = SourceMode.FILE_IMPORT
    system: ClassVar[str] = SYSTEM

    def __init__(self, content: bytes, *, filename: str = "upload.csv") -> None:
        self.content, self.filename, self.checksum = content, filename, checksum(content)

    def live_status(self):
        return ConnectorStatus.DOCUMENTATION_PENDING, "This example has no live system."

    def _rows(self) -> list[dict[str, Any]]:
        return import_csv(self.content, SPEC)  # raises InvalidFile listing every problem, returns all or nothing

    def health_check(self) -> HealthReport:
        try:
            return HealthReport(True, self.mode, f"{len(self._rows())} valid rows")
        except InvalidFile as error:
            return HealthReport(False, self.mode, str(error))

    def validate_incoming_data(self, payload: Any = None, **options: Any) -> Any:
        return self._rows()

    def _events(self, cursor: str | None):
        token = f"file:{self.checksum}"
        if cursor == token:  # this exact file was already imported
            return [], cursor
        events = [
            ObservedEvent(
                external_system=SYSTEM, source_mode=self.mode, event_type=STATUS_TO_EVENT[row["status"]],
                external_event_id=row["event_id"], external_status=row["status"], claim_ref=row["claim_number"],
                amount_paise=row["amount_rupees"], source_timestamp=row["occurred_at"],
                raw={k: str(v) for k, v in row.items() if v is not None},
            )
            for row in self._rows()
        ]
        return events, token
