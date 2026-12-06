import pytest
from urllib.parse import unquote_plus
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.complaints import ComplaintStore
from asha_shahayak.config import Settings, get_settings
from asha_shahayak.ledger import Ledger
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.status import StatusStore
from asha_shahayak.whatsapp import reply_for_text
from seed_demo import seed


OFFICER = {"x-officer-token": "test-token"}



def said(response) -> str:
    """The message the upload routes put in their redirect to the approvals page."""
    return unquote_plus(response.headers.get("location", ""))


@pytest.fixture
def dashboard_settings(tmp_path):
    settings = Settings(
        database_path=str(tmp_path / "dashboard.sqlite3"),
        officer_token="test-token",
        session_salt="test-salt",  # explicit: registry upload needs it, so the test must say so
        _env_file=None,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    yield settings
    app.dependency_overrides.clear()


def _register_and_bind(settings, asha_id, phone):
    AshaRegistry(settings.database_path, settings.session_salt).import_csv(
        f"asha_id,phone_number\n{asha_id},{phone}\n".encode()
    )
    reply_for_text(asha_id, "ASHA-bind", settings, phone)


@pytest.mark.asyncio
async def test_dashboard_empty_state_and_token(dashboard_settings):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.get("/dashboard")
        page = await client.get("/dashboard", headers=OFFICER)

    assert denied.status_code == 401
    assert page.status_code == 303 and page.headers["location"] == "/dashboard/payments"


@pytest.mark.asyncio
async def test_dashboard_reads_ledger_and_rejects_bad_csv(dashboard_settings):
    Ledger(dashboard_settings.database_path).append({"label": "DEMO", "amount": 100})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/dashboard", headers=OFFICER)
        upload = await client.post(
            "/dashboard/status",
            headers=OFFICER,
            files={"file": ("bad.csv", b"activity,month\nvaccination,march", "text/csv")},
        )

    assert page.status_code == 303
    assert "CSV error: CSV columns must be" in said(upload)


@pytest.mark.asyncio
async def test_dashboard_rejects_bad_month_csv(dashboard_settings):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/dashboard/status",
            headers=OFFICER,
            files={
                "file": (
                    "bad-month.csv",
                    b"activity,month,status,amount\nvaccination,monsoon,paid,100",
                    "text/csv",
                )
            },
        )

    assert "CSV error: invalid month on row 2" in said(upload)


@pytest.mark.asyncio
async def test_uploaded_block_csv_is_used_by_whatsapp_reply(dashboard_settings):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/dashboard/status",
            headers=OFFICER,
            files={
                "file": (
                    "block.csv",
                    (
                        b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
                        b"ASHA-42,march,vaccination,250,300,moic_pending,2026-03-28\n"
                    ),
                    "text/csv",
                )
            },
        )

    assert upload.status_code == 303
    _register_and_bind(dashboard_settings, "ASHA-42", "15550000042")
    reply = reply_for_text(
        "vaccination march count 3 amount 250",
        "ASHA-input",
        dashboard_settings,
        "15550000042",
    )

    assert "MOIC approval pending" in reply
    assert "भुगतान हो चुका है" not in reply


def test_seeded_demo_dashboard_loads(tmp_path, monkeypatch):
    database = tmp_path / "demo.sqlite3"
    seed(str(database))
    # The app lifespan reads settings from the environment, so point it at this database
    # (and keep it from writing a stray file in the working directory).
    monkeypatch.setenv("ASHA_DATABASE_PATH", str(database))
    monkeypatch.setenv("ASHA_RETENTION_INTERVAL_HOURS", "0")
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_path=str(database), officer_token="my-local-token", _env_file=None
    )
    try:
        from fastapi.testclient import TestClient

        with TestClient(app) as client:
            response = client.get("/dashboard", headers={"x-officer-token": "my-local-token"}, follow_redirects=False)
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()

    assert response.status_code == 303


def test_pending_returns_a_non_empty_complaint(tmp_path):
    store = ComplaintStore(str(tmp_path / "complaints.sqlite3"))
    store.create("complaint-1", "ASHA-1", "amount mismatch")

    complaints = store.pending()

    assert len(complaints) == 1
    assert complaints[0]["complaint_id"] == "complaint-1"
    assert complaints[0]["draft"] == "amount mismatch"


def test_officer_token_default_is_empty(monkeypatch):
    monkeypatch.delenv("ASHA_OFFICER_TOKEN", raising=False)
    from asha_shahayak.config import Settings

    assert Settings(_env_file=None).officer_token == ""


