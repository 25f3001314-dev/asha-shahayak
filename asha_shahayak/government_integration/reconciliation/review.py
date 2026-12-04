"""The manual review queue. A person decides what the engine would not, and must say why.

Deciding never marks a payment as paid and never edits a ledger event. An accepted match links the
response to a claim through the reconciliation record and adds a `reconciled` ledger event naming
the officer; a rejection only closes the item. Both write an audit event with the reason."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...audit import record_audit
from ...auth.principal import Principal
from ...config import Settings
from ...db.base import utcnow
from ...db.enums import LedgerEventType, PaymentReconciliationStatus as RS, ReviewStatus, VerificationResult
from ...db.models import Claim, PaymentEventLedger, PaymentReconciliationRecord, ReconciliationReviewItem
from ..access import StateScope
from ..core.crypto import SecretBox
from .engine import ReconciliationEngine

MIN_REASON_CHARS = 10


class ReviewError(Exception):
    pass


class ReviewService:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox, settings: Settings):
        self.db, self.scope, self.box, self.settings = db, scope, box, settings

    def list(self, status: ReviewStatus = ReviewStatus.OPEN) -> list[ReconciliationReviewItem]:
        return list(self.db.scalars(self.scope.apply(
            sa.select(ReconciliationReviewItem).where(ReconciliationReviewItem.status == status.value),
            ReconciliationReviewItem).order_by(ReconciliationReviewItem.created_at, ReconciliationReviewItem.id)))

    def get(self, item_id: uuid.UUID) -> ReconciliationReviewItem | None:
        return self.db.scalar(self.scope.apply(
            sa.select(ReconciliationReviewItem).where(ReconciliationReviewItem.id == item_id),
            ReconciliationReviewItem))

    def decide(
        self, item: ReconciliationReviewItem, principal: Principal, *, decision: str, reason: str,
        claim_id: uuid.UUID | None = None, now: datetime | None = None,
    ) -> ReconciliationReviewItem:
        self.scope.require(item.state_code)
        if principal.user_id is None:
            raise ReviewError("a named, signed-in officer is required")
        if item.status != ReviewStatus.OPEN.value:
            raise ReviewError("this item has already been decided")
        reason = (reason or "").strip()
        if len(reason) < MIN_REASON_CHARS:
            raise ReviewError(f"a reason of at least {MIN_REASON_CHARS} characters is required")
        if decision not in ("accept", "reject"):
            raise ReviewError("decision must be accept or reject")
        now = now or utcnow()
        record = self.db.get(PaymentReconciliationRecord, item.reconciliation_record_id)
        event = self.db.get(PaymentEventLedger, item.ledger_event_id)
        if event.is_synthetic:
            raise ReviewError("synthetic data cannot be reconciled")
        previous_status = record.status
        if decision == "accept":
            if event.event_type != LedgerEventType.PAYMENT_SUCCESS.value:
                raise ReviewError(
                    "only a bank success response can be accepted as a match; reject this item instead")
            if item.reason_code == "delayed_response":
                raise ReviewError("a delayed response has no bank answer to accept; reject this item instead")
            if claim_id is None:
                raise ReviewError("accepting a match needs the claim it belongs to")
            claim = self.db.get(Claim, claim_id)
            if claim is None or claim.state_code != item.state_code:
                raise ReviewError("that claim is not in this state")
            carried = {"source_verification": event.verification_result, "review_reason_code": item.reason_code,
                       "prior_mismatch_note": record.mismatch_note}
            record.claim_id, record.worker_id, record.status = claim.id, claim.worker_id, RS.RESOLVED.value
            record.resolved_by_user_id, record.resolved_at = principal.user_id, now
            record.mismatch_note = f"manually resolved: {reason}"[:240]
            engine = ReconciliationEngine(self.db, self.scope, self.box, self.settings)
            engine._reconciled_event(
                event, claim, actor=principal.audit_label, verification=VerificationResult.ATTESTED,
                key=f"recon-manual:{item.id}", note=f"manual: {reason}"[:200], now=now, carried=carried)
            item.status = ReviewStatus.RESOLVED.value
        else:
            item.status = ReviewStatus.DISMISSED.value
            record.resolved_by_user_id, record.resolved_at = principal.user_id, now
        item.decision, item.decision_reason = decision, reason[:240]
        item.decided_by_user_id, item.decided_at = principal.user_id, now
        self.db.flush()
        record_audit(
            self.db, action="integration.reconciliation.manual", principal=principal,
            resource_type="reconciliation_review_item", resource_id=str(item.id),
            detail={"decision": decision, "reason": reason[:240], "claim_id": str(claim_id) if claim_id else None,
                    "ledger_event_id": str(item.ledger_event_id), "reason_code": item.reason_code,
                    "previous_status": previous_status, "state_code": item.state_code},
        )
        return item
