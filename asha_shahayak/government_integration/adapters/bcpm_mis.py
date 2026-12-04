"""BCPM MIS adapter (stages 3 to 6: ANM verified, BCPM entered, MOIC approved, BAM processed).

The only documented chain is ANM -> BCPM -> MOIC -> BAM; what the MIS itself exports is not
documented. This platform template is therefore ours, and a state file that lacks a stage
simply leaves that stage UNKNOWN.

Platform template columns (NOT an official format):
  record_id (unique), claim_number, stage, asha_id, amount_rupees, period_year, period_month,
  decided_at, external_status
  stage is one of: anm_verified, bcpm_entered, moic_approved, bam_processed,
                   anm_rejected, bcpm_rejected, moic_rejected
"""

from datetime import datetime, timezone
from typing import Any, ClassVar

from ...connectors.base import HealthReport, InvalidFile
from ...db.enums import LedgerEventType, SourceMode
from ..contracts.canonical import ApprovalContract, SourceInfo
from ..tracking.event_store import ObservedEvent
from ..transports.csv_importer import Column, CsvSpec, import_csv, parse_choice, parse_int, parse_moment, parse_paise
from .base import MOCK_NOTICE, UpAdapter, checksum

SYSTEM = "up_bcpm_mis"
STAGES = ("anm_verified", "bcpm_entered", "moic_approved", "bam_processed",
          "anm_rejected", "bcpm_rejected", "moic_rejected")
_TYPE = {
    "anm_verified": LedgerEventType.CLAIM_VERIFIED, "bcpm_entered": LedgerEventType.STATUS_OBSERVED,
    "moic_approved": LedgerEventType.CLAIM_APPROVED, "bam_processed": LedgerEventType.STATUS_OBSERVED,
    "anm_rejected": LedgerEventType.CLAIM_REJECTED, "bcpm_rejected": LedgerEventType.CLAIM_REJECTED,
    "moic_rejected": LedgerEventType.CLAIM_REJECTED,
}
SPEC = CsvSpec(
    columns=(
        Column("record_id", True), Column("claim_number", True), Column("stage", True, parse_choice(*STAGES)),
        Column("asha_id"), Column("amount_rupees", False, parse_paise),
        Column("period_year", False, parse_int(2000, 2100)), Column("period_month", False, parse_int(1, 12)),
        Column("decided_at", False, parse_moment), Column("external_status"),
    ),
    unique_key="record_id",
)


def _event(row: dict[str, Any], mode: SourceMode) -> ObservedEvent:
    stage = row["stage"]
    return ObservedEvent(
        external_system=SYSTEM, source_mode=mode, event_type=_TYPE[stage], stage_marker=stage,
        external_event_id=f"{stage}:{row['record_id']}", external_status=row["external_status"],
        claim_ref=row["claim_number"], asha_id=row["asha_id"], amount_paise=row["amount_rupees"],
        period_year=row["period_year"], period_month=row["period_month"], source_timestamp=row["decided_at"],
        raw={k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in row.items() if v is not None},
    )


class BcpmMisFileConnector(UpAdapter):
    name: ClassVar[str] = "bcpm_mis_file"
    mode: ClassVar[SourceMode] = SourceMode.FILE_IMPORT
    system: ClassVar[str] = "bcpm_mis"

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
        if cursor == token:
            return [], cursor
        return [_event(r, self.mode) for r in self._rows()], token

    def fetch_approvals(self, **options: Any):
        for r in self._rows():
            yield ApprovalContract(
                SourceInfo("UP", SYSTEM, self.mode.value, r["record_id"], r["decided_at"]),
                external_claim_ref=r["claim_number"], stage=r["stage"], decision=r["external_status"],
                decided_at=r["decided_at"], external_status=r["external_status"])


class BcpmMisMockConnector(UpAdapter):
    name: ClassVar[str] = "bcpm_mis_mock"
    mode: ClassVar[SourceMode] = SourceMode.MOCK
    system: ClassVar[str] = "bcpm_mis"

    def __init__(self, claim_numbers: tuple[str, ...] = (), *, through: str = "bam_processed") -> None:
        if through not in STAGES[:4]:
            raise ValueError("through must be one of the four forward stages")
        self.claim_numbers, self.through = claim_numbers, through

    def health_check(self) -> HealthReport:
        return HealthReport(True, self.mode, MOCK_NOTICE)

    def _events(self, cursor: str | None):
        now = datetime.now(timezone.utc)
        stages = STAGES[: STAGES.index(self.through) + 1]
        events = [
            ObservedEvent(
                external_system=SYSTEM, source_mode=self.mode, event_type=_TYPE[s], stage_marker=s,
                external_event_id=f"mock-{s}-{n}", claim_ref=n, source_timestamp=now, raw={"notice": MOCK_NOTICE})
            for n in self.claim_numbers for s in stages
        ]
        return events, "mock:all"
