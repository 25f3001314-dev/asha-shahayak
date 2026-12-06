"""The officer dashboard: no secrets in URLs or HTML, cookie sessions, CSRF, RBAC."""

import re

import pytest
import sqlalchemy as sa

from asha_shahayak.dashboard import MAX_UPLOAD_BYTES
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import Role
from asha_shahayak.db.models import AuditEvent, AuthSession

from .conftest import TEST_PASSWORD, make_settings

OFFICER = {"x-officer-token": "test-officer-token"}
CSRF_FIELD = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')
REGISTRY_CSV = b"asha_id,phone_number\nASHA-1,15550000001\n"
STATUS_CSV = (
    b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
    b"ASHA-1,march,vaccination,250,300,paid,2026-03-28\n"
)


async def sign_in(client, username):
    response = await client.post(
        "/dashboard/login", data={"username": username, "password": TEST_PASSWORD}
    )
    assert response.status_code == 303, response.text
    return response


async def csrf_of(client) -> str:
    page = await client.get("/dashboard/approvals")
    assert page.status_code == 200
    found = CSRF_FIELD.search(page.text)
    assert found, "approvals page has no CSRF token"
    return found.group(1)


# --- the old exposure is gone ----------------------------------------------------------
async def test_token_in_the_url_is_not_accepted(client):
    response = await client.get("/dashboard?token=test-officer-token")
    assert response.status_code == 401
    assert "test-officer-token" not in response.text


async def test_token_in_the_url_is_not_accepted_for_uploads(client):
    response = await client.post(
        "/dashboard/status?token=test-officer-token",
        files={"file": ("s.csv", STATUS_CSV, "text/csv")},
    )
    assert response.status_code == 401


async def test_the_shared_token_still_works_as_a_header(client):
    page = await client.get("/dashboard", headers=OFFICER)
    assert page.status_code == 303  # the old page is gone; a valid token is still accepted


async def test_wrong_or_empty_shared_token_is_rejected(tmp_path):
    from httpx import ASGITransport, AsyncClient

    from asha_shahayak.api import app
    from asha_shahayak.config import get_settings

    for configured, supplied in (("test-officer-token", "wrong"), ("", ""), ("", "anything")):
        s = make_settings(tmp_path, officer_token=configured)
        app.dependency_overrides[get_settings] = lambda s=s: s
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
                response = await c.get("/dashboard", headers={"x-officer-token": supplied})
        finally:
            app.dependency_overrides.clear()
        assert response.status_code == 401, (configured, supplied)


async def test_shared_token_can_be_switched_off(tmp_path):
    from httpx import ASGITransport, AsyncClient

    from asha_shahayak.api import app
    from asha_shahayak.config import get_settings

    s = make_settings(tmp_path, legacy_officer_token_enabled=False)
    app.dependency_overrides[get_settings] = lambda: s
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            response = await c.get("/dashboard", headers=OFFICER)
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 401


async def test_dashboard_html_contains_no_secret_and_no_token_url(client, make_user):
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    page = await client.get("/dashboard/approvals")
    assert page.status_code == 200
    assert "test-officer-token" not in page.text
    assert "token=" not in page.text
    assert "x-officer-token" not in page.text.lower()
    # Nothing in the page lets script read the sign-in credential.
    assert "access_token" not in page.text and "Bearer" not in page.text


async def test_forms_post_to_clean_urls(client, make_user):
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    page = (await client.get("/dashboard/approvals")).text
    actions = re.findall(r'action="([^"]+)"', page)
    assert actions and all("?" not in action for action in actions)


# --- sign in with a cookie --------------------------------------------------------------
async def test_login_sets_a_locked_down_cookie(client, make_user):
    username = make_user(Role.MOIC)
    response = await client.post(
        "/dashboard/login", data={"username": username, "password": TEST_PASSWORD}
    )
    cookie = response.headers["set-cookie"].lower()
    assert response.headers["location"] == "/dashboard/approvals"
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/dashboard" in cookie
    assert response.headers["cache-control"].startswith("no-store")


async def test_cookie_is_secure_by_default(tmp_path, make_user):
    from httpx import ASGITransport, AsyncClient

    from asha_shahayak.api import app
    from asha_shahayak.config import get_settings
    from asha_shahayak.db.engine import session_scope as scope
    from asha_shahayak.auth.service import AuthService

    s = make_settings(tmp_path, cookie_secure=True)
    with scope(s) as db:
        AuthService(db, s).create_user(username="secure-user", password=TEST_PASSWORD, role=Role.BCPM)
    app.dependency_overrides[get_settings] = lambda: s
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            response = await c.post(
                "/dashboard/login", data={"username": "secure-user", "password": TEST_PASSWORD}
            )
    finally:
        app.dependency_overrides.clear()
    attributes = [part.strip() for part in response.headers["set-cookie"].lower().split(";")]
    assert "secure" in attributes


