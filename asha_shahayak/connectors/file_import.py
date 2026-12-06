"""Read payment-status records from a CSV file an authorised person uploads.

THE COLUMN LAYOUT BELOW IS THIS PLATFORM'S OWN TEMPLATE. It is not an official PFMS, FAMS
or bank export format: none is documented in this repository. A real export has to be
converted to this layout (or a parser for it written once its specification is known).

  event_type            one of the payment event types (e.g. bank_success, bank_failure)
  external_event_id     the source's unique ID for this line; makes re-uploads idempotent
  claim_number          the platform's claim number          (this or transaction_reference)
  transaction_reference the payment's reference/UTR           (this or claim_number)
  batch_number, pfms_reference, fams_reference, failure_code, failure_reason   optional
  amount_rupees         optional, whole rupees or two decimals, e.g. 300 or 300.50
  occurred_at           optional ISO time WITH an offset, e.g. 2026-03-05T10:00:00+05:30
  payment_file_date     optional YYYY-MM-DD

The whole file is validated before any record is returned, so a bad row can never cause a
half-imported file.
"""

import csv
import hashlib
import io
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar

from ..db.enums import PaymentEventType, SourceMode
from .base import Connector, HealthReport, InvalidFile, PaymentStatusRecord

REQUIRED = {"event_type", "external_event_id"}
OPTIONAL = {
    "claim_number", "transaction_reference", "batch_number", "pfms_reference",
    "fams_reference", "failure_code", "failure_reason", "amount_rupees",
    "occurred_at", "payment_file_date",
}
MAX_ROWS = 50_000
MAX_REPORTED_ERRORS = 20


def _paise(text: str) -> int:
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise ValueError("amount_rupees is not a number") from error
    if value < 0 or not value.is_finite():
        raise ValueError("amount_rupees must be zero or more")
    paise = value * 100
    if paise != paise.to_integral_value():
        raise ValueError("amount_rupees has more than two decimal places")
    return int(paise)


def _moment(text: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("occurred_at is not an ISO date-time") from error
    if moment.tzinfo is None:
        raise ValueError("occurred_at needs a UTC offset, e.g. +05:30 or Z")
    return moment


class FilePaymentStatusConnector(Connector):
    name: ClassVar[str] = "file_payment_status"
    mode: ClassVar[SourceMode] = SourceMode.FILE_IMPORT

    def __init__(self, content: bytes, *, filename: str = "upload.csv") -> None:
        self.content = content
        self.filename = filename
        #: Identifies this exact file, so uploading it twice can be recognised.
        self.checksum = hashlib.sha256(content).hexdigest()
        self._records: list[PaymentStatusRecord] | None = None

    def health_check(self) -> HealthReport:
        try:
            self._parse()
        except InvalidFile as error:
            return HealthReport(False, self.mode, str(error))
        return HealthReport(True, self.mode, f"{len(self._records or [])} valid rows")

    def fetch_payment_status(self, **options: Any) -> Iterable[PaymentStatusRecord]:
        return iter(self._parse())

    def _parse(self) -> list[PaymentStatusRecord]:
        if self._records is not None:
            return self._records
        try:
            text = self.content.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise InvalidFile("the file must be UTF-8 text (save as CSV UTF-8)") from error
        reader = csv.DictReader(io.StringIO(text))
        header = set(reader.fieldnames or ())
        missing, unknown = REQUIRED - header, header - REQUIRED - OPTIONAL
        if missing or unknown:
            problems = []
            if missing:
                problems.append("missing columns: " + ", ".join(sorted(missing)))
            if unknown:
                problems.append("unknown columns: " + ", ".join(sorted(unknown)))
            raise InvalidFile("; ".join(problems))

        records: list[PaymentStatusRecord] = []
        errors: list[str] = []
        seen: set[str] = set()
        for line, row in enumerate(reader, start=2):
            if len(records) >= MAX_ROWS:
                raise InvalidFile(f"more than {MAX_ROWS} rows; split the file")
            try:
                record = self._row(row)
                if record.external_event_id in seen:
                    raise ValueError(f"duplicate external_event_id {record.external_event_id!r}")
                seen.add(record.external_event_id)
                records.append(record)
            except ValueError as error:
                errors.append(f"row {line}: {error}")
        if errors:
            shown = errors[:MAX_REPORTED_ERRORS]
            more = len(errors) - len(shown)
            raise InvalidFile("; ".join(shown) + (f"; and {more} more" if more else ""))
        if not records:
            raise InvalidFile("the file has no data rows")
        self._records = records
        return records

    @staticmethod
    def _row(row: dict[str, str | None]) -> PaymentStatusRecord:
        cell = {key: (value or "").strip() for key, value in row.items() if key is not None}
        if None in row:  # more cells than headers
            raise ValueError("row has more values than columns")
        try:
            event_type = PaymentEventType(cell["event_type"].lower())
        except ValueError as error:
            raise ValueError(f"unknown event_type {cell['event_type']!r}") from error
        if not cell["external_event_id"]:
            raise ValueError("external_event_id is required")
        if not (cell.get("claim_number") or cell.get("transaction_reference")):
            raise ValueError("needs claim_number or transaction_reference")
        return PaymentStatusRecord(
            event_type=event_type,
            external_event_id=cell["external_event_id"],
            claim_number=cell.get("claim_number") or None,
            transaction_reference=cell.get("transaction_reference") or None,
            batch_number=cell.get("batch_number") or None,
            amount_paise=_paise(cell["amount_rupees"]) if cell.get("amount_rupees") else None,
            occurred_at=_moment(cell["occurred_at"]) if cell.get("occurred_at") else None,
            payment_file_date=(
                date.fromisoformat(cell["payment_file_date"]) if cell.get("payment_file_date") else None
            ),
            pfms_reference=cell.get("pfms_reference") or None,
            fams_reference=cell.get("fams_reference") or None,
            failure_code=cell.get("failure_code") or None,
            failure_reason=cell.get("failure_reason") or None,
            raw={key: value for key, value in cell.items() if value},
        )
