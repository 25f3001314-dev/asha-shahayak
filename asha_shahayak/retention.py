"""Retention policy: what is kept, for how long, and the job that enforces it.

Kept for as long as the programme needs them: receipts, ledger entries, filed and
rejected complaints, the audit trail. Removed on a schedule: message content, unconfirmed
complaint drafts, expired conversation memory, and finished login sessions.
"""

import asyncio
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from starlette.concurrency import run_in_threadpool

from .audit import record_audit
from .auth.service import AuthService
from .auth.tokens import auth_is_configured
from .complaints import ComplaintStore
from .config import Settings
from .db.engine import session_scope
from .government_integration.retention import purge_expired_raw_payloads
from .claims_intake.store import PhotoIntakeStore
from .session import QueryMemory
from .storage import IntakeStore

logger = logging.getLogger(__name__)


@dataclass
class RetentionReport:
    intake_payloads_redacted: int = 0
    complaint_drafts_deleted: int = 0
    query_memory_deleted: int = 0
    auth_sessions_deleted: int = 0
    integration_raw_payloads_deleted: int = 0
    photo_intake_payloads_purged: int = 0
    dry_run: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def run_retention(
    settings: Settings, *, now: datetime | None = None, dry_run: bool = False
) -> RetentionReport:
    now = now or datetime.now(timezone.utc)
    report = RetentionReport(dry_run=dry_run)
    report.intake_payloads_redacted = IntakeStore(
        settings.database_path, settings.receipt_prefix
    ).redact_payloads_before(
        now - timedelta(days=settings.intake_payload_retention_days), dry_run=dry_run
    )
    report.complaint_drafts_deleted = ComplaintStore(settings.database_path).delete_stale_drafts(
        now - timedelta(days=settings.complaint_draft_retention_days), dry_run=dry_run
    )
    report.query_memory_deleted = QueryMemory(
        settings.database_path, settings.session_salt, clock=lambda: now
    ).purge_expired(dry_run=dry_run)
    # The platform database may contain encrypted photo intakes even when sign-in is off.
    with session_scope(settings) as db:
        report.photo_intake_payloads_purged = PhotoIntakeStore(settings).purge_expired(
            db, now=now, dry_run=dry_run
        )
    # The remaining platform retention records require configured authentication.
    if auth_is_configured(settings) and not dry_run:
        with session_scope(settings) as db:
            report.auth_sessions_deleted = AuthService(db, settings, clock=lambda: now).purge_old_sessions(
                older_than=now - timedelta(days=settings.auth_session_retention_days)
            )
            report.integration_raw_payloads_deleted = purge_expired_raw_payloads(db, now)
            record_audit(
                db,
                action="retention.run",
                actor_label="system",
                detail=report.as_dict(),
            )
    elif auth_is_configured(settings):
        with session_scope(settings) as db:
            report.integration_raw_payloads_deleted = purge_expired_raw_payloads(db, now, dry_run=True)
    logger.info("retention %s: %s", "dry-run" if dry_run else "run", report.as_dict())
    return report


async def retention_loop(settings: Settings) -> None:
    """Run retention once at start-up and then every ASHA_RETENTION_INTERVAL_HOURS."""
    interval = settings.retention_interval_hours * 3600
    while True:
        try:
            await run_in_threadpool(run_retention, settings)
        except Exception:
            logger.exception("retention run failed")
        await asyncio.sleep(interval)
