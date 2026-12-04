"""UP ASHA Incentive Application adapter (stages 1 and 2: activity recorded, voucher submitted).

Platform template columns (NOT an official format):
  record_id (unique), record_kind (activity|voucher), asha_id, activity_code, performed_on,
  claim_number, amount_rupees, period_year, period_month, recorded_at, external_status
"""

from datetime import date, datetime, timezone
from typing import Any, ClassVar

from ...connectors.base import HealthReport, InvalidFile
from ...db.enums import LedgerEventType, SourceMode
from ..contracts.canonical import ActivityContract, ClaimContract, SourceInfo
from ..tracking.event_store import ObservedEvent
from ..transports.csv_importer import Column, CsvSpec, import_csv, parse_choice, parse_date, parse_int, parse_moment, parse_paise
from .base import MOCK_NOTICE, UpAdapter, checksum

SYSTEM = "up_asha_incentive_app"
SPEC = CsvSpec(
    columns=(
        Column("record_id", True), Column("record_kind", True, parse_choice("activity", "voucher")),
        Column("asha_id", True), Column("activity_code"), Column("performed_on", False, parse_date),
        Column("claim_number"), Column("amount_rupees", False, parse_paise),
        Column("period_year", False, parse_int(2000, 2100)), Column("period_month", False, parse_int(1, 12)),
        Column("recorded_at", False, parse_moment), Column("external_status"),
    ),
    unique_key="record_id",
)


def _event(row: dict[str, Any], mode: SourceMode) -> ObservedEvent:
    voucher = row["record_kind"] == "voucher"
    if voucher and not row["claim_number"]:
        raise InvalidFile(f"voucher {row['record_id']} needs a claim_number")
    return ObservedEvent(
        external_system=SYSTEM, source_mode=mode, external_event_id=f"{row['record_kind']}:{row['record_id']}",
        event_type=LedgerEventType.CLAIM_SUBMITTED if voucher else LedgerEventType.ACTIVITY_REPORTED,
        external_status=row["external_status"], claim_ref=row["claim_number"], asha_id=row["asha_id"],
        amount_paise=row["amount_rupees"], period_year=row["period_year"], period_month=row["period_month"],
        source_timestamp=row["recorded_at"],
        raw={k: (v.isoformat() if isinstance(v, (date, datetime)) else v) for k, v in row.items() if v is not None},
    )


class AshaIncentiveAppFileConnector(UpAdapter):
    name: ClassVar[str] = "asha_incentive_app_file"
    mode: ClassVar[SourceMode] = SourceMode.FILE_IMPORT
    system: ClassVar[str] = "asha_incentive_app"

    def __init__(self, content: bytes, *, filename: str = "upload.csv") -> None:
        self.content, self.filename, self.checksum = content, filename, checksum(content)

    def _rows(self) -> list[dict[str, Any]]:
        return import_csv(self.content, SPEC)

    def health_check(self) -> HealthReport:
        try:
            return HealthReport(True, self.mode, f"{len(self._rows())} valid rows")
        except InvalidFile as error:
            return HealthReport(False, self.mode, str(error))

    def validate_incoming_data(self, payload: Any = None, **options: Any) -> Any:
        return self._rows()

    def _events(self, cursor: str | None):
        token = f"file:{self.checksum}"
        if cursor == token:  # this exact file was already imported completely
            return [], cursor
        return [_event(r, self.mode) for r in self._rows()], token

    def fetch_activities(self, **options: Any):
        for r in self._rows():
            if r["record_kind"] == "activity":
                yield ActivityContract(
                    SourceInfo("UP", SYSTEM, self.mode.value, r["record_id"], r["recorded_at"]),
                    asha_id=r["asha_id"], activity_code=r["activity_code"], performed_on=r["performed_on"],
                    external_status=r["external_status"])

    def fetch_claims(self, **options: Any):
        for r in self._rows():
            if r["record_kind"] == "voucher":
                yield ClaimContract(
                    SourceInfo("UP", SYSTEM, self.mode.value, r["record_id"], r["recorded_at"]),
                    external_claim_ref=r["claim_number"] or "", asha_id=r["asha_id"],
                    amount_paise=r["amount_rupees"], external_status=r["external_status"])


class AshaIncentiveAppMockConnector(UpAdapter):
    """Synthetic activity and voucher events for the claim numbers given."""

    name: ClassVar[str] = "asha_incentive_app_mock"
    mode: ClassVar[SourceMode] = SourceMode.MOCK
    system: ClassVar[str] = "asha_incentive_app"

    def __init__(self, claims: tuple[tuple[str, str, int], ...] = ()) -> None:
        """`claims` holds (claim_number, asha_id, amount_paise)."""
        self.claims = claims

    def health_check(self) -> HealthReport:
        return HealthReport(True, self.mode, MOCK_NOTICE)

    def _events(self, cursor: str | None):
        now = datetime.now(timezone.utc)
        events = []
        for number, asha_id, amount in self.claims:
            for kind, etype in (("activity", LedgerEventType.ACTIVITY_REPORTED), ("voucher", LedgerEventType.CLAIM_SUBMITTED)):
                events.append(ObservedEvent(
                    external_system=SYSTEM, source_mode=self.mode, event_type=etype,
                    external_event_id=f"mock-{kind}-{number}", claim_ref=number, asha_id=asha_id,
                    amount_paise=amount, source_timestamp=now, raw={"notice": MOCK_NOTICE}))
        return events, "mock:all"
