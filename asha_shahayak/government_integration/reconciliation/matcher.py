"""Find which claim a payment response belongs to, and how sure we are."""

import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.models import (
    Claim, PaymentBatch, PaymentEventDetail, PaymentEventLedger, PaymentTransaction, Worker,
)
from .rules import MatchRules


@dataclass
class Candidate:
    claim_id: uuid.UUID
    claim_number: str
    score: int = 0
    matched: list[str] = field(default_factory=list)
    mismatched: list[str] = field(default_factory=list)
    expected_amount_paise: int | None = None

    identity_score: int = 0  # the score without the amount: which claim, not how much

    @property
    def strong(self) -> bool:
        return "claim" in self.matched or "transaction" in self.matched

    def as_dict(self) -> dict:
        return {"claim_id": str(self.claim_id), "claim_number": self.claim_number, "score": self.score, "identity_score": self.identity_score,
                "matched": self.matched, "mismatched": self.mismatched,
                "expected_amount_paise": self.expected_amount_paise}


def expected_amount(claim: Claim) -> int | None:
    """What the claim should have been paid: the approved amount, else the next best recorded
    figure. Only the approved figure is a payable amount; the others are used for comparison only
    when nothing was approved, and the candidate says so by carrying the number."""
    for value in (claim.approved_amount_paise, claim.verified_amount_paise, claim.eligible_amount_paise,
                  claim.submitted_amount_paise, claim.calculated_amount_paise):
        if value is not None:
            return value
    return None


def find_candidates(db: Session, event: PaymentEventLedger, detail: PaymentEventDetail | None, rules: MatchRules) -> list[Candidate]:
    state = event.state_code
    ids: set[uuid.UUID] = set()
    if event.claim_id:
        ids.add(event.claim_id)
    if detail and detail.external_claim_ref:
        ids.update(db.scalars(sa.select(Claim.id).where(
            Claim.claim_number == detail.external_claim_ref, Claim.state_code == state)))
    worker_id = event.worker_id
    if worker_id is None and detail and detail.asha_id:
        worker_id = db.scalar(sa.select(Worker.id).where(Worker.asha_id == detail.asha_id, Worker.state_code == state))
    txn_ref = detail.external_transaction_id if detail else None
    if txn_ref:
        ids.update(db.scalars(sa.select(PaymentTransaction.claim_id).where(
            PaymentTransaction.transaction_reference == txn_ref)))
        ids.update(i for i in db.scalars(sa.select(PaymentEventLedger.claim_id).where(
            PaymentEventLedger.state_code == state, PaymentEventLedger.external_reference == txn_ref,
            PaymentEventLedger.claim_id.is_not(None), PaymentEventLedger.id != event.id)) if i)
    batch = None
    if detail and detail.batch_reference:
        batch = db.scalar(sa.select(PaymentBatch).where(
            PaymentBatch.batch_number == detail.batch_reference, PaymentBatch.state_code == state))
    if worker_id and detail and detail.period_year and detail.period_month:
        ids.update(db.scalars(sa.select(Claim.id).where(
            Claim.worker_id == worker_id, Claim.state_code == state,
            Claim.period_year == detail.period_year, Claim.period_month == detail.period_month)))
    candidates = []
    for claim in db.scalars(sa.select(Claim).where(Claim.id.in_(ids), Claim.state_code == state)):
        candidates.append(_score(db, claim, event, detail, rules, worker_id, txn_ref, batch))
    candidates.sort(key=lambda c: (-c.identity_score, -c.score, c.claim_number))
    return candidates


def _score(db, claim: Claim, event, detail, rules: MatchRules, worker_id, txn_ref, batch) -> Candidate:
    cand = Candidate(claim.id, claim.claim_number, expected_amount_paise=expected_amount(claim))
    w = rules.weights

    def hit(name: str, ok: bool | None) -> None:
        if ok is None:
            return
        if ok:
            cand.score += w[name]
            cand.matched.append(name)
        else:
            cand.mismatched.append(name)

    hit("claim", (event.claim_id == claim.id or bool(detail and detail.external_claim_ref == claim.claim_number))
        if (event.claim_id or (detail and detail.external_claim_ref)) else None)
    transactions = list(db.scalars(sa.select(PaymentTransaction).where(PaymentTransaction.claim_id == claim.id)))
    if txn_ref:
        known = {t.transaction_reference for t in transactions if t.transaction_reference}
        known.update(db.scalars(sa.select(PaymentEventLedger.external_reference).where(
            PaymentEventLedger.claim_id == claim.id, PaymentEventLedger.id != event.id,
            PaymentEventLedger.external_reference.is_not(None))))
        hit("transaction", txn_ref in known if known else None)
    if batch is not None:
        hit("batch", any(t.batch_id == batch.id for t in transactions))
    if detail and detail.pfms_reference:
        refs = {t.pfms_reference for t in transactions if t.pfms_reference}
        for t in transactions:
            if t.batch_id:
                b = db.get(PaymentBatch, t.batch_id)
                if b and b.pfms_reference:
                    refs.add(b.pfms_reference)
        hit("pfms_reference", detail.pfms_reference in refs if refs else None)
    if worker_id:
        hit("worker", claim.worker_id == worker_id)
    if detail and detail.amount_paise is not None and cand.expected_amount_paise is not None:
        hit("amount", abs(detail.amount_paise - cand.expected_amount_paise) <= rules.amount_tolerance_paise)
    if detail and detail.period_year and detail.period_month:
        hit("period", (detail.period_year, detail.period_month) == (claim.period_year, claim.period_month))
    if detail and detail.transaction_date and claim.status_changed_at:
        gap = abs(detail.transaction_date - claim.status_changed_at.date())
        hit("date", gap <= timedelta(days=rules.date_window_days))
    cand.identity_score = cand.score - (w["amount"] if "amount" in cand.matched else 0)
    return cand
