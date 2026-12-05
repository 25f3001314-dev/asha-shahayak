"""How demonstration data is recognised and labelled.

Demo claims carry no flag of their own (the claim service never writes one). They are known by
two facts the demo story always creates: the worker's ASHA ID starts with `DEMO-ASHA-`, and the
claim's events in the payment ledger are all synthetic (`source_mode = mock`, which the database
forces to be unverified and never confirmed). Screens show one small badge for them, with the
same soft wording everywhere.
"""

import uuid
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..db.models import PaymentEventLedger

#: The state used for demo data unless an operator names another one on purpose.
DEMO_STATE = "ZZ"
DEMO_ASHA_PREFIX = "DEMO-ASHA-"
BADGE_HI = "डेमो डेटा"
NOTE_HI = "यह डेमो है, उदाहरण के लिए बनाया गया"
BADGE_TEXT = f"{BADGE_HI}: {NOTE_HI}"


def is_demo_asha_id(asha_id: str | None) -> bool:
    return bool(asha_id) and asha_id.strip().upper().startswith(DEMO_ASHA_PREFIX)


def badge() -> dict[str, str]:
    return {"label": BADGE_HI, "note": NOTE_HI}


def demo_claim_ids(db: Session, claim_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """The claims, among `claim_ids`, whose ledger evidence is synthetic only. A claim that has
    any real event is not demo data, so a real record can never be badged as a demo."""
    ids = list(claim_ids)
    if not ids:
        return set()
    rows = db.execute(
        sa.select(PaymentEventLedger.claim_id, sa.func.max(sa.case((PaymentEventLedger.is_synthetic.is_(False), 1), else_=0)),
                  sa.func.count())
        .where(PaymentEventLedger.claim_id.in_(ids)).group_by(PaymentEventLedger.claim_id)).all()
    return {claim_id for claim_id, any_real, _ in rows if not any_real}
