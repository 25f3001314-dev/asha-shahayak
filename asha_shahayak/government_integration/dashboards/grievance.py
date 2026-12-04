"""An ASHA raises a grievance about one of her own claims or payment events.

The grievance only records her complaint and where it points. It changes no claim, no ledger
event and no payment; a person on the assigned side decides the outcome."""

import uuid
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...audit import record_audit
from ...auth.principal import Principal
from ...db.base import utcnow
from ...db.enums import GrievanceCategory, GrievanceChannel, GrievanceEventType, GrievanceStatus
from ...db.models import Grievance, GrievanceEvent, Worker
from .worker_view import own_claim, own_event

MIN_TEXT, MAX_TEXT = 5, 2000


class GrievanceError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code, self.message = status_code, message


@dataclass(frozen=True)
class RaisedGrievance:
    grievance: Grievance
    created: bool


def raise_grievance(
    db: Session, principal: Principal, worker: Worker, *, category: str, description: str,
    claim_id: uuid.UUID | None = None, ledger_event_id: uuid.UUID | None = None,
    channel: GrievanceChannel = GrievanceChannel.WEB, idempotency_key: str | None = None,
) -> RaisedGrievance:
    if claim_id is None and ledger_event_id is None:
        raise GrievanceError(422, "name the claim or the payment event the grievance is about")
    try:
        category = GrievanceCategory(category).value
    except ValueError:
        raise GrievanceError(422, "unknown category") from None
    description = (description or "").strip()
    if not MIN_TEXT <= len(description) <= MAX_TEXT:
        raise GrievanceError(422, f"describe the problem in {MIN_TEXT} to {MAX_TEXT} characters")
    key = f"{worker.id}:{idempotency_key.strip()[:80]}" if idempotency_key and idempotency_key.strip() else None
    if key:
        existing = db.scalar(sa.select(Grievance).where(Grievance.idempotency_key == key))
        if existing is not None:
            return RaisedGrievance(existing, False)
    claim = event = None
    # A claim or event that is not hers is reported exactly like one that does not exist.
    if claim_id is not None:
        claim = own_claim(db, worker, claim_id)
        if claim is None:
            raise GrievanceError(404, "claim not found")
    if ledger_event_id is not None:
        event = own_event(db, worker, ledger_event_id)
        if event is None:
            raise GrievanceError(404, "payment event not found")
        if claim is None and event.claim_id is not None:
            claim = own_claim(db, worker, event.claim_id)
        if claim is not None and event.claim_id is not None and event.claim_id != claim.id:
            raise GrievanceError(422, "that payment event belongs to a different claim")
    audit = record_audit(db, action="grievance.raise", principal=principal, resource_type="grievance",
                         detail={"claim_id": str(claim.id) if claim else None,
                                 "ledger_event_id": str(event.id) if event else None, "category": category})
    grievance = Grievance(
        grievance_number=f"GRV-{utcnow():%Y%m%d}-{uuid.uuid4().hex[:8].upper()}",
        worker_id=worker.id, claim_id=claim.id if claim else None,
        ledger_event_id=event.id if event else None, category=category,
        status=GrievanceStatus.OPEN.value, channel=channel.value, language="hi" if channel in (
            GrievanceChannel.WHATSAPP_VOICE, GrievanceChannel.WHATSAPP_TEXT) else None,
        description=description, idempotency_key=key)
    db.add(grievance)
    db.flush()
    db.add(GrievanceEvent(
        grievance_id=grievance.id, event_type=GrievanceEventType.CREATED.value,
        actor_user_id=principal.user_id, actor_role=principal.role.value,
        to_status=GrievanceStatus.OPEN.value, audit_event_id=audit.id))
    db.flush()
    return RaisedGrievance(grievance, True)
