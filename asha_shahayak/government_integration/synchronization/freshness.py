"""Sync health metrics and data-freshness indicators.

Freshness answers one question for a reader: how old is the newest data from this connector,
and is it real? A connector that never synced, or whose last success is older than
`stale_after`, is reported as such. Mock connectors are always labelled synthetic."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.base import utcnow
from ...db.enums import DeadLetterStatus, IntegrationStatus, SourceMode, SyncJobStatus
from ...db.models import ConnectorSyncRun, DeadLetterItem, IntegrationConnector, SyncJob
from ..access import StateScope
from ..status import may_contact_external

DEFAULT_STALE_AFTER = timedelta(hours=48)


@dataclass(frozen=True)
class Freshness:
    state: str  # fresh | stale | never
    last_success_at: datetime | None
    age_seconds: int | None
    data_origin: str  # real | synthetic | file
    note: str


def freshness(
    db: Session, scope: StateScope, connector: IntegrationConnector, *, now: datetime | None = None,
    stale_after: timedelta = DEFAULT_STALE_AFTER,
) -> Freshness:
    scope.require(connector.state_code)
    now = now or utcnow()
    last = db.scalar(
        sa.select(sa.func.max(ConnectorSyncRun.finished_at)).where(
            ConnectorSyncRun.connector_id == connector.id,
            ConnectorSyncRun.status.in_([IntegrationStatus.SUCCESS.value, IntegrationStatus.PARTIAL.value]),
        )
    )
    mode = SourceMode(connector.mode)
    origin = "synthetic" if mode is SourceMode.MOCK else "file" if mode is SourceMode.FILE_IMPORT else "real"
    if last is None:
        return Freshness("never", None, None, origin, "No successful synchronisation yet.")
    age = int((now - last).total_seconds())
    if now - last > stale_after:
        return Freshness("stale", last, age, origin, "The last successful synchronisation is old; data may be out of date.")
    return Freshness("fresh", last, age, origin, "Recently synchronised.")


def sync_health(
    db: Session, scope: StateScope, connector: IntegrationConnector, *, now: datetime | None = None,
    stale_after: timedelta = DEFAULT_STALE_AFTER, window: int = 20,
) -> dict[str, Any]:
    scope.require(connector.state_code)
    runs = list(db.scalars(
        sa.select(ConnectorSyncRun).where(ConnectorSyncRun.connector_id == connector.id)
        .order_by(ConnectorSyncRun.started_at.desc(), ConnectorSyncRun.id).limit(window)
    ))
    ok = [r for r in runs if r.status in (IntegrationStatus.SUCCESS.value, IntegrationStatus.PARTIAL.value)]
    consecutive = 0
    for run in runs:
        if run.status != IntegrationStatus.FAILED.value:
            break
        consecutive += 1
    fresh = freshness(db, scope, connector, now=now, stale_after=stale_after)
    last_failed = next((r for r in runs if r.status == IntegrationStatus.FAILED.value), None)
    open_dead = db.scalar(sa.select(sa.func.count()).select_from(DeadLetterItem).where(
        DeadLetterItem.connector_id == connector.id, DeadLetterItem.status == DeadLetterStatus.OPEN.value)) or 0
    queued = db.scalar(sa.select(sa.func.count()).select_from(SyncJob).where(
        SyncJob.connector_id == connector.id,
        SyncJob.status.in_([SyncJobStatus.QUEUED.value, SyncJobStatus.FAILED.value, SyncJobStatus.RUNNING.value]))) or 0
    return {
        "connector": connector.connector_code, "mode": connector.mode, "status": connector.status,
        "may_contact_external": may_contact_external(connector.status),
        "runs_considered": len(runs),
        "success_rate": round(len(ok) / len(runs), 3) if runs else None,
        "consecutive_failures": consecutive,
        "last_success_at": fresh.last_success_at.isoformat() if fresh.last_success_at else None,
        "last_error_code": last_failed.error_code if last_failed else None,
        "next_retry_at": runs[0].next_retry_at.isoformat() if runs and runs[0].next_retry_at else None,
        "records_received_last_run": runs[0].records_received if runs else 0,
        "pending_jobs": queued, "open_dead_letters": open_dead,
        "freshness": {"state": fresh.state, "age_seconds": fresh.age_seconds, "data_origin": fresh.data_origin,
                      "note": fresh.note},
    }
