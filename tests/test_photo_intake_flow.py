from datetime import date, datetime, timezone
from decimal import Decimal

from cryptography.fernet import Fernet

from asha_shahayak.claims_intake.readers import ActivityRow, DocumentExtraction, MockDocumentReader
from asha_shahayak.claims_intake.service import confirm_latest_photo, process_photo_document
from asha_shahayak.config import Settings
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.models import Activity, ActivityHeadMapping, Claim, PhotoIntake
from asha_shahayak.registry import AshaRegistry
from tests.test_database_foundation import add, make_head, make_rate, make_user, make_worker

SENDER = "919800000001"


class FakeMediaClient:
    async def download_document(self, media_id: str) -> tuple[bytes, str]:
        assert media_id == "media-1"
        return b"%PDF-1.7 synthetic form", "application/pdf"


def _settings(tmp_path) -> Settings:
    return Settings(
        database_path=str(tmp_path / "photo-flow.sqlite3"),
        session_salt="test-session-salt",
        integration_encryption_keys=Fernet.generate_key().decode(),
        asha_demo_mode=True,
        _env_file=None,
    )


def _extraction() -> DocumentExtraction:
    return DocumentExtraction(
        asha_id="ASHA-101",
        asha_name="Test Worker",
        period_month=3,
        period_year=2026,
        rows=[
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
    )


def _prepare(settings: Settings) -> None:
    with session_scope(settings) as db:
        officer = make_user(
            db, role="bcpm", state_code="UP", district_code="D1", block_code="B1"
        )
        worker = make_worker(
            db,
            asha_id="ASHA-101",
            state_code="UP",
            district_code="D1",
            block_code="B1",
            registration_status="registered",
        )
        head = make_head(db, code="A5")
        add(
            db,
            ActivityHeadMapping,
            incentive_head_id=head.id,
            activity_type="immunization",
            authority_ref="DEMO ONLY",
            effective_from=date(2026, 1, 1),
            status="active",
            approved_by_user_id=officer.id,
            approved_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        make_rate(
            db,
            head,
            approver=officer,
            status="active",
            source_type="sample_only",
            rate_amount_paise=10_000,
            effective_from=date(2026, 1, 1),
        )

    registry = AshaRegistry(settings.database_path, settings.session_salt)
    registry.import_csv(f"asha_id,phone_number\nASHA-101,{SENDER}\n".encode())
    assert registry.bind_sender("ASHA-101", SENDER)


async def _submit_photo(settings: Settings, monkeypatch) -> None:
    import asha_shahayak.claims_intake.service as service

    async def no_reply(*args, **kwargs):
        return None

    monkeypatch.setattr(service, "get_document_reader", lambda _settings: MockDocumentReader(_extraction()))
    monkeypatch.setattr(service, "_send_reply", no_reply)
    monkeypatch.setattr(service, "_deliver_notices", no_reply)
    assert await process_photo_document(
        {"from": SENDER, "type": "image", "id": "wamid-photo", "image": {"id": "media-1"}},
        settings,
        FakeMediaClient(),
        "ASHA-1",
    )


async def test_photo_requires_explicit_yes_before_creating_activity_or_claim(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    _prepare(settings)
    await _submit_photo(settings, monkeypatch)

    with session_scope(settings) as db:
        intake = db.query(PhotoIntake).one()
        assert intake.status == "confirmation_pending"
        assert db.query(Activity).count() == 0
        assert db.query(Claim).count() == 0

    reply = confirm_latest_photo("नहीं", SENDER, settings, False)

    assert "दावा नहीं बनाया" in reply
    with session_scope(settings) as db:
        assert db.query(PhotoIntake).one().status == "cancelled"
        assert db.query(Activity).count() == 0
        assert db.query(Claim).count() == 0


async def test_explicit_yes_builds_monthly_claim_through_existing_claim_service(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    _prepare(settings)
    await _submit_photo(settings, monkeypatch)

    reply = confirm_latest_photo("हाँ", SENDER, settings, True)

    assert "पुष्टि दर्ज हुई" in reply
    assert "डेमो दर" in reply
    with session_scope(settings) as db:
        intake = db.query(PhotoIntake).one()
        activity = db.query(Activity).one()
        claim = db.query(Claim).one()
        assert intake.status == "claim_created" and intake.claim_id == claim.id
        assert activity.activity_date is None
        assert activity.period_year == 2026 and activity.period_month == 3
        assert activity.quantity == 2 and activity.source_system == "manual_entry"
        assert activity.evidence_ref.startswith("photo-intake:")
        assert claim.period_year == 2026 and claim.period_month == 3
        assert claim.calculated_amount_paise == 20_000
    from asha_shahayak.status import StatusStore

    rows = StatusStore(settings.database_path).rows_with_id()
    assert len(rows) == 1 and rows[0]["stage"] == "moic_pending" and rows[0]["month"] == "march"
    assert rows[0]["claimed_amount"] == 200 and rows[0]["intake_id"] and rows[0]["claim_number"]
