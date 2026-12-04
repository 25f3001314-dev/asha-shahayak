"""Retention for raw integration payloads.

`integration_raw_payloads` rows hold the encrypted source payload with a `retain_until` date. When the
date passes the row is deleted. The ledger event keeps its payload hash, so the fact that a payload was
received, and what it hashed to, stays on record. The ledger itself is never touched: it is append-only.
"""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..db.models import IntegrationRawPayload


def purge_expired_raw_payloads(db: Session, now: datetime, *, dry_run: bool = False) -> int:
    expired = IntegrationRawPayload.retain_until < now
    if dry_run:
        return db.scalar(sa.select(sa.func.count()).select_from(IntegrationRawPayload).where(expired)) or 0
    return db.execute(sa.delete(IntegrationRawPayload).where(expired)).rowcount or 0
