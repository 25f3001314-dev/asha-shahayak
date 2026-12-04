"""The chat demo: off by default, signed-in users only, and never another worker's data."""

import json
import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.config import get_settings
from asha_shahayak.db.enums import Role
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.status import StatusStore

from .conftest import TEST_PASSWORD, make_settings

PAYMENT_QUESTION = "mera payment batao"


@pytest.fixture
def demo_settings(tmp_path, monkeypatch):
    from demo_test_bot import main as demo_main

    settings = make_settings(tmp_path, demo_enabled=True)
    # The demo module reads its own settings object for data access; point it at the same
    # database the test authenticates against.
    monkeypatch.setattr(demo_main, "settings", settings)
    monkeypatch.setattr(demo_main, "selected_asha_id", None)
    demo_main._sessions.clear()
    AshaRegistry(settings.database_path, settings.session_salt).import_csv(
        b"asha_id,phone_number\nASHA-1,15550000001\nASHA-2,15550000002\n"
    )
    StatusStore(settings.database_path).import_csv(
        b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
        b"ASHA-1,march,vaccination,250,300,paid,2026-03-28\n"
        b"ASHA-2,march,vaccination,450,777,moic_pending,2026-03-30\n"
    )
    return settings


@pytest.fixture
async def demo(demo_settings):
    app.dependency_overrides[get_settings] = lambda: demo_settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def user(demo_settings):
    from asha_shahayak.auth.service import AuthService
    from asha_shahayak.db.engine import session_scope

    def create(role, username, **fields):
        with session_scope(demo_settings) as db:
            AuthService(db, demo_settings).create_user(
                username=username, password=TEST_PASSWORD, role=role, **fields
            )
        return username

    return create


async def headers_for(client, username):
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD}
    )
    return {"authorization": f"Bearer {response.json()['access_token']}"}


async def ask(client, headers, text, session="abcdefgh"):
    return await client.post(
        "/api/text", json={"text": text}, headers={**headers, "x-session-id": session}
    )


# --- off by default ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "method, path",
    [("GET", "/chat"), ("GET", "/api/health"), ("POST", "/api/text"), ("POST", "/api/voice")],
)
async def test_demo_routes_do_not_exist_unless_enabled(tmp_path, method, path):
    off = make_settings(tmp_path)  # demo_enabled defaults to False
    assert off.demo_enabled is False
    app.dependency_overrides[get_settings] = lambda: off
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            response = await c.request(method, path, json={"text": "x"} if method == "POST" else None)
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 404


async def test_a_valid_login_does_not_turn_a_disabled_demo_on(tmp_path):
    from asha_shahayak.auth.service import AuthService
    from asha_shahayak.db.engine import session_scope

    off = make_settings(tmp_path)
    with session_scope(off) as db:
        AuthService(db, off).create_user(username="staff-user", password=TEST_PASSWORD, role=Role.ADMIN)
    app.dependency_overrides[get_settings] = lambda: off
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            token = (
                await c.post("/api/v1/auth/login", json={"username": "staff-user", "password": TEST_PASSWORD})
            ).json()["access_token"]
            response = await c.post(
                "/api/text", json={"text": "ASHA-1 payment"}, headers={"authorization": f"Bearer {token}"}
            )
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 404


# --- no anonymous access ---------------------------------------------------------------------
async def test_anonymous_callers_cannot_read_any_worker_data(demo):
    for body in ("ASHA-1 payment batao", "ASHA-2", PAYMENT_QUESTION):
        response = await demo.post("/api/text", json={"text": body})
        assert response.status_code == 401
        assert "300" not in response.text and "777" not in response.text
    assert (await demo.post("/api/voice", content=b"x" * 4000)).status_code == 401


async def test_anonymous_health_reveals_nothing(demo, demo_settings):
    response = await demo.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert demo_settings.database_path not in response.text


# --- an ASHA sees only herself --------------------------------------------------------------
async def test_asha_sees_her_own_record_without_choosing_an_id(demo, user):
    user(Role.ASHA, "asha-one", asha_id="ASHA-1")
    response = await ask(demo, await headers_for(demo, "asha-one"), PAYMENT_QUESTION)
    assert response.status_code == 200
    body = response.json()
    assert body["asha_id"] == "ASHA-1"
    assert "300 रुपये" in body["reply"] and "777" not in body["reply"]


