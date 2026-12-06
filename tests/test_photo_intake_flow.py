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
    assert "आधिकारिक हक़" not in reply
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


async def test_printed_form_rows_match_by_serial_number_in_demo_mode(tmp_path, monkeypatch):
    """The paper form has no codes: in demo mode serials 1-9 resolve to demo rates, and blank
    program / BCPM columns do not block it; serials beyond 9 are still refused."""
    import asha_shahayak.claims_intake.service as service

    settings = _settings(tmp_path)
    _prepare(settings)
    rows = [
        ActivityRow(sequence=1, activity="ग्राम स्वास्थ्य पोषण दिवस में ...", incentive_per_unit_rupees=Decimal("200"),
                    monthly_quantity=2, asha_total_rupees=Decimal("400")),
        ActivityRow(sequence=9, incentive_per_unit_rupees=Decimal("100"), monthly_quantity=3,
                    asha_total_rupees=Decimal("300")),
    ]
    extraction = _extraction().model_copy(update={"rows": rows})
    monkeypatch.setattr(service, "get_document_reader", lambda _s: MockDocumentReader(extraction))

    async def quiet(*a, **k):
        return None

    monkeypatch.setattr(service, "_send_reply", quiet)
    monkeypatch.setattr(service, "_deliver_notices", quiet)
    assert await process_photo_document(
        {"from": SENDER, "type": "image", "id": "wamid-form", "image": {"id": "media-1"}},
        settings, FakeMediaClient(), "R1",
    )
    reply = confirm_latest_photo("हाँ", SENDER, settings, True)
    assert "पुष्टि दर्ज हुई" in reply, reply
    with session_scope(settings) as db:
        assert db.query(Claim).one().calculated_amount_paise == 70_000

    bad = _extraction().model_copy(update={"rows": [
        ActivityRow(sequence=30, incentive_per_unit_rupees=Decimal("100"), monthly_quantity=1,
                    asha_total_rupees=Decimal("100"))]})
    from asha_shahayak.claims_intake.rates import resolve_activity_rates
    from asha_shahayak.claims_intake.validation import validate_extraction

    with session_scope(settings) as db:
        from asha_shahayak.db.models import Worker
        w = db.query(Worker).one()
        rates, demo = resolve_activity_rates(db, w, year=2026, month=3, settings=settings)
        result = validate_extraction(bad, expected_asha_id="ASHA-101", expected_asha_name="Test Worker",
                                     activity_rates=rates, demo_labels=demo)
    assert result.status == "incomplete"


def test_untouched_printed_rows_are_ignored_but_a_blank_form_is_not_a_claim():
    from asha_shahayak.claims_intake.validation import validate_extraction

    blank = ActivityRow(sequence=2, incentive_per_unit_rupees=Decimal("150"))
    filled = ActivityRow(sequence=5, program="Health", activity="A5", incentive_per_unit_rupees=Decimal("100"),
                         monthly_quantity=2, asha_total_rupees=Decimal("200"), bcpm_total_rupees=Decimal("200"))
    rates = {"a5": ("immunization", 10_000)}
    ok = validate_extraction(_extraction().model_copy(update={"rows": [blank, filled, blank]}),
                             expected_asha_id="ASHA-101", expected_asha_name="Test Worker", activity_rates=rates)
    assert ok.status == "ok" and len(ok.lines) == 1
    empty = validate_extraction(_extraction().model_copy(update={"rows": [blank, blank]}),
                                expected_asha_id="ASHA-101", expected_asha_name="Test Worker", activity_rates=rates)
    assert empty.status == "incomplete" and "rows" in empty.missing_fields


async def test_the_reply_shows_what_was_read_and_which_row_failed(tmp_path, monkeypatch):
    import asha_shahayak.claims_intake.service as service

    settings = _settings(tmp_path)
    _prepare(settings)
    rows = [
        ActivityRow(sequence=1, incentive_per_unit_rupees=Decimal("200"), monthly_quantity=2,
                    asha_total_rupees=Decimal("400")),
        ActivityRow(sequence=30, incentive_per_unit_rupees=Decimal("100"), monthly_quantity=3,
                    asha_total_rupees=Decimal("300")),
    ]
    monkeypatch.setattr(service, "get_document_reader",
                        lambda _s: MockDocumentReader(_extraction().model_copy(update={"rows": rows})))
    said: list[str] = []

    async def collect(text):
        said.append(text)

    await process_photo_document(
        {"from": SENDER, "type": "image", "id": "wamid-x", "image": {"id": "media-1"}},
        settings, FakeMediaClient(), "R1", reply=collect,
    )
    text = "\n".join(said)
    assert "क्रम 30" in text and "दर/मैपिंग उपलब्ध नहीं" in text and "क्रम 1:" not in said[-1]

    ok_rows = [rows[0]]
    monkeypatch.setattr(service, "get_document_reader",
                        lambda _s: MockDocumentReader(_extraction().model_copy(update={"rows": ok_rows})))
    said.clear()
    await process_photo_document(
        {"from": SENDER, "type": "image", "id": "wamid-y", "image": {"id": "media-1"}},
        settings, FakeMediaClient(), "R2", reply=collect,
    )
    assert "क्रम 1: 2 × ₹200 = ₹400" in said[-1] and "हाँ या नहीं" in said[-1]