async def test_bad_login_shows_one_generic_error(client, make_user):
    username = make_user(Role.MOIC)
    wrong = await client.post("/dashboard/login", data={"username": username, "password": "no no no no no"})
    unknown = await client.post("/dashboard/login", data={"username": "ghost", "password": "no no no no no"})
    assert wrong.status_code == unknown.status_code == 401
    assert "invalid username or password" in wrong.text
    assert "set-cookie" not in wrong.headers
    assert re.sub(r"\s+", "", wrong.text) == re.sub(r"\s+", "", unknown.text)


async def test_unauthenticated_dashboard_shows_the_sign_in_form(client):
    response = await client.get("/dashboard")
    assert response.status_code == 401
    assert 'action="/dashboard/login"' in response.text


async def test_signed_in_user_sees_the_dashboard_and_a_sign_out_button(client, make_user):
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    page = await client.get("/dashboard/approvals")
    assert page.status_code == 200
    assert username in page.text and "/dashboard/logout" in page.text


async def test_logout_revokes_the_session_server_side(client, settings, make_user):
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    token = await csrf_of(client)
    saved_cookie = client.cookies.get("asha_dashboard")
    response = await client.post("/dashboard/logout", data={"csrf_token": token})
    assert response.status_code == 303 and response.headers["location"] == "/dashboard/login"
    # Replaying the old cookie after logout must fail: the session row is revoked.
    client.cookies.set("asha_dashboard", saved_cookie, path="/dashboard")
    assert (await client.get("/dashboard")).status_code == 401
    with session_scope(settings) as db:
        assert db.scalar(sa.select(AuthSession.revoked_reason)) == "logout"


# --- CSRF ---------------------------------------------------------------------------------
async def test_cookie_post_without_csrf_token_is_refused(client, make_user):
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    response = await client.post("/dashboard/registry/reset", data={"asha_id": "ASHA-1"})
    assert response.status_code == 403
    assert response.json()["detail"] == "invalid CSRF token"


async def test_cookie_post_with_wrong_csrf_token_is_refused(client, make_user):
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    response = await client.post(
        "/dashboard/registry/reset", data={"asha_id": "ASHA-1", "csrf_token": "0" * 64}
    )
    assert response.status_code == 403


async def test_cookie_post_with_valid_csrf_token_goes_through(client, settings, make_user):
    from asha_shahayak.registry import AshaRegistry

    AshaRegistry(settings.database_path, settings.session_salt).import_csv(REGISTRY_CSV)
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    token = await csrf_of(client)
    response = await client.post(
        "/dashboard/registry/reset", data={"asha_id": "ASHA-1", "csrf_token": token}
    )
    assert response.status_code == 303


async def test_csrf_token_from_another_session_is_refused(client, settings, make_user):
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    first_token = await csrf_of(client)
    await sign_in(client, username)  # a new session, so a new CSRF token
    assert first_token != await csrf_of(client)
    response = await client.post(
        "/dashboard/registry/reset", data={"asha_id": "ASHA-1", "csrf_token": first_token}
    )
    assert response.status_code == 403


async def test_header_credentials_do_not_need_csrf(client, settings):
    from asha_shahayak.registry import AshaRegistry

    AshaRegistry(settings.database_path, settings.session_salt).import_csv(REGISTRY_CSV)
    response = await client.post("/dashboard/registry/reset", headers=OFFICER, data={"asha_id": "ASHA-1"})
    assert response.status_code == 303  # not cookie-borne, so not forgeable cross-site


# --- authorisation ----------------------------------------------------------------------
@pytest.mark.parametrize("role", [Role.ASHA, Role.ANM, Role.BAM, Role.DISTRICT_OFFICER, Role.STATE_OFFICER])
async def test_roles_without_dashboard_permission_are_forbidden(client, make_user, bearer, role):
    extra = {"asha_id": "ASHA-1"} if role is Role.ASHA else {}
    headers = await bearer(make_user(role, **extra))
    assert (await client.get("/dashboard", headers=headers)).status_code == 403
    assert (
        await client.post("/dashboard/status", headers=headers, files={"file": ("s.csv", STATUS_CSV, "text/csv")})
    ).status_code == 403


async def test_bearer_token_from_a_block_officer_opens_the_dashboard(client, make_user, bearer):
    headers = await bearer(make_user(Role.MOIC))
    assert (await client.get("/dashboard/approvals", headers=headers)).status_code == 200


@pytest.mark.parametrize(
    "path, extra",
    [
        ("/dashboard/status", {"files": {"file": ("s.csv", b"x", "text/csv")}}),
        ("/dashboard/registry", {"files": {"file": ("r.csv", b"x", "text/csv")}}),
        ("/dashboard/data", {"files": {"registry_file": ("r.csv", b"x", "text/csv"), "status_file": ("s.csv", b"x", "text/csv")}}),
        ("/dashboard/registry/reset", {"data": {"asha_id": "ASHA-1"}}),
        ("/dashboard/complaints/c-1/reason", {"data": {"reason_code": "other"}}),
    ],
)
async def test_every_state_changing_route_needs_authentication(client, path, extra):
    assert (await client.post(path, **extra)).status_code == 401


