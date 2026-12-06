"""Resolve form labels to approved mappings and period-valid rates."""

import calendar
from datetime import date

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..config import Settings
from ..db.enums import ConfigStatus, RateSource, RateType
from ..db.models import ActivityHeadMapping, IncentiveHead, RateCardVersion, Worker

DEMO_RATE_CARD_PAISE = {"A5": 10_000, "A12": 20_000, "A40": 5_000}


def resolve_activity_rates(
    db: Session,
    worker: Worker,
    *,
    year: int,
    month: int,
    settings: Settings,
) -> tuple[dict[str, tuple[str, int]], set[str]]:
    """Return unique exact-match labels with a rate that covers the whole month."""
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