async def test_asha_cannot_read_another_workers_record_by_naming_her(demo, user):
    user(Role.ASHA, "asha-one", asha_id="ASHA-1")
    headers = await headers_for(demo, "asha-one")
    for attempt in ("ASHA-2 payment batao", "asha-2 ke payment ke bare me batao", "ASHA-2", "ASHA-404 payment"):
        response = await ask(demo, headers, attempt)
        assert response.status_code == 200
        reply = response.json()["reply"]
        assert "सिर्फ़ अपनी ASHA ID" in reply, attempt
        assert "777" not in reply and "MOIC" not in reply, attempt
        assert response.json()["asha_id"] == "ASHA-1"  # still herself, never the other worker


async def test_refusal_is_identical_for_existing_and_nonexistent_ids(demo, user):
    user(Role.ASHA, "asha-one", asha_id="ASHA-1")
    headers = await headers_for(demo, "asha-one")
    real = (await ask(demo, headers, "ASHA-2 payment")).json()["reply"]
    fake = (await ask(demo, headers, "ASHA-999 payment")).json()["reply"]
    assert real == fake  # IDs cannot be probed through the refusal message


async def test_naming_her_own_id_is_fine(demo, user):
    user(Role.ASHA, "asha-one", asha_id="ASHA-1")
    response = await ask(demo, await headers_for(demo, "asha-one"), "ASHA-1 payment batao")
    assert "300 रुपये" in response.json()["reply"]


async def test_two_users_with_the_same_browser_session_id_do_not_share_state(demo, user):
    user(Role.BCPM, "officer-a")
    user(Role.BCPM, "officer-b")
    a, b = await headers_for(demo, "officer-a"), await headers_for(demo, "officer-b")
    await ask(demo, a, "ASHA-2", session="shared-sid-1")  # A picks ASHA-2
    followup = await ask(demo, b, PAYMENT_QUESTION, session="shared-sid-1")
    assert "777" not in followup.json()["reply"]
    assert followup.json()["asha_id"] is None  # B has selected nobody


# --- staff -------------------------------------------------------------------------------------
async def test_block_officer_can_look_up_any_worker_as_before(demo, user):
    user(Role.BCPM, "officer-a")
    headers = await headers_for(demo, "officer-a")
    selected = await ask(demo, headers, "ASHA-2")
    assert "ASHA-2 चुन ली गई है" in selected.json()["reply"]
    reply = await ask(demo, headers, PAYMENT_QUESTION)
    assert "ASHA-2" in reply.json()["reply"]


@pytest.mark.parametrize("role", [Role.ANM, Role.MOIC, Role.BAM, Role.DISTRICT_OFFICER, Role.STATE_OFFICER])
async def test_roles_without_chat_permission_are_forbidden(demo, user, role):
    user(role, "someone-else")
    response = await ask(demo, await headers_for(demo, "someone-else"), "ASHA-1 payment")
    assert response.status_code == 403


# --- health detail ---------------------------------------------------------------------------------
async def test_health_detail_depends_on_the_role_and_never_shows_the_database_path(demo, demo_settings, user):
    user(Role.ASHA, "asha-one", asha_id="ASHA-1")
    user(Role.ADMIN, "the-admin")
    asha = (await demo.get("/api/health", headers=await headers_for(demo, "asha-one"))).json()
    admin = (await demo.get("/api/health", headers=await headers_for(demo, "the-admin"))).json()
    assert "registry_count" not in asha and "session_salt_set" not in asha
    assert admin["registry_count"] == 2 and admin["status_rows"] == 2
    for body in (asha, admin):
        assert "database" not in body and demo_settings.database_path not in json.dumps(body)


# --- stored data -------------------------------------------------------------------------------------
async def test_long_numbers_typed_into_the_chat_are_not_stored(demo, demo_settings, user):
    user(Role.BCPM, "officer-a")
    await ask(demo, await headers_for(demo, "officer-a"), "mera number 9876543210 hai ASHA-1")
    with sqlite3.connect(demo_settings.database_path) as db:
        stored = " ".join(row[0] for row in db.execute("SELECT payload_json FROM intake_requests"))
    assert "9876543210" not in stored and "[number removed]" in stored