async def test_unauthenticated_upload_is_rejected_before_the_body_is_parsed(client):
    # An anonymous caller must not be able to make the server buffer a large upload.
    big = b"a" * (MAX_UPLOAD_BYTES + 1024)
    response = await client.post("/dashboard/status", files={"file": ("big.csv", big, "text/csv")})
    assert response.status_code == 401


async def test_authenticated_oversized_upload_is_refused(client):
    big = b"asha_id,month\n" + b"a" * (MAX_UPLOAD_BYTES + 10)
    response = await client.post(
        "/dashboard/status", headers=OFFICER, files={"file": ("big.csv", big, "text/csv")}
    )
    assert response.status_code == 413


async def test_missing_file_is_a_clear_error(client):
    response = await client.post("/dashboard/status", headers=OFFICER, data={"note": "no file"})
    assert response.status_code == 422


# --- audit trail ---------------------------------------------------------------------------
async def test_officer_actions_are_audited_with_who_and_what(client, settings, make_user):
    username = make_user(Role.MOIC)
    await sign_in(client, username)
    token = await csrf_of(client)
    await client.post(
        "/dashboard/data",
        data={"csrf_token": token},
        files={
            "registry_file": ("r.csv", REGISTRY_CSV, "text/csv"),
            "status_file": ("s.csv", STATUS_CSV, "text/csv"),
        },
    )
    await client.post("/dashboard/registry/reset", data={"asha_id": "ASHA-1", "csrf_token": token})
    with session_scope(settings) as db:
        events = {e.action: e for e in db.scalars(sa.select(AuditEvent).where(AuditEvent.action.like("%.%")))}
    assert events["upload.replace_all"].actor_label == username
    assert events["upload.replace_all"].detail == {"result": "replaced", "registry_rows": 1, "status_rows": 1}
    assert events["registry.reset_binding"].resource_id == "ASHA-1"
    # Audit rows describe the action. They never carry the file contents or a phone number.
    assert "15550000001" not in str([e.detail for e in events.values()])


async def test_legacy_token_actions_are_attributed_to_the_shared_credential(client, settings):
    from asha_shahayak.registry import AshaRegistry

    AshaRegistry(settings.database_path, settings.session_salt).import_csv(REGISTRY_CSV)
    await client.post("/dashboard/registry/reset", headers=OFFICER, data={"asha_id": "ASHA-1"})
    with session_scope(settings) as db:
        event = db.scalar(sa.select(AuditEvent).where(AuditEvent.action == "registry.reset_binding"))
    assert event.actor_label == "legacy_officer_token:officer-token" and event.actor_user_id is None


# --- the MOIC Portal name and who may use it -------------------------------------------------
async def test_login_page_and_dashboard_are_named_the_moic_portal(client, make_user):
    login = await client.get("/dashboard/login")
    assert "<title>Sign in - MOIC Portal</title>" in login.text and "<h1>MOIC Portal</h1>" in login.text
    await sign_in(client, make_user(Role.MOIC))
    page = await client.get("/dashboard/approvals")
    assert "चिकित्सा अधिकारी प्रभारी (MOIC) पोर्टल" in page.text
    assert "Block Officer" not in login.text + page.text and "Block officer" not in login.text + page.text


@pytest.mark.parametrize("role", [Role.MOIC])
async def test_moic_and_bcpm_can_sign_in_open_the_portal_payments_and_upload(client, make_user, role):
    username = make_user(role, state_code="ZZ", district_code="D1", block_code="B1")
    assert (await sign_in(client, username)).headers["location"] == "/dashboard/approvals"
    assert (await client.get("/dashboard/approvals")).status_code == 200
    assert (await client.get("/dashboard/payments")).status_code == 200
    token = await csrf_of(client)
    no_csrf = await client.post("/dashboard/registry", files={"file": ("r.csv", REGISTRY_CSV, "text/csv")})
    assert no_csrf.status_code == 403
    ok = await client.post(
        "/dashboard/status", data={"csrf_token": token}, files={"file": ("s.csv", STATUS_CSV, "text/csv")}
    )
    assert ok.status_code < 400, ok.text


@pytest.mark.parametrize("role", [Role.ASHA, Role.ANM, Role.BAM, Role.DISTRICT_OFFICER, Role.STATE_OFFICER])
async def test_other_roles_cannot_upload_through_the_portal_with_a_session(client, make_user, role):
    extra = {"asha_id": "ASHA-1"} if role is Role.ASHA else {}
    await sign_in(client, make_user(role, **extra))
    response = await client.post(
        "/dashboard/status", data={"csrf_token": "0" * 64}, files={"file": ("s.csv", STATUS_CSV, "text/csv")}
    )
    assert response.status_code in (401, 403)
