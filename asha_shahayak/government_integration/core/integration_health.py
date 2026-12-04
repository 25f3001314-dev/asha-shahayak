"""Health of a connector: what was last seen, and whether the data may be out of date.

This module only evaluates. It recommends a status; ConnectorService applies it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...connectors.base import HealthReport
from ...db.base import utcnow
from ...db.enums import ConnectorStatus, IntegrationStatus
from ...db.models import ConnectorSyncRun, IntegrationConnector
from ..access import StateScope
from ..status import may_contact_external


@dataclass(frozen=True)
class HealthEvaluation:
    status: ConnectorStatus
    recommended_status: ConnectorStatus | None
    data_may_be_stale: bool
    reason: str


def evaluate_health(
    db: Session,
    scope: StateScope,
    connector: IntegrationConnector,
    *,
    now: datetime | None = None,
    stale_after: timedelta = timedelta(hours=48),
    failure_threshold: int = 3,
) -> HealthEvaluation:
    scope.require(connector.state_code)
    now = now or utcnow()
    status = ConnectorStatus(connector.status)
    if not may_contact_external(status):
        return HealthEvaluation(status, None, True, f"not connected ({status.value})")
    runs = list(
        db.scalars(
            sa.select(ConnectorSyncRun)
            .where(ConnectorSyncRun.connector_id == connector.id)
            .order_by(ConnectorSyncRun.started_at.desc())
            .limit(max(failure_threshold, 1))
        )
    )
    if not runs:
        return HealthEvaluation(status, None, True, "no sync has run yet")
    failures = [r for r in runs if r.status == IntegrationStatus.FAILED.value]
    if len(failures) >= failure_threshold and len(failures) == len(runs):
        return HealthEvaluation(status, ConnectorStatus.SYNC_FAILED, True, "repeated sync failures")
    last_ok = db.scalar(
        sa.select(sa.func.max(ConnectorSyncRun.finished_at)).where(
            ConnectorSyncRun.connector_id == connector.id,
            ConnectorSyncRun.status.in_([IntegrationStatus.SUCCESS.value, IntegrationStatus.PARTIAL.value]),
        )
    )
    if last_ok is None or now - last_ok > stale_after:
        return HealthEvaluation(status, ConnectorStatus.DEGRADED, True, "no recent successful sync")
    if runs[0].status == IntegrationStatus.PARTIAL.value:
        return HealthEvaluation(status, ConnectorStatus.DEGRADED, False, "last sync was partial")
    return HealthEvaluation(status, None, False, "ok")


def record_health_report(
    db: Session, scope: StateScope, connector: IntegrationConnector, report: HealthReport
) -> None:
    scope.require(connector.state_code)
    connector.last_health_ok = report.ok
    connector.last_health_at = utcnow()
    connector.last_health_detail = report.detail[:240]
    db.flush()
