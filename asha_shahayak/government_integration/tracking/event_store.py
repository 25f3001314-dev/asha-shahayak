"""Turns what a source reported into a ledger event, once.

`ObservedEvent` is the connector-neutral shape. `EventStore.record` resolves our own claim,
worker and batch from the references (never guessing: no match means the event is stored by
its external reference alone), writes the ledger event and the matchable details, and is
idempotent on (state, system, external event id). The same id with a different payload is
refused so a source cannot rewrite history; the sync engine sends that to the dead-letter queue.
"""

import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...config import Settings
from ...db.enums import LedgerEventType, SourceMode, VerificationResult
from ...db.models import Claim, PaymentBatch, PaymentEventDetail, PaymentEventLedger, Worker
from ..access import StateScope
from ..core.crypto import SecretBox
from ..core.idempotency import idempotency_key
from ..ledger import LedgerService


@dataclass(frozen=True)
class ObservedEvent:
    external_system: str
    event_type: LedgerEventType
    external_event_id: str
    source_mode: SourceMode
    stage_marker: str | None = None  # the `new_status` word, e.g. bam_processed
    external_status: str | None = None  # the source's own wording, kept as it came
    claim_ref: str | None = None
    asha_id: str | None = None
    external_transaction_id: str | None = None
    pfms_reference: str | None = None
    batch_reference: str | None = None
    amount_paise: int | None = None
    period_year: int | None = None
    period_month: int | None = None
    transaction_date: date | None = None
    source_timestamp: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["event_type"] = self.event_type.value
        data["source_mode"] = self.source_mode.value
        data["transaction_date"] = self.transaction_date.isoformat() if self.transaction_date else None
        data["source_timestamp"] = self.source_timestamp.isoformat() if self.source_timestamp else None
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ObservedEvent":
        data = dict(data)
        data["event_type"] = LedgerEventType(data["event_type"])
        data["source_mode"] = SourceMode(data["source_mode"])
        if data.get("transaction_date"):
            data["transaction_date"] = date.fromisoformat(data["transaction_date"])
        if data.get("source_timestamp"):
            data["source_timestamp"] = datetime.fromisoformat(data["source_timestamp"])
        return cls(**data)


@dataclass(frozen=True)
class RecordResult:
    event: PaymentEventLedger
    created: bool
    detail: PaymentEventDetail | None


class EventStore:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox, settings: Settings):
        self.db, self.scope = db, scope
        self.ledger = LedgerService(db, scope, box, settings)

    def _resolve(self, state: str, observed: ObservedEvent):
        claim = worker = batch = None
        if observed.claim_ref:
            claim = self.db.scalar(
                sa.select(Claim).where(Claim.claim_number == observed.claim_ref, Claim.state_code == state)
            )
        if claim is not None:
            worker = self.db.get(Worker, claim.worker_id)
        elif observed.asha_id:
            worker = self.db.scalar(
                sa.select(Worker).where(Worker.asha_id == observed.asha_id, Worker.state_code == state)
            )
        if observed.batch_reference:
            batch = self.db.scalar(
                sa.select(PaymentBatch).where(
                    PaymentBatch.batch_number == observed.batch_reference, PaymentBatch.state_code == state
                )
            )
        return claim, worker, batch

    def record(
        self,
        observed: ObservedEvent,
        *,
        actor_identity: str,
        verification: VerificationResult = VerificationResult.SCHEMA_VALID,
        sync_run_id: uuid.UUID | None = None,
        state_code: str | None = None,
        now: datetime | None = None,
    ) -> RecordResult:
        state = self.scope.write_state(state_code)
        claim, worker, batch = self._resolve(state, observed)
        reference = (
            observed.external_transaction_id or observed.pfms_reference or observed.claim_ref
            or observed.external_event_id
        )
        result = self.ledger.append(
            event_type=observed.event_type, external_system=observed.external_system,
            idempotency_key=idempotency_key(state, observed.external_system, observed.external_event_id),
            actor_identity=actor_identity, source_mode=observed.source_mode,
            raw_payload=observed.to_dict(),
            worker_id=worker.id if worker else None, claim_id=claim.id if claim else None,
            payment_batch_id=batch.id if batch else None, external_reference=reference[:160],
            new_status=(observed.stage_marker or observed.external_status),
            source_timestamp=observed.source_timestamp, verification_result=verification,
            sync_run_id=sync_run_id, state_code=state, now=now,
        )
        detail = None
        if result.created:
            detail = PaymentEventDetail(
                state_code=state, ledger_event_id=result.event.id, amount_paise=observed.amount_paise,
                asha_id=observed.asha_id, external_claim_ref=observed.claim_ref,
                external_transaction_id=observed.external_transaction_id,
                pfms_reference=observed.pfms_reference, batch_reference=observed.batch_reference,
                period_year=observed.period_year, period_month=observed.period_month,
                transaction_date=observed.transaction_date,
            )
            self.db.add(detail)
            self.db.flush()
        else:
            detail = self.db.scalar(
                sa.select(PaymentEventDetail).where(PaymentEventDetail.ledger_event_id == result.event.id)
            )
        return RecordResult(result.event, result.created, detail)
