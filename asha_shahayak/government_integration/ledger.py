"""The payment event ledger: record what a source reported, never rewrite it.

Rules enforced here and, for the important ones, again by the database:
* Idempotent: the same idempotency key returns the existing event. The same key with a
  different payload is refused (the source changed its story: record a correction).
* Append-only: there is no update path. A wrong event is answered by `correct()`.
* A synthetic (mock) event is always marked, is never verified, and no query that builds
  a worker-facing status may count it (`history(include_synthetic=False)`).
* The raw payload is stored encrypted, after personal fields are stripped, with a
  retention date. The ledger row keeps only the payload hash.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..config import Settings
from ..db.base import utcnow
from ..db.enums import LedgerEventType, SourceMode, VerificationResult
from ..db.models import Claim, IntegrationRawPayload, PaymentBatch, PaymentEventLedger, Worker
from .access import StateScope
from .core.crypto import SecretBox
from .core.idempotency import canonical_json, payload_hash
from .sanitize import strip_personal_fields


class LedgerError(Exception):
    pass


class LedgerConflict(LedgerError):
    """Same idempotency key, different payload."""


@dataclass(frozen=True)
class AppendResult:
    event: PaymentEventLedger
    created: bool


class LedgerService:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox, settings: Settings):
        self.db, self.scope, self.box, self.settings = db, scope, box, settings

    def _check_subject_state(self, state: str, worker_id, claim_id, batch_id) -> None:
        for model, value, label in ((Worker, worker_id, "worker"), (Claim, claim_id, "claim")):
            if value is not None:
                row = self.db.get(model, value)
                if row is None or row.state_code != state:
                    raise LedgerError(f"that {label} is not in this state")
        if batch_id is not None:
            batch = self.db.get(PaymentBatch, batch_id)
            if batch is None or batch.state_code != state:
                raise LedgerError("that payment batch is not in this state")

    def append(
        self,
        *,
        event_type: LedgerEventType,
        external_system: str,
        idempotency_key: str,
        actor_identity: str,
        source_mode: SourceMode,
        raw_payload: dict,
        worker_id: uuid.UUID | None = None,
        claim_id: uuid.UUID | None = None,
        payment_batch_id: uuid.UUID | None = None,
        payment_status_event_id: uuid.UUID | None = None,
        external_reference: str | None = None,
        previous_status: str | None = None,
        new_status: str | None = None,
        source_timestamp: datetime | None = None,
        verification_result: VerificationResult = VerificationResult.UNVERIFIED,
        correlation_id: str | None = None,
        sync_run_id: uuid.UUID | None = None,
        state_code: str | None = None,
        correction_of_event_id: uuid.UUID | None = None,
        correction_reason: str | None = None,
        now: datetime | None = None,
    ) -> AppendResult:
        state = self.scope.write_state(state_code)
        event_type, source_mode = LedgerEventType(event_type), SourceMode(source_mode)
        verification_result = VerificationResult(verification_result)
        digest = payload_hash(raw_payload)
        existing = self.db.scalar(
            sa.select(PaymentEventLedger).where(PaymentEventLedger.idempotency_key == idempotency_key)
        )
        if existing is not None:
            self.scope.require(existing.state_code)
            if existing.source_payload_hash != digest:
                raise LedgerConflict("this idempotency key was already used for a different payload")
            return AppendResult(existing, created=False)
        is_synthetic = source_mode is SourceMode.MOCK
        if is_synthetic:
            verification_result = VerificationResult.UNVERIFIED
        elif verification_result is VerificationResult.SIGNATURE_VALID and source_mode is not SourceMode.LIVE:
            raise LedgerError("only a live source can have a verified signature")
        self._check_subject_state(state, worker_id, claim_id, payment_batch_id)
        now = now or utcnow()
        event = PaymentEventLedger(
            state_code=state, worker_id=worker_id, claim_id=claim_id,
            payment_batch_id=payment_batch_id, payment_status_event_id=payment_status_event_id,
            external_system=external_system, external_reference=external_reference,
            event_type=event_type.value, previous_status=previous_status, new_status=new_status,
            source_timestamp=source_timestamp, received_at=now,
            verification_result=verification_result.value, source_payload_hash=digest,
            correlation_id=correlation_id, idempotency_key=idempotency_key,
            actor_identity=actor_identity, source_mode=source_mode.value, is_synthetic=is_synthetic,
            correction_of_event_id=correction_of_event_id, correction_reason=correction_reason,
            sync_run_id=sync_run_id,
        )
        self.db.add(event)
        self.db.flush()
        clean, _removed = strip_personal_fields(raw_payload)
        self.db.add(
            IntegrationRawPayload(
                state_code=state, ledger_event_id=event.id,
                encrypted_payload=self.box.encrypt(canonical_json(clean).encode("utf-8")),
                payload_hash=digest,
                retain_until=now + timedelta(days=self.settings.integration_payload_retention_days),
            )
        )
        self.db.flush()
        return AppendResult(event, created=True)

    def correct(
        self,
        original: PaymentEventLedger,
        *,
        reason: str,
        idempotency_key: str,
        actor_identity: str,
        raw_payload: dict,
        new_status: str | None = None,
        source_timestamp: datetime | None = None,
        verification_result: VerificationResult = VerificationResult.UNVERIFIED,
    ) -> AppendResult:
        """Record a correction of `original`. The original is left exactly as it was."""
        self.scope.require(original.state_code)
        if not reason.strip():
            raise LedgerError("a correction needs a reason")
        if original.event_type == LedgerEventType.CORRECTION.value:
            raise LedgerError("correct the original event, not a correction")
        return self.append(
            event_type=LedgerEventType.CORRECTION, external_system=original.external_system,
            idempotency_key=idempotency_key, actor_identity=actor_identity,
            source_mode=SourceMode(original.source_mode), raw_payload=raw_payload,
            worker_id=original.worker_id, claim_id=original.claim_id,
            payment_batch_id=original.payment_batch_id,
            external_reference=original.external_reference, previous_status=original.new_status,
            new_status=new_status, source_timestamp=source_timestamp,
            verification_result=verification_result, correlation_id=original.correlation_id,
            state_code=original.state_code, correction_of_event_id=original.id,
            correction_reason=reason.strip()[:240],
        )

    def history(
        self,
        *,
        claim_id: uuid.UUID | None = None,
        worker_id: uuid.UUID | None = None,
        include_synthetic: bool = True,
    ) -> list[PaymentEventLedger]:
        statement = sa.select(PaymentEventLedger)
        if claim_id is not None:
            statement = statement.where(PaymentEventLedger.claim_id == claim_id)
        if worker_id is not None:
            statement = statement.where(PaymentEventLedger.worker_id == worker_id)
        if not include_synthetic:
            statement = statement.where(PaymentEventLedger.is_synthetic.is_(False))
        statement = self.scope.apply(statement, PaymentEventLedger).order_by(
            PaymentEventLedger.received_at, PaymentEventLedger.id
        )
        return list(self.db.scalars(statement))

    @staticmethod
    def corrected_ids(events: list[PaymentEventLedger]) -> set[uuid.UUID]:
        """IDs of events that a later correction points at (still shown, marked as corrected)."""
        return {e.correction_of_event_id for e in events if e.correction_of_event_id}

    def read_raw_payload(self, event: PaymentEventLedger) -> dict | None:
        """Decrypt the stored payload, or None once retention has removed it."""
        import json

        self.scope.require(event.state_code)
        row = self.db.scalar(
            sa.select(IntegrationRawPayload).where(IntegrationRawPayload.ledger_event_id == event.id)
        )
        return None if row is None else json.loads(self.box.decrypt(row.encrypted_payload))

    def purge_expired_payloads(self, now: datetime | None = None) -> int:
        """Delete raw payloads past their retention date. The ledger rows are untouched."""
        statement = sa.delete(IntegrationRawPayload).where(
            IntegrationRawPayload.retain_until <= (now or utcnow())
        )
        if not self.scope.all_states:
            statement = statement.where(IntegrationRawPayload.state_code == (self.scope.state_code or ""))
        result = self.db.execute(statement)
        self.db.flush()
        return result.rowcount or 0
