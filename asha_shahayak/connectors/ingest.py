"""Turn connector output into recorded payment facts, and decide what they prove.

The rules, in one place:

* A record only ever touches payments of its own mode. A mock record cannot alter a real
  (file or live) payment, and a file record cannot alter a mock one.
* Recording an event is not the same as believing it. A payment becomes `success` only if
  the event is authoritative: attested by a named officer (file import) or delivered by a
  self-authenticating live connector. Nothing else gets there, and the database refuses
  the attempt even if this code were wrong.
* The same event (same source, same ID) is recorded once, so re-uploading a file or
  re-running a feed changes nothing.
* A claim's `paid_amount_paise` is the sum of confirmed payments, never of approvals.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..db.enums import (
    BatchStatus,
    ConfirmationSource,
    IntegrationDirection,
    IntegrationStatus,
    SourceMode,
    TransactionKind,
    TransactionStatus,
)
from ..db.models import (
    Claim,
    IntegrationLog,
    PaymentBatch,
    PaymentStatusEvent,
    PaymentTransaction,
)
from .base import Connector, ConnectorError, PaymentStatusRecord

MAX_ERRORS_SHOWN = 20


class IngestRefused(ConnectorError):
    """The request itself was not allowed (permissions, misuse). Nothing was recorded."""

    code = "ingest_refused"


@dataclass
class IngestResult:
    log_id: uuid.UUID
    status: str
    received: int = 0
    accepted: int = 0
    duplicates: int = 0
    rejected: int = 0
    confirmed_payments: int = 0
    errors: list[str] = field(default_factory=list)
    replayed: bool = False  # True when an idempotency key matched an earlier import


def confirmed_paid_paise(db: Session, claim_id: uuid.UUID) -> int:
    """What has actually been paid: confirmed, un-reversed payment transactions only."""
    total = db.scalar(
        sa.select(sa.func.coalesce(sa.func.sum(PaymentTransaction.amount_paise), 0)).where(
            PaymentTransaction.claim_id == claim_id,
            PaymentTransaction.kind == TransactionKind.PAYMENT.value,
            PaymentTransaction.status == TransactionStatus.SUCCESS.value,
            PaymentTransaction.confirmation_source != ConfirmationSource.NONE.value,
        )
    )
    return int(total or 0)


class PaymentIngestService:
    def __init__(
        self, db: Session, *, actor: Principal | None, now: datetime | None = None
    ) -> None:
        self.db = db
        self.actor = actor
        self._now = now

    def _clock(self) -> datetime:
        return self._now or datetime.now(timezone.utc)

    # --- entry point -------------------------------------------------------------
    def ingest(
        self,
        connector: Connector,
        *,
        attest: bool = False,
        idempotency_key: str | None = None,
    ) -> IngestResult:
        self._authorise(connector, attest)
        if idempotency_key:
            earlier = self.db.scalar(
                sa.select(IntegrationLog).where(IntegrationLog.idempotency_key == idempotency_key)
            )
            if earlier is not None:
                return self._result_from_log(earlier)

        log = IntegrationLog(
            connector=connector.name,
            operation="fetch_payment_status",
            mode=connector.mode.value,
            direction=IntegrationDirection.INBOUND.value,
            status=IntegrationStatus.STARTED.value,
            started_at=self._clock(),
            idempotency_key=idempotency_key,
            source_checksum=getattr(connector, "checksum", None),
            actor_user_id=self.actor.user_id if self.actor else None,
            request_id=_request_id(),
            detail={"attested": attest, "file": getattr(connector, "filename", None)},
        )
        self.db.add(log)
        self.db.commit()  # the attempt is on record even if everything below fails

        result = IngestResult(log_id=log.id, status=IntegrationStatus.STARTED.value)
        try:
            records = list(connector.fetch_payment_status())
        except ConnectorError as error:  # carries a specific code, e.g. invalid_file
            result.errors.append(str(error))
            return self._finish(log, result, IntegrationStatus.FAILED, error.code, str(error))

        result.received = len(records)
        try:
            for record in records:
                self._ingest_one(connector, record, attest, result)
            self.db.commit()
        except Exception as error:  # unexpected: undo everything this import changed
            self.db.rollback()
            result.errors.append("import aborted; no records were kept")
            self._finish(log, result, IntegrationStatus.FAILED, type(error).__name__, "unexpected error")
            raise
        status = (
            IntegrationStatus.SUCCESS if result.rejected == 0 else IntegrationStatus.PARTIAL
        )
        return self._finish(log, result, status, None, None)

    # --- rules ----------------------------------------------------------------------
    def _authorise(self, connector: Connector, attest: bool) -> None:
        if self.actor is None:
            if connector.mode is not SourceMode.MOCK or attest:
                raise IngestRefused("a signed-in person is required for this import")
            return
        if not self.actor.has(Permission.PAYMENTS_IMPORT):
            raise IngestRefused("you do not have permission to import payment records")
        if attest:
            if connector.mode is not SourceMode.FILE_IMPORT:
                raise IngestRefused("only an imported file can be attested; mock data never can")
            if not self.actor.has(Permission.PAYMENTS_ATTEST) or self.actor.user_id is None:
                raise IngestRefused("you do not have permission to attest payment records")

    def _ingest_one(
        self, connector: Connector, record: PaymentStatusRecord, attest: bool, result: IngestResult
    ) -> None:
        mode = connector.mode
        authoritative = (attest and mode is SourceMode.FILE_IMPORT) or connector.self_authenticating
        try:
            with self.db.begin_nested():  # a bad row rolls back alone
                outcome = self._apply(connector, record, authoritative)
        except (ValueError, IntegrityError) as error:
            result.rejected += 1
            if len(result.errors) < MAX_ERRORS_SHOWN:
                reason = str(error.orig) if isinstance(error, IntegrityError) else str(error)
                result.errors.append(f"{record.external_event_id}: {reason.splitlines()[0][:160]}")
            return
        if outcome == "duplicate":
            result.duplicates += 1
        else:
            result.accepted += 1
            if outcome == "confirmed":
                result.confirmed_payments += 1

    def _apply(self, connector: Connector, record: PaymentStatusRecord, authoritative: bool) -> str:
        mode = connector.mode
        already = self.db.scalar(
            sa.select(PaymentStatusEvent.id).where(
                PaymentStatusEvent.source == connector.name,
                PaymentStatusEvent.external_event_id == record.external_event_id,
            )
        )
        if already is not None:
            return "duplicate"

        claim = self._claim(record)
        batch = self._batch(record)
        transaction = self._transaction(record, mode, claim)
        new_status = record.resulting_status
        if new_status is not None and transaction is None:
            raise ValueError(f"no {mode.value} payment with reference {record.transaction_reference!r}")
        if transaction is None and claim is None and batch is None:
            raise ValueError("matches no claim, batch or payment")
        if claim is None and transaction is not None:
            claim = self.db.get(Claim, transaction.claim_id)

        attester = self.actor.user_id if (authoritative and mode is SourceMode.FILE_IMPORT and self.actor) else None
        self.db.add(
            PaymentStatusEvent(
                transaction_id=transaction.id if transaction else None,
                batch_id=(batch.id if batch else (transaction.batch_id if transaction else None)),
                claim_id=claim.id if claim else None,
                event_type=record.event_type.value,
                source=connector.name,
                source_mode=mode.value,
                is_authoritative=authoritative,
                attested_by_user_id=attester,
                external_event_id=record.external_event_id,
                occurred_at=record.occurred_at,
                recorded_at=self._clock(),
                failure_code=record.failure_code,
                failure_reason=record.failure_reason,
                payload=record.raw or None,
            )
        )
        self.db.flush()

        if transaction is None or new_status is None:
            return "recorded"
        if not (authoritative or mode is SourceMode.MOCK):
            return "recorded"  # reported by an unattested file: evidence, not a status change
        if new_status is TransactionStatus.SUCCESS and not authoritative:
            return "recorded"  # a mock "success" is shown as an event, never as a payment
        self._update_transaction(connector, transaction, record, new_status, authoritative, attester)
        if claim is not None:
            claim.paid_amount_paise = confirmed_paid_paise(self.db, claim.id)
        self.db.flush()
        return "confirmed" if (new_status is TransactionStatus.SUCCESS and authoritative) else "recorded"

    def _update_transaction(
        self,
        connector: Connector,
        transaction: PaymentTransaction,
        record: PaymentStatusRecord,
        new_status: TransactionStatus,
        authoritative: bool,
        attester: uuid.UUID | None,
    ) -> None:
        transaction.status = new_status.value
        if record.pfms_reference:
            transaction.pfms_reference = record.pfms_reference
        if record.fams_reference:
            transaction.fams_reference = record.fams_reference
        if record.payment_file_date:
            transaction.payment_file_date = record.payment_file_date
        if new_status is TransactionStatus.PROCESSING:
            transaction.processing_at = record.occurred_at or self._clock()
        else:
            transaction.response_at = record.occurred_at or self._clock()
        if new_status in (TransactionStatus.FAILED, TransactionStatus.RETURNED):
            transaction.failure_code = record.failure_code
            transaction.failure_reason = record.failure_reason
        if new_status is TransactionStatus.SUCCESS:
            transaction.confirmation_source = (
                connector.confirmation_source.value
                if connector.self_authenticating
                else ConfirmationSource.ATTESTED_FILE_IMPORT.value
            )
            transaction.confirmed_by_user_id = attester
            transaction.confirmed_at = self._clock()

    # --- lookups -------------------------------------------------------------------
    def _claim(self, record: PaymentStatusRecord) -> Claim | None:
        if not record.claim_number:
            return None
        claim = self.db.scalar(sa.select(Claim).where(Claim.claim_number == record.claim_number))
        if claim is None:
            raise ValueError(f"unknown claim {record.claim_number!r}")
        return claim

    def _batch(self, record: PaymentStatusRecord) -> PaymentBatch | None:
        if not record.batch_number:
            return None
        batch = self.db.scalar(
            sa.select(PaymentBatch).where(PaymentBatch.batch_number == record.batch_number)
        )
        if batch is None:
            raise ValueError(f"unknown batch {record.batch_number!r}")
        return batch

    def _transaction(
        self, record: PaymentStatusRecord, mode: SourceMode, claim: Claim | None
    ) -> PaymentTransaction | None:
        if not record.transaction_reference:
            return None
        transaction = self.db.scalar(
            sa.select(PaymentTransaction).where(
                PaymentTransaction.transaction_reference == record.transaction_reference,
                PaymentTransaction.source_mode == mode.value,
            )
        )
        if transaction is not None and claim is not None and transaction.claim_id != claim.id:
            raise ValueError("that payment reference belongs to a different claim")
        return transaction

    # --- bookkeeping -------------------------------------------------------------------
    def _finish(
        self,
        log: IntegrationLog,
        result: IngestResult,
        status: IntegrationStatus,
        error_code: str | None,
        error_message: str | None,
    ) -> IngestResult:
        result.status = status.value
        log.status = status.value
        log.finished_at = max(self._clock(), log.started_at)
        log.records_received = result.received
        log.records_accepted = result.accepted
        log.records_rejected = result.rejected
        log.error_code = error_code
        log.error_message = error_message
        log.detail = {
            **(log.detail or {}),
            "duplicates": result.duplicates,
            "confirmed_payments": result.confirmed_payments,
            "errors": result.errors[:MAX_ERRORS_SHOWN],
        }
        record_audit(
            self.db,
            action="payments.import",
            outcome=_outcome(status),
            principal=self.actor,
            resource_type="integration_log",
            resource_id=str(log.id),
            detail={
                "connector": log.connector,
                "mode": log.mode,
                "received": result.received,
                "accepted": result.accepted,
                "rejected": result.rejected,
                "confirmed_payments": result.confirmed_payments,
                "attested": (log.detail or {}).get("attested"),
            },
        )
        self.db.commit()
        return result

    @staticmethod
    def _result_from_log(log: IntegrationLog) -> IngestResult:
        detail = log.detail or {}
        return IngestResult(
            log_id=log.id,
            status=log.status,
            received=log.records_received,
            accepted=log.records_accepted,
            rejected=log.records_rejected,
            duplicates=detail.get("duplicates", 0),
            confirmed_payments=detail.get("confirmed_payments", 0),
            errors=list(detail.get("errors", [])),
            replayed=True,
        )


def _outcome(status: IntegrationStatus):
    from ..db.enums import AuditOutcome

    return AuditOutcome.FAILURE if status is IntegrationStatus.FAILED else AuditOutcome.SUCCESS


def _request_id() -> str | None:
    from ..audit import request_id_var

    return request_id_var.get()


def create_mock_payment_batch(
    db: Session, claims: list[Claim], *, actor: Principal | None = None
) -> PaymentBatch:
    """Set up simulated payments for approved claims so the mock connector has something to
    report on. Everything created is mode `mock`, so the database will never let any of it
    count as a confirmed payment."""
    stamp = uuid.uuid4().hex[:10].upper()
    batch = PaymentBatch(
        batch_number=f"MOCK-{stamp}",
        state_code=claims[0].state_code if claims else "XX",
        source_mode=SourceMode.MOCK.value,
        status=BatchStatus.CREATED.value,
        created_by_user_id=actor.user_id if actor else None,
    )
    db.add(batch)
    db.flush()
    total = 0
    for claim in claims:
        if not claim.approved_amount_paise or claim.approved_amount_paise <= 0:
            raise ValueError(f"claim {claim.claim_number} has no approved amount to pay")
        db.add(
            PaymentTransaction(
                batch_id=batch.id,
                claim_id=claim.id,
                worker_id=claim.worker_id,
                amount_paise=claim.approved_amount_paise,
                approved_amount_paise=claim.approved_amount_paise,
                status=TransactionStatus.SUBMITTED.value,
                source_mode=SourceMode.MOCK.value,
                transaction_reference=f"MOCK-TXN-{claim.claim_number}",
            )
        )
        total += claim.approved_amount_paise
    batch.total_amount_paise = total
    batch.transaction_count = len(claims)
    db.flush()
    return batch
