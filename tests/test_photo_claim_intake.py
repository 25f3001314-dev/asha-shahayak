from datetime import date, datetime, timezone
from decimal import Decimal

from asha_shahayak.claims_intake.readers import ActivityRow, DocumentExtraction, MockDocumentReader
from asha_shahayak.claims_intake.rates import resolve_activity_rates
from asha_shahayak.claims_intake.validation import validate_extraction
from asha_shahayak.config import Settings
from asha_shahayak.db import models
from tests.test_database_foundation import add, make_head, make_rate, make_user, make_worker


def extraction(**overrides):
    fields = {
        "asha_id": "ASHA-101",
        "asha_name": "Test Worker",
        "period_month": 3,
        "period_year": 2026,
        "rows": [
            ActivityRow(
                sequence=5,
                program="Health",
                activity="A5",
                incentive_per_unit_rupees=Decimal("100"),
                monthly_quantity=2,
                asha_total_rupees=Decimal("200"),
                bcpm_total_rupees=Decimal("200"),
            )
        ],
    }
    fields.update(overrides)
    return DocumentExtraction(**fields)


def test_exact_verified_rate_and_monthly_totals_pass():
    result = validate_extraction(
        extraction(),
        expected_asha_id="ASHA-101",
        expected_asha_name="Test Worker",
        activity_rates={"A5": ("immunization", 10_000)},
    )

    assert result.status == "ok"
    assert result.lines[0].expected_total_paise == 20_000


def test_unmapped_rate_is_incomplete_and_never_uses_the_printed_rate_as_eligibility():
    result = validate_extraction(
        extraction(),
        expected_asha_id="ASHA-101",
        expected_asha_name="Test Worker",
        activity_rates={},
    )

    assert result.status == "incomplete"
    assert result.lines[0].unit_rate_paise is None
    assert "verified_rate_or_mapping_unavailable" in result.flags


def test_mismatched_form_totals_require_review_and_demo_is_explicit():
    result = validate_extraction(
        extraction(
            rows=[
                ActivityRow(
                    sequence=5,
                    program="Health",
                    activity="A5",
                    incentive_per_unit_rupees=Decimal("100"),
                    monthly_quantity=2,
                    asha_total_rupees=Decimal("150"),
                    bcpm_total_rupees=Decimal("200"),
                )
            ]
        ),
        expected_asha_id="ASHA-101",
        expected_asha_name="Test Worker",
        activity_rates={"A5": ("immunization", 10_000)},
        demo_labels={"a5"},
    )

    assert result.status == "review"
    assert result.lines[0].demo_rate is True
    assert "asha_total_mismatch" in result.flags


async def test_mock_reader_is_offline_and_deterministic():
    reader = MockDocumentReader(extraction())

    result = await reader.read(b"%PDF-1.7 synthetic", "application/pdf")

    assert result.asha_id == "ASHA-101"


def test_demo_mode_uses_the_required_environment_name(monkeypatch):
    monkeypatch.setenv("ASHA_DEMO_MODE", "1")

    assert Settings(_env_file=None).asha_demo_mode is True


def test_sample_rate_is_invisible_without_demo_flag_and_period_bound(db):
    officer = make_user(db, "bcpm", state_code="UP")
    worker = make_worker(db, asha_id="ASHA-RATE", state_code="UP")
    head = make_head(db, code="A5")
    add(
        db,
        models.ActivityHeadMapping,
        incentive_head_id=head.id,
        activity_type="immunization",
        authority_ref="DEMO-ONLY",
        effective_from=date(2026, 3, 1),
        effective_to=date(2026, 3, 31),
        status="active",
        approved_by_user_id=officer.id,
        approved_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
    )
    make_rate(
        db,
        head,
        approver=officer,
        status="active",
        source_type="sample_only",
        rate_amount_paise=10_000,
        effective_from=date(2026, 3, 1),
        effective_to=date(2026, 3, 31),
    )

    hidden, _ = resolve_activity_rates(db, worker, year=2026, month=3, settings=Settings())
    demo, demo_labels = resolve_activity_rates(
        db, worker, year=2026, month=3, settings=Settings(asha_demo_mode=True)
    )
    partial, _ = resolve_activity_rates(
        db, worker, year=2026, month=4, settings=Settings(asha_demo_mode=True)
    )

    assert hidden == {}
    assert demo["a5"] == ("immunization", 10_000)
    assert "a5" in demo_labels
    assert "a5" not in partial  # A5 is bound to March; the always-on form demo rows are separate


async def test_moic_photo_review_page_requires_signin_and_loads(client, make_user, bearer):
    username = make_user("moic", state_code="UP", block_code="B1")
    auth = await bearer(username)

    response = await client.get("/dashboard/photo-claims", headers=auth)

    assert response.status_code == 200
    assert "MOIC फोटो दावा समीक्षा" in response.text
    assert "कोई फोटो दावा उपलब्ध नहीं" in response.text
