"""Demo story generator: builds example worker journeys from work record to reconciliation.

What it makes, in one transaction the caller commits:

* five example ASHA workers (`DEMO-ASHA-001` to `DEMO-ASHA-005`) and one demo officer per role,
  none of whom can sign in (their password hash is not a valid hash);
* for each worker a real claim, recorded and moved ANM -> BCPM -> MOIC -> BAM with the ordinary
  claim service, so stages 3 to 6 follow the same rules and audit trail as any claim;
* synthetic ledger events for every stage the story reaches, written through the `mock_live_feed`
  source watcher and the ordinary sync engine, so they are stored with `source_mode = mock`.

Five journeys are told: a smooth one, one waiting at MOIC for 12 days, one waiting at BAM, one
accepted by PFMS with no bank credit, and one rejected.

What it never does: pay anyone, set a paid amount, or create a confirmed payment. The database
refuses to treat a mock event as verified or confirmed, so even the smooth journey shows
`payment.confirmed = false`. Screens badge these claims "डेमो डेटा" (see `demo_marker`).

Safety rules: it runs only in the demo state (`ZZ`) unless the caller says so on purpose, it
touches only workers whose ASHA ID starts with `DEMO-ASHA-`, and it refuses to reuse a worker or
user it did not create. It is idempotent: running it again changes nothing.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from .. import claims_service as cs
from ..auth.permissions import ROLE_PERMISSIONS
from ..auth.principal import Principal
from ..config import Settings
from ..db.base import utcnow
from ..db.enums import ConfigStatus, LedgerEventType, Role, SourceMode
from ..db.models import (
    ActivityHeadMapping, Claim, IncentiveHead, PaymentEventLedger, RateCardVersion, User, Worker,
)
from .access import StateScope
from .adapters import MOCK_NOTICE
from .core.crypto import SecretBox
from .core.idempotency import idempotency_key
from .dashboards.worker_view import previous_period
from .demo_marker import BADGE_TEXT, DEMO_ASHA_PREFIX, DEMO_STATE
from .tracking import build_timeline
from .tracking.event_store import ObservedEvent
from .watchers import WatcherError, default_registry

#: Not a valid password hash, so nobody can sign in as a demo officer.
NO_LOGIN = "!demo-account-no-login"
WORKER_NAME_PREFIX = "डेमो आशा"
HEAD_CODE = "DEMO-IMMUNIZATION"
ACTIVITIES_PER_WORKER = 3
ACTOR = "demo-story-generator"
OFFICER_ROLES = (Role.ANM, Role.BCPM, Role.MOIC, Role.BAM)
SYSTEM_APP, SYSTEM_MIS, SYSTEM_BANK = "up_asha_incentive_app", "up_bcpm_mis", "up_bank_response"
_E = LedgerEventType

#: stage -> (ledger system, event type, stage marker). "5r" is a MOIC rejection.
STAGE_EVENTS: dict[int | str, tuple[str, LedgerEventType, str | None]] = {
    1: (SYSTEM_APP, _E.ACTIVITY_REPORTED, None), 2: (SYSTEM_APP, _E.CLAIM_SUBMITTED, None),
    3: (SYSTEM_MIS, _E.CLAIM_VERIFIED, "anm_verified"), 4: (SYSTEM_MIS, _E.STATUS_OBSERVED, "bcpm_entered"),
    5: (SYSTEM_MIS, _E.CLAIM_APPROVED, "moic_approved"), "5r": (SYSTEM_MIS, _E.CLAIM_REJECTED, "moic_rejected"),
    6: (SYSTEM_MIS, _E.STATUS_OBSERVED, "bam_processed"), 7: (SYSTEM_BANK, _E.STATUS_OBSERVED, "fams_accepted"),
    8: (SYSTEM_BANK, _E.STATUS_OBSERVED, "pfms_accepted"), 9: (SYSTEM_BANK, _E.PAYMENT_PROCESSING, None),
    10: (SYSTEM_BANK, _E.PAYMENT_SUCCESS, None), 11: (SYSTEM_BANK, _E.RECONCILED, None),
}
_STAGE_OF_OFFICER = {"anm": 3, "bcpm": 4, "moic": 5, "bam": 6}


@dataclass(frozen=True)
class Variant:
    key: str
    asha_id: str
    title_hi: str
    officer_steps: tuple[str, ...]  # claim-service stages advanced, in order
    schedule: tuple[tuple[int | str, int], ...]  # (stage, days before now) of each synthetic event
    reject_reason: str | None = None  # the last officer step rejects instead of advancing


VARIANTS: tuple[Variant, ...] = (
    Variant("smooth", f"{DEMO_ASHA_PREFIX}001", "सीधी यात्रा: सभी चरण पूरे", ("anm", "bcpm", "moic", "bam"),
            ((1, 24), (2, 23), (3, 21), (4, 18), (5, 15), (6, 13), (7, 11), (8, 10), (9, 8), (10, 6), (11, 5))),
    Variant("stuck_moic", f"{DEMO_ASHA_PREFIX}002", "MOIC स्वीकृति पर 12 दिन से रुका", ("anm", "bcpm"),
            ((1, 20), (2, 19), (3, 16), (4, 12))),
    Variant("stuck_bam", f"{DEMO_ASHA_PREFIX}003", "BAM प्रक्रिया पर रुका", ("anm", "bcpm", "moic"),
            ((1, 30), (2, 29), (3, 27), (4, 24), (5, 20))),
    Variant("pfms_no_bank", f"{DEMO_ASHA_PREFIX}004", "PFMS ने स्वीकार किया, बैंक में जमा नहीं दिखा",
            ("anm", "bcpm", "moic", "bam"),
            ((1, 28), (2, 27), (3, 25), (4, 22), (5, 19), (6, 17), (7, 14), (8, 12))),
    Variant("rejected", f"{DEMO_ASHA_PREFIX}005", "MOIC ने अस्वीकार किया", ("anm", "bcpm", "moic"),
            ((1, 15), (2, 14), (3, 12), (4, 9), ("5r", 6)), reject_reason="डेमो: दस्तावेज़ अधूरे"),
)


class DemoStoryRefused(Exception):
    """The generator will not run here. Nothing has been written."""


@dataclass
class VariantResult:
    key: str
    asha_id: str
    claim_number: str
    claim_status: str
    last_stage_with_evidence: int | None
    events_created: int
    data_origin: str
    payment_confirmed: bool


@dataclass
class DemoStoryResult:
    state_code: str
    period: str
    variants: list[VariantResult] = field(default_factory=list)
    events_created: int = 0
    events_existing: int = 0
    badge: str = BADGE_TEXT

    def as_dict(self) -> dict:
        return {"state_code": self.state_code, "period": self.period, "badge": self.badge,
                "events_created": self.events_created, "events_existing": self.events_existing,
                "variants": [v.__dict__ for v in self.variants]}


# --- guards ----------------------------------------------------------------------------------
def check_target(state_code: str, *, allow_non_demo_state: bool) -> str:
    state = (state_code or "").strip().upper()
    if not state:
        raise DemoStoryRefused("a state code is required")
    if state != DEMO_STATE and not allow_non_demo_state:
        raise DemoStoryRefused(
            f"demo data is written only to the demo state {DEMO_STATE}; pass allow_non_demo_state "
            f"to write it to {state} on purpose (the workers stay DEMO-marked and badged)")
    return state


def _demo_worker(db: Session, state: str, variant: Variant) -> Worker | None:
    worker = db.scalar(sa.select(Worker).where(Worker.state_code == state, Worker.asha_id == variant.asha_id))
    if worker is not None and not worker.full_name.startswith(WORKER_NAME_PREFIX):
        raise DemoStoryRefused(f"{variant.asha_id} already belongs to a real worker; nothing was written")
    return worker


# --- reference data --------------------------------------------------------------------------
def _officer(db: Session, state: str, role: Role, district: str, block: str) -> User:
    username = f"demo-{role.value}-{state.lower()}"
    user = db.scalar(sa.select(User).where(User.username == username))
    if user is not None:
        if user.password_hash != NO_LOGIN:
            raise DemoStoryRefused(f"user {username} exists and is not a demo account; nothing was written")
        return user
    user = User(username=username, display_name=f"डेमो {role.value.upper()}", password_hash=NO_LOGIN,
                role=role.value, state_code=state, district_code=district, block_code=block)
    db.add(user)
    db.flush()
    return user


def _demo_asha_user(db: Session, state: str, variant: "Variant", district: str, block: str) -> User:
    """The demo ASHA's own no-login account. She records the work and builds the claim, so the
    demo BCPM who enters it is a different person (maker-checker holds for demo data too)."""
    username = f"demo-asha-{variant.asha_id.lower()}-{state.lower()}"
    user = db.scalar(sa.select(User).where(User.username == username))
    if user is not None:
        if user.password_hash != NO_LOGIN:
            raise DemoStoryRefused(f"user {username} exists and is not a demo account; nothing was written")
        return user
    user = User(username=username, display_name="डेमो ASHA", password_hash=NO_LOGIN, role=Role.ASHA.value,
                state_code=state, district_code=district, block_code=block, asha_id=variant.asha_id)
    db.add(user)
    db.flush()
    return user


def _principal(user: User) -> Principal:
    role = Role(user.role)
    return Principal(username=user.username, role=role, permissions=ROLE_PERMISSIONS[role],
                     auth_method="demo-generator", user_id=user.id, state_code=user.state_code,
                     district_code=user.district_code, block_code=user.block_code, asha_id=user.asha_id)


def _reference_rates(db: Session, state: str, approver: User, now: datetime) -> None:
    head = db.scalar(sa.select(IncentiveHead).where(IncentiveHead.state_code == state, IncentiveHead.code == HEAD_CODE))
    if head is None:
        head = IncentiveHead(code=HEAD_CODE, name="डेमो: टीकाकरण प्रोत्साहन (उदाहरण)", scheme_code="DEMO",
                             state_code=state, description="Demonstration head. Not an official incentive head.")
        db.add(head)
        db.flush()
    if db.scalar(sa.select(ActivityHeadMapping.id).where(ActivityHeadMapping.incentive_head_id == head.id).limit(1)) is None:
        db.add(ActivityHeadMapping(
            incentive_head_id=head.id, activity_type="immunization", status=ConfigStatus.ACTIVE.value,
            authority_ref="DEMO ONLY: not a government order", effective_from=date(2020, 1, 1),
            approved_by_user_id=approver.id, approved_at=now))
    if db.scalar(sa.select(RateCardVersion.id).where(RateCardVersion.incentive_head_id == head.id).limit(1)) is None:
        db.add(RateCardVersion(
            incentive_head_id=head.id, version_no=1, rate_amount_paise=10000, rate_type="per_unit",
            effective_from=date(2020, 1, 1), source_type="sample_only", source_ref="DEMO ONLY",
            status=ConfigStatus.ACTIVE.value, approved_by_user_id=approver.id, approved_at=now))
    db.flush()


# --- events ----------------------------------------------------------------------------------
def _event(variant: Variant, stage: int | str, claim_number: str, amount: int, when: datetime) -> ObservedEvent:
    system, kind, marker = STAGE_EVENTS[stage]
    return ObservedEvent(
        external_system=system, event_type=kind, source_mode=SourceMode.MOCK, stage_marker=marker,
        external_event_id=f"demo:{claim_number}:{stage}", claim_ref=claim_number, asha_id=variant.asha_id,
        amount_paise=amount if int(str(stage).rstrip("r")) >= 3 else None, source_timestamp=when,
        raw={"notice": MOCK_NOTICE, "demo_story": variant.key, "stage": str(stage)})


def _last_stage(timeline) -> int | None:
    known = [s.number for s in timeline.stages if s.state.value != "UNKNOWN"]
    return max(known) if known else None


# --- the generator ---------------------------------------------------------------------------
def build_demo_story(
    db: Session, settings: Settings, box: SecretBox, *, now: datetime | None = None,
    state_code: str = DEMO_STATE, allow_non_demo_state: bool = False,
    district_code: str = "DEMO-D1", block_code: str = "DEMO-B1",
) -> DemoStoryResult:
    state = check_target(state_code, allow_non_demo_state=allow_non_demo_state)
    now = now or utcnow()
    year, month = previous_period(now)
    scope = StateScope.for_state(state)
    # Refuse before writing anything if a real worker holds one of the demo IDs.
    for variant in VARIANTS:
        _demo_worker(db, state, variant)

    officers = {role.value: _officer(db, state, role, district_code, block_code) for role in OFFICER_ROLES}
    principals = {key: _principal(user) for key, user in officers.items()}
    _reference_rates(db, state, officers["bcpm"], now)
    result = DemoStoryResult(state, f"{year:04d}-{month:02d}")

    pending: list[tuple[Variant, str, list[ObservedEvent]]] = []
    for number, variant in enumerate(VARIANTS, start=1):
        worker = _demo_worker(db, state, variant)
        if worker is None:
            worker = Worker(
                asha_id=variant.asha_id, full_name=f"{WORKER_NAME_PREFIX} {number}", state_code=state,
                district_code=district_code, block_code=block_code, phc_code="DEMO-PHC", subcentre_code="DEMO-SC",
                village_code="DEMO-VILLAGE", assigned_anm_user_id=officers["anm"].id,
                assigned_bcpm_user_id=officers["bcpm"].id, registration_status="registered")
            db.add(worker)
            db.flush()
        maker = _principal(_demo_asha_user(db, state, variant, district_code, block_code))
        for i in range(ACTIVITIES_PER_WORKER):
            cs.record_activity(db, maker, worker, activity_type="immunization",
                               activity_date=date(year, month, 5 + i), beneficiary_ref=f"demo-child-{number}-{i}")
        built = cs.build_claim(db, maker, worker, year, month, now=now)
        claim = built.claim
        if claim is None:
            raise DemoStoryRefused("the demo claim could not be built (no active demo rate)")
        _advance(db, principals, claim, variant, now, created=built.created)
        amount = claim.calculated_amount_paise or 0
        events = [_event(variant, stage, claim.claim_number, amount, now - timedelta(days=days))
                  for stage, days in variant.schedule]
        pending.append((variant, claim.claim_number, events))

    # Skip events the ledger already holds, so a rerun at another time is a true no-op.
    all_events = [e for _, _, evs in pending for e in evs]
    keys = {idempotency_key(state, e.external_system, e.external_event_id): e for e in all_events}
    held = set(db.scalars(sa.select(PaymentEventLedger.idempotency_key).where(
        PaymentEventLedger.idempotency_key.in_(list(keys)))))
    fresh = [e for k, e in keys.items() if k not in held]
    result.events_existing = len(keys) - len(fresh)
    if fresh:
        registry = default_registry()
        try:
            run = registry.run(db, scope, box, settings, registry.get("mock_live_feed"), mode=SourceMode.MOCK,
                               actor_identity=ACTOR, options={"events": fresh}, now=now, state_code=state)
        except WatcherError as error:
            raise DemoStoryRefused(str(error)) from error
        if not run.ok or run.rejected:
            raise DemoStoryRefused(f"the mock feed run did not store every event ({run.status})")
        result.events_created = run.created

    new_ids = {e.external_event_id for e in fresh}
    for variant, claim_number, events in pending:
        claim = db.scalar(sa.select(Claim).where(Claim.claim_number == claim_number, Claim.state_code == state))
        timeline = build_timeline(db, scope, claim.id, now=now)
        result.variants.append(VariantResult(
            variant.key, variant.asha_id, claim_number, claim.status, _last_stage(timeline),
            sum(1 for e in events if e.external_event_id in new_ids), timeline.data_origin,
            timeline.payment.confirmed))
    return result


def _advance(db: Session, principals: dict[str, Principal], claim, variant: Variant, now: datetime, *,
             created: bool) -> None:
    """Move the claim through this variant's officer steps (only the steps not yet taken), then
    date the new rows to match the story. A claim already in review is left as it is."""
    acted: list[str] = []
    for index, key in enumerate(variant.officer_steps):
        stage = cs.STAGES[key]
        if claim.status != stage.from_status.value:
            continue
        last = index == len(variant.officer_steps) - 1
        if last and variant.reject_reason:
            cs.transition(db, principals[key], claim, key, cs.REJECT, reason=variant.reject_reason)
        else:
            cs.transition(db, principals[key], claim, key, cs.ADVANCE)
        acted.append(key)
    if not acted and not created:
        return
    days = {str(stage): d for stage, d in variant.schedule}
    done = [days.get(str(_STAGE_OF_OFFICER[k]), days.get("5r")) for k in acted]
    last_days = min(done) if done else days["2"]
    # Only the claim's own "waiting since" date is moved. The approval history is append-only
    # and keeps the real time the demo steps were taken.
    claim.status_changed_at = now - timedelta(days=last_days)
    db.flush()


__all__ = ["DemoStoryRefused", "DemoStoryResult", "VARIANTS", "build_demo_story", "check_target"]
