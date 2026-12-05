"""Demo story generator and source watchers.

The guarantee under test: the generator can show a full journey (all 11 stages) without ever
showing a confirmed payment, it is badged everywhere, it is idempotent, and it refuses to touch a
real state or a real worker."""

from datetime import datetime, timezone

import pytest
import sqlalchemy as sa

from asha_shahayak.db import models
from asha_shahayak.db.enums import LedgerEventType, SourceMode
from asha_shahayak.government_integration.access import StateScope
from asha_shahayak.government_integration.dashboards import officer_views
from asha_shahayak.government_integration.dashboards.voice_status import payment_stage_reply
from asha_shahayak.government_integration.dashboards.worker_view import build_worker_dashboard
from asha_shahayak.government_integration.demo_marker import BADGE_HI, DEMO_STATE, NOTE_HI
from asha_shahayak.government_integration.demo_story import (
    DemoStoryRefused, VARIANTS, build_demo_story,
)
from asha_shahayak.government_integration.tracking import build_timeline
from asha_shahayak.government_integration.watchers import (
    SourceWatcher, WatcherError, WatcherRegistry, default_registry,
)
from asha_shahayak.auth.permissions import ROLE_PERMISSIONS
from asha_shahayak.auth.principal import Principal
from asha_shahayak.db.enums import Role
from asha_shahayak.factset import EvidenceState
from asha_shahayak.validator import validate_reply
from tests.test_database_foundation import make_claim, make_worker
from tests.test_government_integration import BR, UP, box, cfg  # noqa: F401  (fixtures)

pytestmark = pytest.mark.govint

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
ZZ = StateScope.for_state(DEMO_STATE)
HINDI_QUERY = "मेरा पिछले महीने का पैसा किस स्टेज पर है?"


@pytest.fixture
def story(db, cfg, box):
    result = build_demo_story(db, cfg, box, now=NOW)
    db.commit()
    return dict(db=db, cfg=cfg, box=box, result=result)


def claim_of(db, asha_id):
    worker = db.scalar(sa.select(models.Worker).where(models.Worker.asha_id == asha_id))
    return worker, db.scalar(sa.select(models.Claim).where(models.Claim.worker_id == worker.id))


def test_the_smooth_journey_has_all_eleven_stages_and_is_never_confirmed(story):
    db = story["db"]
    worker, claim = claim_of(db, "DEMO-ASHA-001")
    timeline = build_timeline(db, ZZ, claim.id, now=NOW)
    assert [s.state.value for s in timeline.stages] == ["SYNTHETIC"] * 11
    assert timeline.data_origin == "synthetic" and timeline.real_event_count == 0
    assert timeline.payment.confirmed is False and timeline.payment.status == "unknown"
    assert claim.paid_amount_paise == 0 and claim.status == "bam_processing_pending"
    events = db.scalars(sa.select(models.PaymentEventLedger).where(models.PaymentEventLedger.claim_id == claim.id)).all()
    assert len(events) == 11
    assert all(e.is_synthetic and e.source_mode == "mock" and e.verification_result == "unverified" for e in events)


def test_the_five_journeys_stop_where_the_story_says(story):
    db = story["db"]
    seen = {v.key: v for v in story["result"].variants}
    assert {k: v.last_stage_with_evidence for k, v in seen.items()} == {
        "smooth": 11, "stuck_moic": 4, "stuck_bam": 5, "pfms_no_bank": 8, "rejected": 5}
    assert seen["stuck_moic"].claim_status == "bcpm_verified"
    assert seen["stuck_bam"].claim_status == "moic_approved"
    assert seen["rejected"].claim_status == "rejected"
    assert not any(v.payment_confirmed for v in seen.values())
    assert {v.data_origin for v in seen.values()} == {"synthetic"}
    _, rejected = claim_of(db, "DEMO-ASHA-005")
    timeline = build_timeline(db, ZZ, rejected.id, now=NOW)
    assert timeline.stage(5).outcome == "rejected"
    _, stuck = claim_of(db, "DEMO-ASHA-002")
    assert (NOW - stuck.status_changed_at).days == 12


