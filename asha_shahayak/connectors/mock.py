"""A connector that produces synthetic payment events for demonstrations and tests.

Nothing it returns is real, and the database will not let it be treated as real: a mock
transaction can never be confirmed and a mock event can never be authoritative.
"""

from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any, ClassVar

from ..db.enums import PaymentEventType, SourceMode
from .base import Connector, HealthReport, PaymentStatusRecord

#: Stamped on every mock row so a screenshot of it can never pass for a real response.
MOCK_NOTICE = "SYNTHETIC DEMONSTRATION DATA - NOT A REAL PAYMENT"

_FIXTURE_FLOW = (
    PaymentEventType.SENT_TO_FAMS,
    PaymentEventType.FAMS_ACCEPTED,
    PaymentEventType.SENT_TO_PFMS,
    PaymentEventType.PFMS_ACCEPTED,
    PaymentEventType.PAYMENT_PROCESSING,
)


class MockPaymentConnector(Connector):
    name: ClassVar[str] = "mock_payment"
    mode: ClassVar[SourceMode] = SourceMode.MOCK

    def __init__(self, *, outcome: str = "success", claim_numbers: Iterable[str] = ()) -> None:
        if outcome not in {"success", "failure", "returned"}:
            raise ValueError("outcome must be success, failure or returned")
        self.outcome = outcome
        self.claim_numbers = tuple(claim_numbers)

    def health_check(self) -> HealthReport:
        return HealthReport(True, self.mode, MOCK_NOTICE)

    def fetch_payment_status(self, **options: Any) -> Iterable[PaymentStatusRecord]:
        now = datetime.now(timezone.utc)
        for claim_number in self.claim_numbers:
            stages = list(_FIXTURE_FLOW)
            stages.append(
                {
                    "success": PaymentEventType.BANK_SUCCESS,
                    "failure": PaymentEventType.BANK_FAILURE,
                    "returned": PaymentEventType.PAYMENT_RETURNED,
                }[self.outcome]
            )
            for stage in stages:
                failed = stage in (PaymentEventType.BANK_FAILURE, PaymentEventType.PAYMENT_RETURNED)
                yield PaymentStatusRecord(
                    event_type=stage,
                    # Deterministic, so running the demo twice is idempotent, like a real feed.
                    external_event_id=f"mock-{claim_number}-{stage.value}",
                    claim_number=claim_number,
                    transaction_reference=f"MOCK-TXN-{claim_number}",
                    occurred_at=now,
                    failure_code="MOCK_ACCOUNT_CLOSED" if failed else None,
                    failure_reason=f"{MOCK_NOTICE}: simulated failure" if failed else None,
                    raw={"notice": MOCK_NOTICE, "stage": stage.value},
                )
