"""Scheduling and running jobs.

`enqueue_due` adds a poll job for a connector only when polling is permitted: its saved
configuration sets `poll_interval_minutes`, the connector is enabled and not disabled, a LIVE
connector's status allows contact, and no poll is already waiting. File-import connectors are
never polled (a person provides the file). `run_pending` is what a worker process calls on a
timer: it claims due jobs and runs each through the sync engine, retrying with backoff and
dead-lettering when attempts run out. Nothing here assumes a real-time webhook."""

from collections.abc import Callable
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...config import Settings
from ...connectors.base import Connector
from ...db.base import utcnow
from ...db.enums import ConnectorStatus, SourceMode
from ...db.models import ConnectorSyncRun, IntegrationConnector, SyncJob
from ..access import StateScope
from ..core.crypto import SecretBox
from ..core.integration_config import load_config
from ..status import may_contact_external
from .dead_letter_queue import DeadLetterQueue
from .retry_manager import RetryPolicy
from .sync_engine import SyncEngine, SyncRefused
from .sync_jobs import JobQueue

AdapterFactory = Callable[[IntegrationConnector], Connector]


def poll_interval(db: Session, scope: StateScope, connector: IntegrationConnector) -> timedelta | None:
    config = load_config(db, scope, connector.connector_code)
    minutes = (config.settings or {}).get("poll_interval_minutes") if config else None
    return timedelta(minutes=minutes) if isinstance(minutes, int) and minutes > 0 else None


def enqueue_due(db: Session, scope: StateScope, *, now: datetime | None = None, policy: RetryPolicy | None = None) -> list[SyncJob]:
    now = now or utcnow()
    queue = JobQueue(db, scope, policy)
    jobs: list[SyncJob] = []
    connectors = db.scalars(scope.apply(sa.select(IntegrationConnector), IntegrationConnector))
    for connector in connectors:
        mode = SourceMode(connector.mode)
        if (not connector.enabled or connector.status == ConnectorStatus.DISABLED.value
                or mode is SourceMode.FILE_IMPORT
                or (mode is SourceMode.LIVE and not may_contact_external(connector.status))):
            continue
        interval = poll_interval(db, scope, connector)
        if interval is None:
            continue
        last = db.scalar(sa.select(sa.func.max(ConnectorSyncRun.started_at)).where(
            ConnectorSyncRun.connector_id == connector.id))
        if last is not None and now - last < interval:
            continue
        jobs.append(queue.enqueue(connector, job_type="poll", stream="payments", now=now))
    return jobs


def run_pending(
    db: Session, scope: StateScope, box: SecretBox, settings: Settings, factory: AdapterFactory, *,
    worker: str = "worker-1", now: datetime | None = None, limit: int = 20, policy: RetryPolicy | None = None,
) -> list[tuple[SyncJob, str]]:
    """Run due jobs. Returns (job, outcome) pairs; outcome is succeeded, retry or dead."""
    now = now or utcnow()
    policy = policy or RetryPolicy()
    queue = JobQueue(db, scope, policy)
    engine = SyncEngine(db, scope, box, settings, policy=policy)
    done: list[tuple[SyncJob, str]] = []
    for _ in range(limit):
        job = queue.claim_next(worker, now=now)
        if job is None:
            break
        connector = db.get(IntegrationConnector, job.connector_id)
        try:
            result = engine.run(
                connector, factory(connector), stream=job.stream, actor_identity=f"sync-worker:{worker}",
                attempt=job.attempt, now=now, sync_job_id=job.id,
            )
            error, retryable = result.error, result.retryable
        except SyncRefused as refusal:
            result, error, retryable = None, str(refusal), False
        except Exception as unexpected:  # a connector bug must not stop the queue
            result, error, retryable = None, f"{type(unexpected).__name__}", False
        if result is not None and result.ok:
            queue.succeed(job, now)
            done.append((job, "succeeded"))
            continue
        dead = queue.fail(job, error or "failed", retryable=retryable, now=now)
        if dead:
            DeadLetterQueue(db, scope, box).add_job(
                connector, job.id, reason_code="retries_exhausted" if retryable else "not_retryable",
                reason=(error or "failed")[:240],
            )
        done.append((job, "dead" if dead else "retry"))
    return done
