"""Cursors: where the next synchronisation of a stream resumes.

A cursor moves only after the records before it were stored (the sync engine advances it in
the same transaction as the events), so a crash re-reads at most one batch, and the ledger's
idempotency makes the re-read harmless."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.models import ConnectorSyncCursor, IntegrationConnector
from ..access import StateScope


class CursorManager:
    def __init__(self, db: Session, scope: StateScope):
        self.db, self.scope = db, scope

    def _row(self, connector: IntegrationConnector, stream: str) -> ConnectorSyncCursor | None:
        self.scope.require(connector.state_code)
        return self.db.scalar(
            sa.select(ConnectorSyncCursor).where(
                ConnectorSyncCursor.connector_id == connector.id, ConnectorSyncCursor.stream == stream
            )
        )

    def get(self, connector: IntegrationConnector, stream: str) -> str | None:
        row = self._row(connector, stream)
        return row.cursor_value if row else None

    def advance(
        self, connector: IntegrationConnector, stream: str, value: str | None, watermark: datetime | None = None
    ) -> None:
        row = self._row(connector, stream)
        if row is None:
            row = ConnectorSyncCursor(state_code=connector.state_code, connector_id=connector.id, stream=stream)
            self.db.add(row)
        row.cursor_value = value
        if watermark is not None and (row.watermark_at is None or watermark > row.watermark_at):
            row.watermark_at = watermark
        self.db.flush()

    def reset(self, connector: IntegrationConnector, stream: str) -> None:
        """Forget the cursor so the next run re-reads from the start (events stay idempotent)."""
        row = self._row(connector, stream)
        if row is not None:
            row.cursor_value, row.watermark_at = None, None
            self.db.flush()
