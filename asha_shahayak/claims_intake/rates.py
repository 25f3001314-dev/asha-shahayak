"""Resolve form labels to approved mappings and period-valid rates."""

import calendar
from datetime import date, datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..config import Settings
from ..db.enums import ConfigStatus, RateSource, RateType
from ..db.models import ActivityHeadMapping, IncentiveHead, RateCardVersion, Worker

# Demo only (ASHA_DEMO_MODE): serials 1-9 of the printed monthly incentive form, matched by
# serial number. Rates are the form's printed amounts; they are not an official entitlement.
FORM_DEMO_ROWS = {
    1: ("community_health", 200), 2: ("national_programme", 150), 3: ("other_approved", 150),
    4: ("maternal_health", 300), 5: ("antenatal_care", 300), 6: ("postnatal_care", 300),
    7: ("child_health", 300), 8: ("family_planning", 300), 9: ("institutional_delivery", 100),
}  # "immunization" is left out on purpose: the A5/demo-story heads already use it
DEMO_RATE_CARD_PAISE = {"A5": 10_000, "A12": 20_000, "A40": 5_000}
DEMO_RATE_CARD_PAISE.update({f"F{n}": rupees * 100 for n, (_t, rupees) in FORM_DEMO_ROWS.items()})


def ensure_form_demo_rates(db: Session) -> None:
    """Idempotently create the demo heads for FORM_DEMO_ROWS. Needs one existing user as approver."""
    from ..db.models import User

    if db.scalar(sa.select(IncentiveHead.id).where(IncentiveHead.code == "F1", IncentiveHead.state_code == "ALL")):
        return
    approver = db.scalar(sa.select(User).order_by(User.created_at).limit(1))
    if approver is None:
        return
    now = datetime.now(timezone.utc)
    for number, (activity_type, rupees) in FORM_DEMO_ROWS.items():
        head = IncentiveHead(
            code=f"F{number}", name=f"फ़ॉर्म क्रम {number}", scheme_code="DEMO", state_code="ALL",
            description="Demonstration head for the printed form. Not an official incentive head.",
        )
        db.add(head)
        db.flush()
        db.add(ActivityHeadMapping(
            incentive_head_id=head.id, activity_type=activity_type, status=ConfigStatus.ACTIVE.value,
            authority_ref="DEMO ONLY: not a government order", effective_from=date(2020, 1, 1),
            approved_by_user_id=approver.id, approved_at=now,
        ))
        db.add(RateCardVersion(
            incentive_head_id=head.id, version_no=1, rate_amount_paise=rupees * 100, rate_type="per_unit",
            effective_from=date(2020, 1, 1), source_type="sample_only", source_ref="DEMO ONLY",
            status=ConfigStatus.ACTIVE.value, approved_by_user_id=approver.id, approved_at=now,
        ))
    db.flush()


def resolve_activity_rates(
    db: Session,
    worker: Worker,
    *,
    year: int,
    month: int,
    settings: Settings,
) -> tuple[dict[str, tuple[str, int]], set[str]]:
    """Return unique exact-match labels with a rate that covers the whole month."""
    if settings.asha_demo_mode:
        ensure_form_demo_rates(db)
    period_start = date(year, month, 1)
    period_end = date(year, month, calendar.monthrange(year, month)[1])
    rows = db.execute(
        sa.select(ActivityHeadMapping, IncentiveHead, RateCardVersion)
        .join(IncentiveHead, IncentiveHead.id == ActivityHeadMapping.incentive_head_id)
        .join(RateCardVersion, RateCardVersion.incentive_head_id == IncentiveHead.id)
        .where(
            ActivityHeadMapping.status == ConfigStatus.ACTIVE.value,
            ActivityHeadMapping.effective_from <= period_start,
            sa.or_(
                ActivityHeadMapping.effective_to.is_(None),
                ActivityHeadMapping.effective_to >= period_end,
            ),
            RateCardVersion.status == ConfigStatus.ACTIVE.value,
            RateCardVersion.effective_from <= period_start,
            sa.or_(
                RateCardVersion.effective_to.is_(None),
                RateCardVersion.effective_to >= period_end,
            ),
            IncentiveHead.is_active.is_(True),
            IncentiveHead.state_code.in_([worker.state_code, "ALL"]),
            RateCardVersion.rate_type.in_(
                [RateType.PER_UNIT.value, RateType.PER_VISIT.value]
            ),
        )
    ).all()
    candidates: dict[str, set[tuple[str, int, str]]] = {}
    by_activity_type: dict[str, set[str]] = {}
    demo_labels: set[str] = set()
    for mapping, head, rate in rows:
        if rate.source_type == RateSource.OFFICIAL.value:
            source = "official"
        elif (
            settings.asha_demo_mode
            and rate.source_type == RateSource.SAMPLE_ONLY.value
            and head.code in DEMO_RATE_CARD_PAISE
            and rate.rate_amount_paise == DEMO_RATE_CARD_PAISE[head.code]
        ):
            source = "demo"
        else:
            continue
        aliases = {mapping.activity_type, head.name, head.code}
        by_activity_type.setdefault(mapping.activity_type, set()).add(str(mapping.id))
        for alias in aliases:
            key = " ".join(alias.casefold().split())
            candidates.setdefault(key, set()).add(
                (mapping.activity_type, rate.rate_amount_paise, source)
            )
    result: dict[str, tuple[str, int]] = {}
    ambiguous_types = {
        activity_type for activity_type, mapping_ids in by_activity_type.items()
        if len(mapping_ids) != 1
    }
    for key, values in candidates.items():
        if len(values) != 1 or next(iter(values))[0] in ambiguous_types:
            continue
        activity_type, amount, source = next(iter(values))
        result[key] = (activity_type, amount)
        if source == "demo":
            demo_labels.add(key)
    return result, demo_labels