async def test_unclear_form_reply_says_what_the_header_read_and_what_is_missing(tmp_path, monkeypatch):
    import asha_shahayak.claims_intake.service as service

    settings = _settings(tmp_path)
    _prepare(settings)
    blank = ActivityRow(sequence=1, incentive_per_unit_rupees=Decimal("200"))
    extraction = DocumentExtraction(asha_id=None, asha_name="Test Worker", period_month=None, period_year=2026,
                                    rows=[blank])
    monkeypatch.setattr(service, "get_document_reader", lambda _s: MockDocumentReader(extraction))
    said: list[str] = []

    async def collect(text):
        said.append(text)

    await process_photo_document(
        {"from": SENDER, "type": "image", "id": "wamid-z", "image": {"id": "media-1"}},
        settings, FakeMediaClient(), "R1", reply=collect,
    )
    last = said[-1]
    assert "पढ़ा गया → ID: —, नाम: Test Worker" in last and "कमी:" in last
    assert "कमी: ASHA ID" not in last and "माह" in last and "भरी हुई पंक्तियाँ" in last


async def test_same_document_cannot_be_used_for_a_second_claim(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    _prepare(settings)
    await _submit_photo(settings, monkeypatch)
    confirm_latest_photo("हाँ", SENDER, settings, True)
    said: list[str] = []

    async def collect(text):
        said.append(text)

    ok = await process_photo_document(
        {"from": SENDER, "type": "image", "id": "wamid-photo-2", "image": {"id": "media-1"}},
        settings, FakeMediaClient(), "ASHA-2", reply=collect,
    )
    assert ok is False and "पहले ही भेजा जा चुका" in said[-1]
    with session_scope(settings) as db:
        assert db.query(PhotoIntake).count() == 1 and db.query(Claim).count() == 1


class _CorrectedFormMedia:
    async def download_document(self, media_id: str) -> tuple[bytes, str]:
        return b"%PDF-1.7 a corrected form with different bytes", "application/pdf"


async def test_after_the_moic_rejects_a_form_the_asha_can_send_a_corrected_one(tmp_path, monkeypatch):
    import asha_shahayak.claims_intake.service as service
    from asha_shahayak.officer_flow import _reopen_photo_claim
    from asha_shahayak.status import StatusStore

    settings = _settings(tmp_path)
    _prepare(settings)
    await _submit_photo(settings, monkeypatch)
    confirm_latest_photo("हाँ", SENDER, settings, True)
    store = StatusStore(settings.database_path)
    first = store.rows_with_id()[0]
    store.advance(first["id"], expected_stage="moic_pending", new_stage="rejected",
                  stage_date="2026-12-06", remark="photo unclear")
    _reopen_photo_claim(settings, first["intake_id"])

    corrected = _extraction().model_copy(update={"rows": [_extraction().rows[0].model_copy(
        update={"monthly_quantity": 3, "asha_total_rupees": Decimal("300"), "bcpm_total_rupees": Decimal("300")})]})
    monkeypatch.setattr(service, "get_document_reader", lambda _s: MockDocumentReader(corrected))
    said: list[str] = []

    async def collect(text):
        said.append(text)

    assert await process_photo_document(
        {"from": SENDER, "type": "image", "id": "wamid-photo-3", "image": {"id": "media-1"}},
        settings, _CorrectedFormMedia(), "ASHA-3", reply=collect,
    )
    assert "पहले से दर्ज" not in said[-1]
    assert "पुष्टि दर्ज हुई" in confirm_latest_photo("हाँ", SENDER, settings, True)
    stages = [(r["stage"], r["claimed_amount"]) for r in store.rows_with_id()]
    assert stages == [("rejected", 200), ("moic_pending", 300)]
