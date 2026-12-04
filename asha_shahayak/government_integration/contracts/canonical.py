"""Canonical, state-neutral records. External data is mapped into these, never used as is.

Every record says where it came from (`state_code`, `source_system`, `source_mode`,
`external_id`) and keeps the source's own status words in `external_status`. Money is
integer paise. None of these carries Aadhaar, a phone number or a bank account number;
beneficiary identifiers appear only as the values the mapping service hashes.
"""

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any


@dataclass(frozen=True)
class SourceInfo:
    state_code: str
    source_system: str
    source_mode: str  # mock | file_import | live
    external_id: str
    observed_at: datetime | None = None

    @property
    def is_synthetic(self) -> bool:
        return self.source_mode == "mock"


@dataclass(frozen=True)
class WorkerContract:
    source: SourceInfo
    asha_id: str | None = None
    government_worker_id: str | None = None
    external_beneficiary_id: str | None = None
    pfms_beneficiary_code: str | None = None
    facility_code: str | None = None
    hfr_id: str | None = None
    district_code: str | None = None
    block_code: str | None = None
    phc_code: str | None = None
    subcentre_code: str | None = None
    external_status: str | None = None


@dataclass(frozen=True)
class ActivityContract:
    source: SourceInfo
    asha_id: str | None = None
    government_worker_id: str | None = None
    activity_code: str | None = None
    scheme_code: str | None = None
    performed_on: date | None = None
    external_status: str | None = None


@dataclass(frozen=True)
class ClaimContract:
    source: SourceInfo
    external_claim_ref: str = ""
    asha_id: str | None = None
    government_worker_id: str | None = None
    scheme_code: str | None = None
    incentive_head_code: str | None = None
    amount_paise: int | None = None
    external_status: str | None = None


@dataclass(frozen=True)
class ApprovalContract:
    source: SourceInfo
    external_claim_ref: str = ""
    stage: str | None = None
    decision: str | None = None  # the source's wording, kept as is
    decided_at: datetime | None = None
    external_status: str | None = None


@dataclass(frozen=True)
class PaymentContract:
    """One payment fact reported by a source (a ledger event before it is recorded)."""

    source: SourceInfo
    event_type: str = "status_observed"
    external_reference: str | None = None
    external_claim_ref: str | None = None
    batch_reference: str | None = None
    asha_id: str | None = None
    previous_status: str | None = None
    new_status: str | None = None
    amount_paise: int | None = None
    source_timestamp: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReconciliationContract:
    source: SourceInfo
    external_claim_ref: str = ""
    expected_amount_paise: int | None = None
    observed_amount_paise: int | None = None
    status: str = "unresolved"
    note: str | None = None


def as_dict(record: Any) -> dict[str, Any]:
    return asdict(record)
