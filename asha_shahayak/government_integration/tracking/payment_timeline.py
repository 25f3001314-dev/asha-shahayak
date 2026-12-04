"""The payment timeline of one claim, built only from ledger events.

Rules this module keeps:
* A stage with no evidence is UNKNOWN. Nothing is inferred from a later or earlier stage.
* Approval is not payment. `payment.confirmed` is true only when a non-synthetic bank or
  payment response (stage 10) reports success AND is verified (attested or signature valid).
  PFMS acceptance (stage 8) and approval (stage 5) never set it.
* Synthetic events never count as evidence. If only synthetic events exist the stage shows
  SYNTHETIC; real evidence, when present, wins.
* A stale response is not current status: when the newest real event is older than
  `stale_after`, `stale` is true and `as_of` says when the data is from.
* An event that a later correction points at is shown as corrected and is not evidence.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.base import utcnow
from ...db.enums import VerificationResult
from ...db.models import PaymentEventLedger, PaymentReconciliationRecord
from ..access import StateScope
from .stages import NEGATIVE, REACHED, REVERSED, STAGES, stage_for

DEFAULT_STALE_AFTER = timedelta(hours=48)
_AUTHORITATIVE = {VerificationResult.ATTESTED.value, VerificationResult.SIGNATURE_VALID.value}


class StageState(StrEnum):
    UNKNOWN = "UNKNOWN"
    REPORTED = "REPORTED"  # a real source said so; not verified or attested
    VERIFIED = "VERIFIED"  # a real source said so and the report is attested or signed
    NEGATIVE = "NEGATIVE"  # rejected, failed, returned or reversed (see `outcome`)
    SYNTHETIC = "SYNTHETIC"  # only demonstration data exists


@dataclass
class StageView:
    number: int
    code: str
    label: str
    state: StageState = StageState.UNKNOWN
    outcome: str | None = None
    verification: str | None = None
    source_system: str | None = None
    source_mode: str | None = None
    source_timestamp: datetime | None = None
    received_at: datetime | None = None
    event_id: uuid.UUID | None = None
    is_synthetic: bool = False
    note: str = "No authoritative evidence is available for this stage."

    @property
    def authoritative(self) -> bool:
        return self.state in (StageState.VERIFIED,) or (
            self.state is StageState.NEGATIVE and self.verification in _AUTHORITATIVE
        )


@dataclass
class PaymentSummary:
    confirmed: bool = False
    status: str = "unknown"  # unknown | reported_paid_unverified | confirmed_paid | failed | returned | reversed
    note: str = "No bank or payment response is on record."


@dataclass
class Timeline:
    claim_id: uuid.UUID
    stages: list[StageView]
    payment: PaymentSummary
    stale: bool
    as_of: datetime | None
    data_origin: str  # real | synthetic | mixed | none
    synthetic_event_count: int = 0
    real_event_count: int = 0
    corrected_event_ids: list[uuid.UUID] = field(default_factory=list)
    events: list[PaymentEventLedger] = field(default_factory=list, repr=False)

    def stage(self, number: int) -> StageView:
        return self.stages[number - 1]

    def as_dict(self) -> dict[str, Any]:
        return {
            "claim_id": str(self.claim_id),
            "data_origin": self.data_origin,
            "stale": self.stale,
            "as_of": self.as_of.isoformat() if self.as_of else None,
            "payment": {"confirmed": self.payment.confirmed, "status": self.payment.status,
                        "note": self.payment.note},
            "stages": [
                {"number": s.number, "code": s.code, "label": s.label, "state": s.state.value,
                 "outcome": s.outcome, "verification": s.verification, "source_system": s.source_system,
                 "source_mode": s.source_mode, "is_synthetic": s.is_synthetic,
                 "source_timestamp": s.source_timestamp.isoformat() if s.source_timestamp else None,
                 "received_at": s.received_at.isoformat() if s.received_at else None, "note": s.note}
                for s in self.stages
            ],
        }


def _order(event: PaymentEventLedger):
    return (event.source_timestamp or event.received_at, event.received_at, str(event.id))


def claim_events(db: Session, scope: StateScope, claim_id: uuid.UUID) -> list[PaymentEventLedger]:
    """Events about the claim: those linked to it directly and those a reconciliation matched
    to it (a response that arrived before we knew which claim it belonged to)."""
    linked = sa.select(PaymentReconciliationRecord.ledger_event_id).where(
        PaymentReconciliationRecord.claim_id == claim_id,
        PaymentReconciliationRecord.status.in_(["matched", "resolved"]),
        PaymentReconciliationRecord.ledger_event_id.is_not(None),
    )
    statement = scope.apply(
        sa.select(PaymentEventLedger).where(
            sa.or_(PaymentEventLedger.claim_id == claim_id, PaymentEventLedger.id.in_(linked))
        ),
        PaymentEventLedger,
    )
    return sorted(db.scalars(statement), key=_order)


def build_timeline(
    db: Session,
    scope: StateScope,
    claim_id: uuid.UUID,
    *,
    now: datetime | None = None,
    stale_after: timedelta = DEFAULT_STALE_AFTER,
) -> Timeline:
    now = now or utcnow()
    events = claim_events(db, scope, claim_id)
    corrected = {e.correction_of_event_id for e in events if e.correction_of_event_id}
    real = [e for e in events if not e.is_synthetic]
    synthetic = [e for e in events if e.is_synthetic]
    stages = [StageView(n, code, label) for n, code, label in STAGES]

    def apply(pool: list[PaymentEventLedger], synthetic_pool: bool) -> None:
        for event in pool:  # oldest first, so the newest event for a stage wins
            if event.id in corrected:
                continue
            hit = stage_for(event.event_type, event.new_status)
            if hit is None:
                continue
            view = stages[hit.number - 1]
            negative = hit.outcome in NEGATIVE
            if synthetic_pool:
                state = StageState.SYNTHETIC
            elif negative:
                state = StageState.NEGATIVE
            elif event.verification_result in _AUTHORITATIVE:
                state = StageState.VERIFIED
            else:
                state = StageState.REPORTED
            view.state, view.outcome = state, hit.outcome
            view.verification, view.source_system = event.verification_result, event.external_system
            view.source_mode, view.is_synthetic = event.source_mode, event.is_synthetic
            view.source_timestamp, view.received_at, view.event_id = (
                event.source_timestamp, event.received_at, event.id,
            )
            view.note = {
                StageState.SYNTHETIC: "Synthetic demonstration data. Not a real record.",
                StageState.REPORTED: "Reported by the source. Not verified or attested.",
                StageState.VERIFIED: "Reported by the source and attested or signature checked.",
                StageState.NEGATIVE: f"The source reported: {hit.outcome}.",
            }[state]

    apply(real, False)
    if not real:
        apply(synthetic, True)

    payment = _summarise_payment(stages[9], stages[10])
    as_of = max((e.received_at for e in real), default=None)
    stale = bool(real) and (now - as_of) > stale_after  # type: ignore[operator]
    if stale:
        payment.note += f" This is as of {as_of.isoformat()}; it may be out of date."
    origin = "none" if not events else "mixed" if real and synthetic else "real" if real else "synthetic"
    return Timeline(
        claim_id=claim_id, stages=stages, payment=payment, stale=stale, as_of=as_of, data_origin=origin,
        synthetic_event_count=len(synthetic), real_event_count=len(real),
        corrected_event_ids=sorted(corrected, key=str), events=events,
    )


def _summarise_payment(response: StageView, reconciled: StageView) -> PaymentSummary:
    """Payment status comes from stage 10 only. Stages 5 and 8 are never consulted."""
    if response.state in (StageState.UNKNOWN, StageState.SYNTHETIC):
        note = (
            "Only synthetic demonstration data exists. No real payment is shown."
            if response.state is StageState.SYNTHETIC
            else "No bank or payment response is on record."
        )
        return PaymentSummary(False, "unknown", note)
    if response.state is StageState.NEGATIVE:
        return PaymentSummary(False, response.outcome or "failed", f"The payment response reported: {response.outcome}.")
    if response.outcome == REACHED and response.state is StageState.VERIFIED:
        reconciled_text = " It has been reconciled." if reconciled.state in (
            StageState.VERIFIED, StageState.REPORTED) else " It has not been reconciled yet."
        return PaymentSummary(True, "confirmed_paid", "A verified payment response reports success." + reconciled_text)
    return PaymentSummary(
        False, "reported_paid_unverified",
        "A payment response reports success but it is not verified or attested, so it is not confirmed.",
    )


__all__ = ["Timeline", "StageView", "StageState", "PaymentSummary", "build_timeline", "claim_events",
           "REVERSED"]