def test_rerun_is_idempotent_even_at_another_time(story):
    db, cfg, box = story["db"], story["cfg"], story["box"]
    counts = lambda: [db.scalar(sa.select(sa.func.count()).select_from(m)) for m in (  # noqa: E731
        models.Worker, models.Claim, models.Activity, models.PaymentEventLedger, models.ApprovalHistory, models.User)]
    before = counts()
    again = build_demo_story(db, cfg, box, now=NOW.replace(hour=15))
    db.commit()
    assert counts() == before
    assert again.events_created == 0 and again.events_existing == sum(len(v.schedule) for v in VARIANTS)


def test_the_generator_refuses_a_real_state_unless_told_on_purpose(db, cfg, box):
    with pytest.raises(DemoStoryRefused, match="demo state"):
        build_demo_story(db, cfg, box, now=NOW, state_code="UP")
    assert db.scalar(sa.select(sa.func.count()).select_from(models.Worker)) == 0
    allowed = build_demo_story(db, cfg, box, now=NOW, state_code="UP", allow_non_demo_state=True)
    assert allowed.state_code == "UP" and allowed.events_created > 0
    worker = db.scalar(sa.select(models.Worker).where(models.Worker.asha_id == "DEMO-ASHA-001"))
    assert worker.state_code == "UP"  # still a DEMO-marked worker


def test_the_generator_will_not_use_a_real_worker_or_account(db, cfg, box):
    make_worker(db, asha_id="DEMO-ASHA-003", state_code=DEMO_STATE)  # a real worker named "Test Worker"
    db.commit()
    with pytest.raises(DemoStoryRefused, match="real worker"):
        build_demo_story(db, cfg, box, now=NOW)
    assert db.scalar(sa.select(sa.func.count()).select_from(models.Claim)) == 0
    assert db.scalar(sa.select(sa.func.count()).select_from(models.PaymentEventLedger)) == 0
    db.rollback()
    db.execute(sa.delete(models.Worker))
    db.add(models.User(username="demo-anm-zz", password_hash="real-hash", role="anm", state_code=DEMO_STATE))
    db.commit()
    with pytest.raises(DemoStoryRefused, match="not a demo account"):
        build_demo_story(db, cfg, box, now=NOW)


def test_demo_accounts_cannot_sign_in(story):
    users = story["db"].scalars(sa.select(models.User)).all()
    assert {u.role for u in users} == {"anm", "bcpm", "moic", "bam", "asha"}
    assert all(u.password_hash.startswith("!") for u in users)


def test_worker_dashboard_badges_demo_claims_and_only_demo_claims(story, db):
    worker, _ = claim_of(db, "DEMO-ASHA-001")
    data = build_worker_dashboard(db, worker, period=(2026, 11), now=NOW)
    assert data["has_demo_data"] and data["has_synthetic_data"]
    assert data["demo_badge"] == {"label": BADGE_HI, "note": NOTE_HI}
    card = data["claims"][0]
    assert card["is_demo"] and card["demo_badge"]["label"] == BADGE_HI
    assert card["payment"]["confirmed"] is False and card["amounts"]["paid_rupees"] is None
    assert all(s["is_demo"] for s in card["stages"] if s["is_synthetic"])
    assert data["statement"][0]["is_demo"] is True


def test_a_real_claim_carries_no_badge(db, cfg, box):
    worker = make_worker(db, asha_id="ASHA-REAL-1")
    claim = make_claim(db, worker, claim_number="CLM-REAL-1", period_year=2026, period_month=11)
    from asha_shahayak.government_integration.tracking import EventStore, ObservedEvent
    EventStore(db, UP, box, cfg).record(
        ObservedEvent(external_system="up_bank_response", source_mode=SourceMode.FILE_IMPORT,
                      event_type=LedgerEventType.PAYMENT_PROCESSING, external_event_id="R-1",
                      claim_ref=claim.claim_number, source_timestamp=NOW),
        actor_identity="t", state_code="UP", now=NOW)
    db.commit()
    data = build_worker_dashboard(db, worker, period=(2026, 11), now=NOW)
    assert not data["has_demo_data"] and data["demo_badge"] is None
    assert data["claims"][0]["is_demo"] is False and data["claims"][0]["demo_badge"] is None
    assert data["statement"][0]["is_demo"] is False


def test_voice_reply_for_a_demo_claim_is_badged_soft_and_not_a_payment(story, db):
    worker, _ = claim_of(db, "DEMO-ASHA-001")
    reply, facts = payment_stage_reply(db, worker, HINDI_QUERY, now=NOW)
    assert BADGE_HI in reply and NOTE_HI in reply and "नकली" not in reply
    assert "₹" not in reply and "पुष्टि" in reply
    assert facts.get("payment_status").state is EvidenceState.UNKNOWN
    assert validate_reply(reply, facts)[0]


