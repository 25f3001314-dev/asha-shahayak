"""A small database-backed job queue (no broker, no new infrastructure).

Workers call `claim_next`. On PostgreSQL the claim uses FOR UPDATE SKIP LOCKED, so two
workers never take the same job; on SQLite (single process) the status check is enough. A job
whose worker died (lease expired) is put back by `recover_stuck`, which is the recovery path
after downtime."""

import uuid
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.base import utcnow
from ...db.enums import SyncJobStatus
from ...db.models import IntegrationConnector, SyncJob
from ..access import StateScope
from .retry_manager import RetryPolicy

DEFAULT_LEASE = timedelta(minutes=15)


class JobQueue:
    def __init__(self, db: Session, scope: StateScope, policy: RetryPolicy | None = None):
        self.db, self.scope, self.policy = db, scope, policy or RetryPolicy()

    def enqueue(
        self, connector: IntegrationConnector, *, job_type: str = "poll", stream: str = "payments",
        params: dict | None = None, run_after: datetime | None = None, now: datetime | None = None,
        dedupe: bool = True,
    ) -> SyncJob:
        """Queue a job. With `dedupe`, an identical pending job (same connector, type, stream)
        is returned instead of a second one, so a scheduler tick cannot pile up work."""
        self.scope.require(connector.state_code)
        if dedupe:
            pending = self.db.scalar(
                sa.select(SyncJob).where(
                    SyncJob.connector_id == connector.id, SyncJob.job_type == job_type,
                    SyncJob.stream == stream,
                    SyncJob.status.in_([SyncJobStatus.QUEUED.value, SyncJobStatus.RUNNING.value,
                                        SyncJobStatus.FAILED.value]),
                )
            )
            if pending is not None:
                return pending
        now = now or utcnow()
        job = SyncJob(
            state_code=connector.state_code, connector_id=connector.id, job_type=job_type, stream=stream,
            params=params, max_attempts=self.policy.max_attempts, run_after=run_after or now,
            status=SyncJobStatus.QUEUED.value,
        )
        self.db.add(job)
        self.db.flush()
        return job

    def claim_next(self, worker: str, *, now: datetime | None = None, lease: timedelta = DEFAULT_LEASE) -> SyncJob | None:
        """Take the oldest due job (queued, or failed and past its retry time)."""
        now = now or utcnow()
        self.recover_stuck(now=now, lease=lease)
        statement = self.scope.apply(
            sa.select(SyncJob).where(
                SyncJob.status.in_([SyncJobStatus.QUEUED.value, SyncJobStatus.FAILED.value]),
                SyncJob.run_after <= now,
            ),
            SyncJob,
        ).order_by(SyncJob.run_after, SyncJob.id).limit(1).with_for_update(skip_locked=True)
        job = self.db.scalar(statement)
        if job is None:
            return None
        job.status, job.locked_by, job.locked_at = SyncJobStatus.RUNNING.value, worker[:80], now
        job.attempt += 1
        self.db.flush()
        return job

    def recover_stuck(self, *, now: datetime | None = None, lease: timedelta = DEFAULT_LEASE) -> int:
        """Put back jobs whose worker stopped. Their attempt still counts."""
        now = now or utcnow()
        stuck = list(self.db.scalars(self.scope.apply(
            sa.select(SyncJob).where(SyncJob.status == SyncJobStatus.RUNNING.value, SyncJob.locked_at <= now - lease),
            SyncJob,
        )))
        for job in stuck:
            job.status, job.locked_by, job.locked_at = SyncJobStatus.FAILED.value, None, None
            job.last_error = "worker stopped before finishing; job recovered"
            job.run_after = now
        self.db.flush()
        return len(stuck)

    def succeed(self, job: SyncJob, now: datetime | None = None) -> None:
        job.status, job.finished_at = SyncJobStatus.SUCCEEDED.value, now or utcnow()
        job.locked_by = job.locked_at = None
        job.last_error = None
        self.db.flush()

    def fail(self, job: SyncJob, message: str, *, retryable: bool, now: datetime | None = None) -> bool:
        """Record a failed attempt. Returns True when the job is now DEAD (needs a dead-letter item)."""
        now = now or utcnow()
        job.last_error = message[:240]
        job.locked_by = job.locked_at = None
        if retryable and job.attempt < job.max_attempts:
            job.status, job.run_after = SyncJobStatus.FAILED.value, self.policy.next_run(job.attempt, now)
            self.db.flush()
            return False
        job.status, job.finished_at = SyncJobStatus.DEAD.value, now
        self.db.flush()
        return True

    def counts(self) -> dict[str, int]:
        rows = self.db.execute(self.scope.apply(
            sa.select(SyncJob.status, sa.func.count()).group_by(SyncJob.status), SyncJob
        ))
        return {status: count for status, count in rows}

    def get(self, job_id: uuid.UUID) -> SyncJob | None:
        return self.db.scalar(self.scope.apply(sa.select(SyncJob).where(SyncJob.id == job_id), SyncJob))
