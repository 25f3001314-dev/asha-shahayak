"""Runs one synchronisation of one connector and records exactly what happened.

Guarantees:
* A connector that may not contact an external system (status) is not run in LIVE mode; a
  DISABLED connector is never run.
* Each record is stored through the ledger's idempotency, so replays and overlapping batches add
  nothing. Re-importing the same file is recognised by its checksum (cursor and run key).
* A record that cannot be stored goes to the dead-letter queue and the run is PARTIAL. The rest
  of the batch is still stored, and the cursor advances (the poison record is not lost: it is
  in the queue).
* A source failure never raises out of here: the run is FAILED, the cursor does not move, an error
  is logged, and `SyncResult.retryable` tells the job runner whether to try again.
* Synthetic (mock) data is stored as synthetic. Attestation needs a named officer and a file.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...config import Settings
from ...connectors.base import Connector
from ...db.base import utcnow
from ...db.enums import (
    ConnectorStatus, ErrorSeverity, IntegrationStatus, SourceMode, VerificationResult,
)
from ...db.models import ConnectorStatusHistory, ConnectorSyncRun, IntegrationConnector, IntegrationErrorLog
from ..access import StateScope
from ..adapters.base import SyncBatch
from ..core.crypto import SecretBox
from ..core.integration_health import evaluate_health
from ..ledger import LedgerConflict, LedgerError
from ..service import ConnectorService
from ..status import CONNECTED, StatusError, may_contact_external
from ..tracking.event_store import EventStore, ObservedEvent
from .cursor_manager import CursorManager
from .dead_letter_queue import DeadLetterQueue
from .retry_manager import RetryPolicy, error_code, is_retryable, safe_message

MAX_PAGES = 100


class SyncRefused(Exception):
    """The connector may not be run (wrong mode, disabled, not allowed to contact out)."""


@dataclass
class SyncResult:
    run: ConnectorSyncRun
    status: str
    received: int = 0
    created: int = 0
    duplicates: int = 0
    rejected: int = 0
    skipped_duplicate_file: bool = False
    error: str | None = None
    retryable: bool = False

    @property
    def ok(self) -> bool:
        return self.status in (IntegrationStatus.SUCCESS.value, IntegrationStatus.PARTIAL.value)


class SyncEngine:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox, settings: Settings, *,
                 policy: RetryPolicy | None = None):
        self.db, self.scope, self.box, self.settings = db, scope, box, settings
        self.policy = policy or RetryPolicy()
        self.store = EventStore(db, scope, box, settings)
        self.cursors = CursorManager(db, scope)
        self.dead_letters = DeadLetterQueue(db, scope, box)

    # --- checks -----------------------------------------------------------------------
    def _check_runnable(self, connector: IntegrationConnector, adapter: Connector) -> None:
        self.scope.require(connector.state_code)
        if not connector.enabled or connector.status == ConnectorStatus.DISABLED.value:
            raise SyncRefused("this connector is disabled")
        if SourceMode(connector.mode) is not adapter.mode:
            raise SyncRefused("the adapter's mode does not match the connector's mode")
        if adapter.mode is SourceMode.LIVE and not may_contact_external(connector.status):
            raise SyncRefused(f"a live connector in status {connector.status} may not contact the external system")

    # --- one run ----------------------------------------------------------------------
    def run(
        self, connector: IntegrationConnector, adapter: Connector, *, stream: str = "payments",
        actor_identity: str, attested_by: str | None = None, attempt: int = 1,
        user_id: uuid.UUID | None = None, now: datetime | None = None, sync_job_id: uuid.UUID | None = None,
    ) -> SyncResult:
        self._check_runnable(connector, adapter)
        if attested_by is not None and adapter.mode is not SourceMode.FILE_IMPORT:
            raise SyncRefused("only a file import can be attested")
        now = now or utcnow()
        file_key = getattr(adapter, "checksum", None)
        run_key = f"{connector.id}:{stream}:{file_key}" if file_key else None
        if run_key:
            earlier = self.db.scalar(sa.select(ConnectorSyncRun).where(ConnectorSyncRun.idempotency_key == run_key))
            if earlier is not None:
                return SyncResult(earlier, earlier.status, skipped_duplicate_file=True)
        cursor_before = self.cursors.get(connector, stream)
        run = ConnectorSyncRun(
            state_code=connector.state_code, connector_id=connector.id, operation=f"sync:{stream}"[:40],
            status=IntegrationStatus.STARTED.value, attempt=attempt, started_at=now,
            cursor_before=cursor_before, actor_user_id=user_id,
        )
        self.db.add(run)
        self.db.flush()
        result = SyncResult(run, IntegrationStatus.STARTED.value)
        verification = (
            VerificationResult.ATTESTED if attested_by else VerificationResult.SCHEMA_VALID
        )
        who = f"{actor_identity}; attested by {attested_by}" if attested_by else actor_identity
        cursor = cursor_before
        try:
            adapter.authenticate()
            for _ in range(MAX_PAGES):
                batch: SyncBatch = adapter.synchronize(cursor=cursor)
                self._store_batch(connector, batch, result, run, who, verification, now, sync_job_id)
                cursor = batch.next_cursor
                if not batch.metadata.get("has_more"):
                    break
        except Exception as error:  # a source failure is a result, not a crash
            return self._fail(connector, result, run, error, now)
        run.cursor_after = cursor
        self.cursors.advance(connector, stream, cursor, now)
        run.records_received, run.records_accepted, run.records_rejected = (
            result.received, result.created, result.rejected)
        result.status = (IntegrationStatus.PARTIAL if result.rejected else IntegrationStatus.SUCCESS).value
        run.status, run.finished_at = result.status, now
        if run_key:
            run.idempotency_key = run_key
        self.db.flush()
        self._after_run(connector, now)
        return result

    def _store_batch(self, connector, batch: SyncBatch, result: SyncResult, run, who, verification, now, job_id):
        for observed in batch.events:
            result.received += 1
            try:
                with self.db.begin_nested():
                    recorded = self.store.record(
                        observed, actor_identity=who, verification=verification, sync_run_id=run.id,
                        state_code=connector.state_code, now=now,
                    )
            except (LedgerError, ValueError, sa.exc.IntegrityError) as error:
                code = (
                    "ledger_conflict" if isinstance(error, LedgerConflict)
                    else "ledger_refused" if isinstance(error, LedgerError) else "invalid_record"
                )
                self.dead_letters.add_record(
                    connector, observed, reason_code=code, reason=safe_message(error),
                    sync_run_id=run.id, sync_job_id=job_id,
                    verification=verification.value,
                )
                result.rejected += 1
                continue
            if recorded.created:
                result.created += 1
            else:
                result.duplicates += 1

    def _fail(self, connector, result: SyncResult, run, error: Exception, now: datetime) -> SyncResult:
        retryable = is_retryable(error)
        code = error_code(error)
        run.status, run.finished_at = IntegrationStatus.FAILED.value, now
        run.error_code = code[:60]
        run.records_received, run.records_accepted, run.records_rejected = (
            result.received, result.created, result.rejected)
        if retryable:
            run.next_retry_at = self.policy.next_run(run.attempt, now)
        self.db.add(IntegrationErrorLog(
            state_code=connector.state_code, connector_id=connector.id, sync_run_id=run.id,
            error_code=code[:60], severity=ErrorSeverity.ERROR.value, message=safe_message(error),
            retryable=retryable,
        ))
        self.db.flush()
        result.status, result.error, result.retryable = IntegrationStatus.FAILED.value, safe_message(error), retryable
        self._after_run(connector, now)
        return result

    # --- status follows health ----------------------------------------------------------
    def _after_run(self, connector: IntegrationConnector, now: datetime) -> None:
        """Move a connector to SYNC_FAILED/DEGRADED after repeated trouble, and back to its
        connected status once a sync succeeds again. Never invents a connected status."""
        if not may_contact_external(connector.status):
            return
        service = ConnectorService(self.db, self.scope)
        health = evaluate_health(self.db, self.scope, connector, now=now)
        target = health.recommended_status
        if target is None and connector.status in (ConnectorStatus.SYNC_FAILED.value, ConnectorStatus.DEGRADED.value):
            target = self._recovery_status(connector)
        if target is None or target.value == connector.status:
            return
        try:
            service.transition(connector, target, reason=f"automatic: {health.reason}")
        except StatusError:
            pass  # the rules do not allow it; the status stays as it is

    def _recovery_status(self, connector: IntegrationConnector) -> ConnectorStatus:
        last = self.db.scalar(
            sa.select(ConnectorStatusHistory.new_status).where(
                ConnectorStatusHistory.connector_id == connector.id,
                ConnectorStatusHistory.new_status.in_([s.value for s in CONNECTED]),
            ).order_by(ConnectorStatusHistory.occurred_at.desc()).limit(1)
        )
        if last:
            try:
                from ..status import check_transition

                check_transition(
                    connector.status, last, mode=connector.mode,
                    authorization_reference=connector.authorization_reference,
                    authorized_by=connector.authorized_by_user_id,
                    production_test_passed=connector.production_test_passed_at is not None
                    and bool(connector.production_test_evidence),
                )
                return ConnectorStatus(last)
            except StatusError:
                pass
        return ConnectorStatus.CONFIGURED

    # --- dead letters ------------------------------------------------------------------
    def replay_dead_letter(self, connector: IntegrationConnector, item, *, user_id: uuid.UUID, reason: str,
                           actor_identity: str, attested_by: str | None = None, now: datetime | None = None) -> bool:
        """Try the stored record again. True when it was stored (or already present)."""
        observed: ObservedEvent | None = self.dead_letters.payload(item)
        if observed is None:
            raise SyncRefused("this item has no record to replay")
        stored = self.dead_letters.stored_verification(item)
        verification = (
            VerificationResult.ATTESTED if attested_by
            else VerificationResult(stored) if stored in {VerificationResult.ATTESTED.value,
                                                          VerificationResult.SCHEMA_VALID.value}
            else VerificationResult.SCHEMA_VALID)
        self.store.record(
            observed, actor_identity=actor_identity, verification=verification,
            state_code=item.state_code, now=now,
        )
        self.dead_letters.mark_replayed(item, user_id, reason, now)
        return True