@pytest.mark.asyncio
async def test_local_demo_reads_dashboard_uploaded_status(dashboard_settings, monkeypatch):
    from demo_test_bot import main as demo_main

    monkeypatch.setattr(demo_main, "settings", dashboard_settings)
    monkeypatch.setattr(demo_main, "selected_asha_id", None)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/dashboard/status",
            headers=OFFICER,
            files={
                "file": (
                    "block.csv",
                    (
                        b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
                        b"ASHA-42,march,vaccination,250,300,paid,2026-03-05\n"
                    ),
                    "text/csv",
                )
            },
        )

    assert upload.status_code == 303
    # The demo user must identify as a registered worker before any record is shown.
    AshaRegistry(dashboard_settings.database_path, dashboard_settings.session_salt).import_csv(
        b"asha_id,phone_number\nASHA-42,15550000042\n"
    )
    demo_main.bot_response("ASHA-42", "ASHA-demo-select")
    result = demo_main.bot_response(
        "vaccination march count 3 amount 250",
        "ASHA-demo-test",
    )
    assert "भुगतान हो चुका है" in result["reply"]


@pytest.mark.asyncio
async def test_combined_dashboard_upload_replaces_both_datasets(dashboard_settings):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/dashboard/data",
            headers=OFFICER,
            files={
                "registry_file": (
                    "registry.csv",
                    b"asha_id,phone_number\nASHA-1,15550000001\n",
                    "text/csv",
                ),
                "status_file": (
                    "status.csv",
                    (
                        b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
                        b"ASHA-1,march,vaccination,250,300,paid,2026-03-28\n"
                    ),
                    "text/csv",
                ),
            },
        )

        replacement = await client.post(
            "/dashboard/data",
            headers=OFFICER,
            files={
                "registry_file": (
                    "registry.csv",
                    b"asha_id,phone_number\nASHA-2,15550000002\n",
                    "text/csv",
                ),
                "status_file": (
                    "status.csv",
                    (
                        b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
                        b"ASHA-2,april,home_visit,450,300,moic_pending,2026-04-02\n"
                    ),
                    "text/csv",
                ),
            },
        )

    assert upload.status_code == 303
    assert "Uploaded 1 ASHA registrations and 1 officer status rows" in said(upload)
    assert replacement.status_code == 303
    from asha_shahayak.registry import AshaRegistry
    assert AshaRegistry(dashboard_settings.database_path, dashboard_settings.session_salt).ids() == {"ASHA-2"}


def test_local_demo_reads_uploaded_status_for_selected_asha(tmp_path, monkeypatch):
    from demo_test_bot import main as demo_main

    settings = Settings(
        database_path=str(tmp_path / "local-demo.sqlite3"),
        session_salt="test-salt",
        _env_file=None,
    )
    AshaRegistry(settings.database_path, settings.session_salt).import_csv(
        b"asha_id,phone_number\nASHA-101,15550000001\n"
    )
    StatusStore(settings.database_path).import_csv(
        (
            b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
            b"ASHA-101,march,vaccination,250,300,paid,2026-03-28\n"
        )
    )
    monkeypatch.setattr(demo_main, "settings", settings)
    monkeypatch.setattr(demo_main, "selected_asha_id", None)

    selected = demo_main.bot_response("ASHA-101", "demo-1")
    result = demo_main.bot_response(
        "vaccination march count 3 amount 250", "demo-2"
    )

    assert "ASHA ID ASHA-101 चुन ली गई है" in selected["reply"]
    assert "ब्लॉक रिकॉर्ड में भुगतान हो चुका है: ₹300" in result["reply"]


def test_local_demo_answers_payment_followup_for_selected_asha(tmp_path, monkeypatch):
    from demo_test_bot import main as demo_main

    settings = Settings(
        database_path=str(tmp_path / "payment-followup.sqlite3"),
        session_salt="test-salt",
        _env_file=None,
    )
    AshaRegistry(settings.database_path, settings.session_salt).import_csv(
        b"asha_id,phone_number\nASHA-106,15550000006\n"
    )
    StatusStore(settings.database_path).import_csv(
        (
            b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
            b"ASHA-106,march,vaccination,250,300,paid,2026-03-28\n"
        )
    )
    monkeypatch.setattr(demo_main, "settings", settings)
    monkeypatch.setattr(demo_main, "selected_asha_id", None)

    demo_main.bot_response("ASHA-106", "demo-1")
    result = demo_main.bot_response("eske payment ke bare me btao", "demo-2")

    assert "ASHA-106 के भुगतान की स्थिति" in result["reply"]
    assert "आपको मिल चुके हैं" in result["reply"]
    assert "300 रुपये" in result["reply"]


def test_local_demo_uses_hindi_fallback_for_incomplete_text(tmp_path, monkeypatch):
    from demo_test_bot import main as demo_main

    settings = Settings(
        database_path=str(tmp_path / "fallback.sqlite3"),
        session_salt="test-salt",
        _env_file=None,
    )
    monkeypatch.setattr(demo_main, "settings", settings)
    monkeypatch.setattr(demo_main, "selected_asha_id", None)

    vague = demo_main.bot_response("kuch nhi", "demo-vague")
    numeric = demo_main.bot_response("106", "demo-numeric")

    assert "extraction_errors" not in vague["reply"]
    assert "पहले ASHA ID भेजें" in vague["reply"]
    assert "पूरी ASHA ID" in numeric["reply"]
