"""The dead-letter queue: nothing that fails is dropped.

A record that could not be stored (a poison record), or a job that ran out of retries, is kept
here with a reason. The record body is stored encrypted. A person replays or discards an item
and must give a reason; both are audited by the caller."""

import json
import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.base import utcnow
from ...db.enums import DeadLetterStatus
from ...db.models import DeadLetterItem, IntegrationConnector
from ..access import StateScope
from ..core.crypto import SecretBox
from ..core.idempotency import canonical_json, payload_hash
from ..sanitize import strip_personal_fields
from ..tracking.event_store import ObservedEvent


class DeadLetterError(Exception):
    pass


class DeadLetterQueue:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox):
        self.db, self.scope, self.box = db, scope, box

    def add_record(
        self, connector: IntegrationConnector, observed: ObservedEvent, *, reason_code: str, reason: str,
        sync_run_id: uuid.UUID | None = None, sync_job_id: uuid.UUID | None = None,
        verification: str | None = None,
    ) -> DeadLetterItem:
        self.scope.require(connector.state_code)
        body, _removed = strip_personal_fields(observed.to_dict())
        if verification:
            body["_verification"] = verification  # how the original import vouched for it; replay reuses it
        item = DeadLetterItem(
            state_code=connector.state_code, connector_id=connector.id, sync_job_id=sync_job_id,
            sync_run_id=sync_run_id, item_key=observed.external_event_id[:160],
            reason_code=reason_code[:60], reason=reason[:240],
            encrypted_payload=self.box.encrypt(canonical_json(body).encode("utf-8")),
            payload_hash=payload_hash(observed.to_dict()),
        )
        self.db.add(item)
        self.db.flush()
        return item

    def add_job(
        self, connector: IntegrationConnector, job_id: uuid.UUID, *, reason_code: str, reason: str
    ) -> DeadLetterItem:
        self.scope.require(connector.state_code)
        item = DeadLetterItem(
            state_code=connector.state_code, connector_id=connector.id, sync_job_id=job_id,
            item_key=f"job:{job_id}", reason_code=reason_code[:60], reason=reason[:240],
        )
        self.db.add(item)
        self.db.flush()
        return item

    def list_open(self) -> list[DeadLetterItem]:
        return list(self.db.scalars(
            self.scope.apply(
                sa.select(DeadLetterItem).where(DeadLetterItem.status == DeadLetterStatus.OPEN.value),
                DeadLetterItem,
            ).order_by(DeadLetterItem.created_at, DeadLetterItem.id)
        ))

    def get(self, item_id: uuid.UUID) -> DeadLetterItem | None:
        return self.db.scalar(
            self.scope.apply(sa.select(DeadLetterItem).where(DeadLetterItem.id == item_id), DeadLetterItem)
        )

    def payload(self, item: DeadLetterItem) -> ObservedEvent | None:
        self.scope.require(item.state_code)
        if item.encrypted_payload is None:
            return None
        data = json.loads(self.box.decrypt(item.encrypted_payload))
        data.pop("_verification", None)
        return ObservedEvent.from_dict(data)

    def stored_verification(self, item: DeadLetterItem) -> str | None:
        self.scope.require(item.state_code)
        if item.encrypted_payload is None:
            return None
        return json.loads(self.box.decrypt(item.encrypted_payload)).get("_verification")

    def _close(self, item: DeadLetterItem, status: DeadLetterStatus, user_id: uuid.UUID, reason: str,
               now: datetime | None) -> None:
        self.scope.require(item.state_code)
        if item.status != DeadLetterStatus.OPEN.value:
            raise DeadLetterError("that item is already closed")
        if not reason.strip():
            raise DeadLetterError("a reason is required")
        item.status, item.resolved_by_user_id = status.value, user_id
        item.resolution_reason, item.resolved_at = reason.strip()[:240], now or utcnow()
        self.db.flush()

    def mark_replayed(self, item: DeadLetterItem, user_id: uuid.UUID, reason: str, now: datetime | None = None):
        self._close(item, DeadLetterStatus.REPLAYED, user_id, reason, now)

    def discard(self, item: DeadLetterItem, user_id: uuid.UUID, reason: str, now: datetime | None = None):
        self._close(item, DeadLetterStatus.DISCARDED, user_id, reason, now)
