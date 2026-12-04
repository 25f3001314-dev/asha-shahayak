"""The reconciliation engine.

It compares what sources reported (ledger events) with what we expected (our claims) and records
the result in `payment_reconciliation_records`. It never changes a claim, a payment transaction or
a ledger event, and never marks anything paid. The only thing it writes to the ledger is a
`reconciled` event, and only for a match that is certain.

A match is automatic only when ALL of these hold: a strong identifier matched (claim or
transaction ID), the best candidate's identity score (the score without the amount) reaches the
threshold and leads the next by the minimum gap, the amount equals the expected amount, there is one payment for the claim, the
sources do not disagree, and the source is verified or attested. Anything else goes to the manual
review queue with the reason and the candidates. Synthetic events are skipped entirely."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...config import Settings
from ...db.base import utcnow
from ...db.enums import LedgerEventType, PaymentReconciliationStatus as RS, VerificationResult
from ...db.models import (
    Claim, PaymentEventDetail, PaymentEventLedger, PaymentReconciliationRecord, ReconciliationReviewItem,
)
from ..access import StateScope
from ..core.crypto import SecretBox
from ..ledger import LedgerService
from .matcher import Candidate, find_candidates
from .rules import MatchRules, load_rules

RESPONSE_TYPES = (
    LedgerEventType.PAYMENT_SUCCESS.value, LedgerEventType.PAYMENT_FAILED.value,
    LedgerEventType.PAYMENT_RETURNED.value, LedgerEventType.PAYMENT_REVERSED.value,
)
AUTHORITATIVE = (VerificationResult.ATTESTED.value, VerificationResult.SIGNATURE_VALID.value)
ENGINE_ACTOR = "reconciliation-engine"


@dataclass
class RunSummary:
    examined: int = 0
    matched: int = 0
    queued_for_review: int = 0
    duplicates: int = 0
    delayed: int = 0
    skipped_synthetic: int = 0
    reasons: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Outcome:
    record: PaymentReconciliationRecord
    review: ReconciliationReviewItem | None
    auto_matched: bool


class ReconciliationEngine:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox, settings: Settings, rules: MatchRules | None = None):
        self.db, self.scope = db, scope
        self.ledger = LedgerService(db, scope, box, settings)
        self.rules = rules or load_rules(db, scope)

    # --- run -------------------------------------------------------------------------
    def run(self, *, now: datetime | None = None) -> RunSummary:
        now = now or utcnow()
        summary = RunSummary()
        done = sa.select(PaymentReconciliationRecord.ledger_event_id).where(
            PaymentReconciliationRecord.ledger_event_id.is_not(None))
        events = self.db.scalars(self.scope.apply(
            sa.select(PaymentEventLedger).where(
                PaymentEventLedger.event_type.in_(RESPONSE_TYPES), PaymentEventLedger.id.not_in(done)),
            PaymentEventLedger).order_by(PaymentEventLedger.received_at, PaymentEventLedger.id)).all()
        for event in events:
            if event.is_synthetic:
                summary.skipped_synthetic += 1
                continue
            outcome = self.reconcile_event(event, now=now)
            summary.examined += 1
            if outcome.auto_matched:
                summary.matched += 1
            elif outcome.record.status == RS.DUPLICATE.value:
                summary.duplicates += 1
            elif outcome.review is not None:
                summary.queued_for_review += 1
                summary.reasons[outcome.review.reason_code] = summary.reasons.get(outcome.review.reason_code, 0) + 1
        summary.delayed = len(self.find_delayed(now=now))
        return summary

    # --- one event -------------------------------------------------------------------
    def reconcile_event(self, event: PaymentEventLedger, *, now: datetime | None = None) -> Outcome:
        self.scope.require(event.state_code)
        if event.is_synthetic:
            raise ValueError("synthetic events are never reconciled")
        detail = self.db.scalar(sa.select(PaymentEventDetail).where(PaymentEventDetail.ledger_event_id == event.id))
        amount = detail.amount_paise if detail else None
        duplicate_of = self._duplicate_of(event, detail)
        if duplicate_of is not None:
            return Outcome(self._record(event, None, RS.DUPLICATE, None, amount,
                                        f"duplicate response of event {duplicate_of.id}"), None, False)
        candidates = find_candidates(self.db, event, detail, self.rules)
        if not candidates:
            return self._queue(event, None, RS.MISSING_INTERNAL, "unmatched_response", [], None, amount,
                               "no claim matches this response")
        best = candidates[0]
        runner_up = candidates[1].identity_score if len(candidates) > 1 else None
        decisive = (
            best.strong and best.identity_score >= self.rules.auto_threshold
            and (runner_up is None or best.identity_score - runner_up >= self.rules.min_gap)
        )
        if not decisive:
            return self._queue(event, None, RS.UNRESOLVED, "uncertain_match", candidates, None, amount,
                               "the match is not certain enough to decide automatically")
        claim = self.db.get(Claim, best.claim_id)
        expected = best.expected_amount_paise
        etype = event.event_type
        if etype != LedgerEventType.PAYMENT_SUCCESS.value:
            reason = {"payment_failed": "payment_failed", "payment_returned": "payment_returned",
                      "payment_reversed": "payment_reversed"}[etype]
            return self._queue(event, claim, RS.UNRESOLVED, reason, candidates, expected, amount,
                               f"the source reported {etype.replace('_', ' ')}")
        conflict = self._source_conflict(event, claim, amount)
        if conflict:
            return self._queue(event, claim, RS.UNRESOLVED, "source_conflict", candidates, expected, amount, conflict)
        others = self._other_successes(event, claim)
        if others:
            return self._queue(event, claim, RS.UNRESOLVED, "multiple_payments", candidates, expected, amount,
                               f"{len(others) + 1} payments are reported for this claim")
        if expected is None or amount is None:
            return self._queue(event, claim, RS.UNRESOLVED, "amount_missing", candidates, expected, amount,
                               "the expected or the reported amount is missing")
        if amount < expected:
            return self._queue(event, claim, RS.AMOUNT_MISMATCH, "partial_payment", candidates, expected, amount,
                               f"partial payment: {amount} of {expected} paise")
        if amount > expected:
            return self._queue(event, claim, RS.AMOUNT_MISMATCH, "amount_mismatch", candidates, expected, amount,
                               f"reported {amount} paise, expected {expected}")
        if self.rules.require_verified_source and event.verification_result not in AUTHORITATIVE:
            return self._queue(event, claim, RS.UNRESOLVED, "unverified_source", candidates, expected, amount,
                               "the source is neither attested nor signature verified")
        record = self._record(event, claim, RS.MATCHED, expected, amount, "automatic match on strong identifier and amount")
        self._reconciled_event(event, claim, actor=ENGINE_ACTOR, verification=VerificationResult(event.verification_result),
                               key=f"recon:{event.id}", note="automatic", now=now)
        return Outcome(record, None, True)

    # --- helpers ---------------------------------------------------------------------
    def _duplicate_of(self, event, detail) -> PaymentEventLedger | None:
        stmt = sa.select(PaymentEventLedger).join(
            PaymentEventDetail, PaymentEventDetail.ledger_event_id == PaymentEventLedger.id).where(
            PaymentEventLedger.state_code == event.state_code, PaymentEventLedger.id != event.id,
            PaymentEventLedger.event_type == event.event_type, PaymentEventLedger.is_synthetic.is_(False),
            PaymentEventLedger.external_system == event.external_system,
            (PaymentEventLedger.received_at < event.received_at)
            | ((PaymentEventLedger.received_at == event.received_at) & (PaymentEventLedger.id < event.id)))
        if detail is None:
            return None
        if detail.external_transaction_id:
            stmt = stmt.where(PaymentEventDetail.external_transaction_id == detail.external_transaction_id)
        elif detail.external_claim_ref and detail.amount_paise is not None and detail.transaction_date:
            stmt = stmt.where(PaymentEventDetail.external_claim_ref == detail.external_claim_ref,
                              PaymentEventDetail.amount_paise == detail.amount_paise,
                              PaymentEventDetail.transaction_date == detail.transaction_date)
        else:
            return None
        return self.db.scalars(stmt.order_by(PaymentEventLedger.received_at).limit(1)).first()

    def _claim_responses(self, event, claim) -> list[tuple[PaymentEventLedger, PaymentEventDetail | None]]:
        rows = self.db.execute(
            sa.select(PaymentEventLedger, PaymentEventDetail)
            .outerjoin(PaymentEventDetail, PaymentEventDetail.ledger_event_id == PaymentEventLedger.id)
            .where(PaymentEventLedger.state_code == event.state_code, PaymentEventLedger.claim_id == claim.id,
                   PaymentEventLedger.id != event.id, PaymentEventLedger.is_synthetic.is_(False),
                   PaymentEventLedger.event_type.in_(RESPONSE_TYPES))).all()
        return [(e, d) for e, d in rows]

    def _other_successes(self, event, claim) -> list[PaymentEventLedger]:
        """Distinct earlier or later successful payments for the claim (a repeated delivery of the
        same transaction is a duplicate, not another payment)."""
        mine = self.db.scalar(sa.select(PaymentEventDetail.external_transaction_id).where(
            PaymentEventDetail.ledger_event_id == event.id))
        seen = {mine} if mine else set()
        others = []
        for other, other_detail in self._claim_responses(event, claim):
            if other.event_type != LedgerEventType.PAYMENT_SUCCESS.value:
                continue
            txn = other_detail.external_transaction_id if other_detail else None
            if txn and txn in seen:
                continue
            if txn:
                seen.add(txn)
            others.append(other)
        return others

    def _source_conflict(self, event, claim, amount) -> str | None:
        for other, other_detail in self._claim_responses(event, claim):
            if other.external_system == event.external_system:
                continue
            if other.event_type in (LedgerEventType.PAYMENT_FAILED.value, LedgerEventType.PAYMENT_RETURNED.value):
                return f"{other.external_system} reports {other.event_type}, {event.external_system} reports success"
            if (other.event_type == LedgerEventType.PAYMENT_SUCCESS.value and other_detail
                    and other_detail.amount_paise is not None and amount is not None
                    and other_detail.amount_paise != amount):
                return f"{other.external_system} and {event.external_system} report different amounts"
        return None

    def _record(self, event, claim, status: RS, expected, observed, note) -> PaymentReconciliationRecord:
        record = PaymentReconciliationRecord(
            state_code=event.state_code, claim_id=claim.id if claim else None,
            worker_id=(claim.worker_id if claim else event.worker_id), ledger_event_id=event.id,
            expected_amount_paise=expected, observed_amount_paise=observed, status=status.value,
            mismatch_note=(note or "")[:240] or None,
        )
        self.db.add(record)
        self.db.flush()
        return record

    def _queue(self, event, claim, status: RS, reason: str, candidates: list[Candidate], expected, observed, note) -> Outcome:
        record = self._record(event, claim, status, expected, observed, note)
        review = ReconciliationReviewItem(
            state_code=event.state_code, reconciliation_record_id=record.id, ledger_event_id=event.id,
            reason_code=reason, candidates=[c.as_dict() for c in candidates[: self.rules.candidate_limit]],
        )
        self.db.add(review)
        self.db.flush()
        return Outcome(record, review, False)

    def _reconciled_event(self, event, claim, *, actor, verification, key, note, now=None, carried=None):
        return self.ledger.append(
            event_type=LedgerEventType.RECONCILED, external_system=event.external_system,
            idempotency_key=key, actor_identity=actor, source_mode=event.source_mode,
            raw_payload={"reconciled_ledger_event": str(event.id), "how": note, **(carried or {})},
            worker_id=claim.worker_id, claim_id=claim.id, external_reference=event.external_reference,
            new_status="reconciled", verification_result=verification,
            correlation_id=event.correlation_id, state_code=event.state_code, now=now,
        )

    # --- delayed ---------------------------------------------------------------------
    def find_delayed(self, *, now: datetime | None = None) -> list[ReconciliationReviewItem]:
        """Claims whose payment instruction was processed at least `delay_days` ago with no response
        yet. Each is queued once. A delay is not a failure: the item says "no response yet"."""
        now = now or utcnow()
        cutoff = now - timedelta(days=self.rules.delay_days)
        have_record = sa.select(PaymentReconciliationRecord.ledger_event_id).where(
            PaymentReconciliationRecord.ledger_event_id.is_not(None))
        waiting = self.db.scalars(self.scope.apply(
            sa.select(PaymentEventLedger).where(
                PaymentEventLedger.event_type == LedgerEventType.PAYMENT_PROCESSING.value,
                PaymentEventLedger.is_synthetic.is_(False), PaymentEventLedger.claim_id.is_not(None),
                PaymentEventLedger.received_at <= cutoff, PaymentEventLedger.id.not_in(have_record)),
            PaymentEventLedger)).all()
        created = []
        for event in waiting:
            answered = self.db.scalar(sa.select(sa.func.count()).select_from(PaymentEventLedger).where(
                PaymentEventLedger.claim_id == event.claim_id, PaymentEventLedger.event_type.in_(RESPONSE_TYPES),
                PaymentEventLedger.is_synthetic.is_(False)))
            if answered:
                continue
            claim = self.db.get(Claim, event.claim_id)
            outcome = self._queue(event, claim, RS.MISSING_EXTERNAL, "delayed_response", [], None, None,
                                  "no bank or payment response yet")
            created.append(outcome.review)
        return created
