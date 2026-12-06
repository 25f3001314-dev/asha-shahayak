"""What the MOIC sees when reviewing a photo claim: the list waiting for her, and one claim with
the read data and warning marks.

Read-only helpers. Decisions go through `claims_service.transition`, never through this module.
The review shows units and the demo-rate note; there is no field to change an amount, and the
text never talks about payment (an approval inside the platform is not one).
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..auth.principal import Principal
from ..claims_service.service import _reaches_worker, claim_view
from ..government_integration.access import StateScope
from ..government_integration.dashboards.common import ScopeError, worker_filters
from ..config import Settings
from ..db.enums import ClaimStatus, Role
from ..db.models import Claim, ClaimItem, PhotoClaimSubmission, Worker
from .store import load_result
from .validation import make_issue

MAX_LIST = 200


def claim_for(db: Session, principal: Principal, claim_id) -> Claim | None:
    """The claim if it exists and this officer reaches its worker; otherwise None (one answer for both)."""
    try:
        claim = db.get(Claim, uuid.UUID(str(claim_id)))
    except ValueError:
        return None
    worker = db.get(Worker, claim.worker_id) if claim else None
    if claim is None or worker is None or not _reaches_worker(db, principal, worker):
        return None
    return claim


def submission_for(db: Session, claim: Claim) -> PhotoClaimSubmission | None:
    return db.scalar(sa.select(PhotoClaimSubmission).where(PhotoClaimSubmission.claim_id == claim.id)
                     .order_by(PhotoClaimSubmission.created_at.desc()).limit(1))


def pending_for_moic(db: Session, principal: Principal) -> list[dict]:
    """Claims waiting for the MOIC that this officer reaches, oldest first.

    Scope is part of the query (the same conditions `_reaches_worker` applies to an officer) and
    the cap is a SQL limit, so a page load reads at most MAX_LIST rows and one submission query."""
    if principal.role is Role.ASHA:
        return []
    scope = StateScope.for_principal(principal)
    if not scope.all_states and not scope.state_code:
        return []
    try:
        conditions = worker_filters(principal, scope)
    except ScopeError:
        return []
    rows = db.execute(sa.select(Claim, Worker).join(Worker, Worker.id == Claim.worker_id).where(
        Claim.status == ClaimStatus.BCPM_VERIFIED.value, *conditions
    ).order_by(Claim.status_changed_at, Claim.claim_number).limit(MAX_LIST)).all()
    latest: dict = {}
    if rows:
        for sub in db.scalars(sa.select(PhotoClaimSubmission).where(
                PhotoClaimSubmission.claim_id.in_([c.id for c, _ in rows])).order_by(PhotoClaimSubmission.created_at)):
            latest[sub.claim_id] = sub  # the newest wins
    result = []
    for claim, worker in rows:
        sub = latest.get(claim.id)
        result.append({"claim_id": str(claim.id), "claim_number": claim.claim_number, "asha_id": worker.asha_id,
                       "period": f"{claim.period_year}-{claim.period_month:02d}", "has_photo": sub is not None,
                       "demo": sub is not None and sub.rate_basis == "demo"})
    return result


def review_data(settings: Settings, db: Session, claim: Claim) -> dict:
    """Everything the review page shows for one claim."""
    worker = db.get(Worker, claim.worker_id)
    view = claim_view(db, claim)
    sub = submission_for(db, claim)
    lines = []
    for item in db.scalars(sa.select(ClaimItem).where(ClaimItem.claim_id == claim.id, ClaimItem.status == "active")
                           .order_by(ClaimItem.created_at, ClaimItem.id)):
        evidence = item.calculation_evidence or {}
        row, serial = evidence.get("form_line"), evidence.get("form_serial")
        warnings = [make_issue(code, row=row, serial=serial, confidence=evidence.get("confidence")).reason_hi
                    for code in evidence.get("flags", []) if code in _KNOWN]
        read = evidence.get("read_amount_paise")
        lines.append({
            "row": row, "serial": serial, "units": item.quantity, "confidence": evidence.get("confidence"),
            "rate_note": "डेमो दर" if evidence.get("rate_basis") == "demo" else "",
            "rate_rupees": f"{item.unit_rate_paise / 100:g}", "computed_rupees": f"{item.calculated_amount_paise / 100:g}",
            "read_rupees": None if read is None else f"{read / 100:g}", "warnings": warnings,
        })
    form_warnings = []
    stored = load_result(settings, sub) if sub is not None else None
    if stored and stored.validation:
        form_warnings = [i.reason_hi for i in stored.validation.issues
                         if i.row is None and i.severity == "review"]
    status = claim.status
    return {
        "claim_id": str(claim.id), "claim_number": claim.claim_number, "asha_id": worker.asha_id,
        "period": view["period"], "status": status, "version": claim.version,
        "can_decide": status == ClaimStatus.BCPM_VERIFIED.value,
        "lines": lines, "form_warnings": form_warnings, "has_photo": sub is not None,
        "photo_removed": sub is not None and sub.encrypted_photo is None,
        "photo_is_image": sub is not None and sub.media_type.startswith("image/"),
        "demo_rates": sub is not None and sub.rate_basis == "demo",
        "synthetic": sub is not None and sub.channel == "demo-bot",
        "history": view["history"],
    }


_KNOWN = {"low_confidence", "confidence_unknown", "amount_mismatch"}