def test_officer_views_badge_demo_claims_and_show_the_waiting_queues(story, db):
    anm = db.scalar(sa.select(models.User).where(models.User.role == "anm"))

    def principal(role):
        user = db.scalar(sa.select(models.User).where(models.User.role == role))
        return Principal(username=user.username, role=Role(role), permissions=ROLE_PERMISSIONS[Role(role)],
                         auth_method="bearer", user_id=user.id, state_code=DEMO_STATE,
                         district_code=user.district_code, block_code=user.block_code)

    assert anm is not None
    moic = officer_views.moic_view(db, principal("moic"), ZZ, now=NOW)
    queue = moic["approval_queue"]
    assert [r["asha_id"] for r in queue] == ["DEMO-ASHA-002"]
    assert queue[0]["is_demo"] is True and queue[0]["demo_badge"]["note"] == NOTE_HI and queue[0]["age_days"] == 12
    assert moic["demo_badge"]["label"] == BADGE_HI
    bam = officer_views.bam_view(db, principal("bam"), ZZ, now=NOW)
    assert [r["asha_id"] for r in bam["processing_queue"]] == ["DEMO-ASHA-003"]
    assert bam["processing_queue"][0]["is_demo"] is True


# --- source watchers -------------------------------------------------------------------------
def test_watchers_report_last_seen_health_and_events_and_say_there_is_no_live_connection(story, db):
    registry = default_registry()
    rows = {r["code"]: r for r in registry.overview(db, ZZ, now=NOW, state_code=DEMO_STATE)}
    assert set(rows) == {"anm_voucher_feed", "bcpm_mis_file", "moic_approvals", "bam_processing",
                         "fams_pfms_response", "bank_response_file", "mock_live_feed"}
    feed = rows["mock_live_feed"]
    assert feed["health"] == "ok" and feed["last_seen_at"] and feed["connected_to_government"] is False
    total = sum(len(v.schedule) for v in VARIANTS)
    assert feed["events_produced"] == {"real": 0, "synthetic": total}
    assert "permission" in feed["live_note"]
    # The mock feed wrote through the demo system names, so the per-source watchers see their stages too.
    assert rows["anm_voucher_feed"]["events_produced"]["synthetic"] == 2 * len(VARIANTS)
    assert rows["moic_approvals"]["events_produced"]["synthetic"] == 4  # smooth, stuck_bam, pfms_no_bank, and the rejection
    assert rows["bank_response_file"]["events_produced"]["real"] == 0
    assert all(r["connected_to_government"] is False for r in rows.values())


def test_a_watcher_never_runs_live_and_a_new_source_is_one_registration(db, cfg, box):
    registry = default_registry()
    with pytest.raises(WatcherError, match="permission"):
        registry.run(db, UP, box, cfg, registry.get("bcpm_mis_file"), mode=SourceMode.LIVE, actor_identity="t")
    with pytest.raises(WatcherError, match="no watcher"):
        registry.get("pfms_live")
    fresh = WatcherRegistry()
    fresh.register(SourceWatcher(
        code="br_voucher_feed", title_en="BR voucher feed", title_hi="BR वाउचर फ़ीड", ledger_system="up_asha_incentive_app",
        stages=(1, 2), adapter_system="asha_incentive_app",
        connector_codes={SourceMode.MOCK: "asha_incentive_app_mock"}))
    with pytest.raises(WatcherError, match="already registered"):
        fresh.register(fresh.get("br_voucher_feed"))
    status = fresh.status(db, BR, fresh.get("br_voucher_feed"), now=NOW, state_code="BR")
    assert status.health == "never_seen" and status.last_seen_at is None and status.events_real == 0
    result = fresh.run(db, BR, box, cfg, fresh.get("br_voucher_feed"), mode=SourceMode.MOCK, actor_identity="t",
                       options={"claims": (("CLM-BR-1", "ASHA-BR-1", 1000),)}, now=NOW, state_code="BR")
    assert result.ok and result.created == 2
    after = fresh.status(db, BR, fresh.get("br_voucher_feed"), now=NOW, state_code="BR")
    assert after.health == "ok" and after.events_synthetic == 2 and after.last_seen_at
