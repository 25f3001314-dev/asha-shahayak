"""Demo sign-in prefill: opt-in, demo mode only, and only for an active ZZ demo account."""

import logging
import re

import pytest

from asha_shahayak.api import app
from asha_shahayak.config import get_settings
from asha_shahayak.db.enums import Role
from asha_shahayak.demo_login import demo_login_prefill, demo_login_refusal, log_demo_login_status
from httpx import ASGITransport, AsyncClient

from .conftest import TEST_PASSWORD, make_settings

DEMO_PASSWORD = "demo-only-password-xyz"


def _settings(tmp_path, **overrides):
    values = dict(demo_enabled=True, demo_login_username="demo-moic", demo_login_password=DEMO_PASSWORD)
    values.update(overrides)
    return make_settings(tmp_path, **values)


def _make(settings, username="demo-moic", state="ZZ", **fields):
    from asha_shahayak.auth.service import AuthService
    from asha_shahayak.db.engine import session_scope

    with session_scope(settings) as db:
        AuthService(db, settings).create_user(
            username=username, password=DEMO_PASSWORD + "-long", role=Role.MOIC, state_code=state, **fields
        )


async def _page(settings):
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            return await c.get("/dashboard/login")
    finally:
        app.dependency_overrides.clear()


def _prefilled(page) -> bool:
    return "demo-moic" in page.text or DEMO_PASSWORD in page.text


async def test_prefill_appears_for_an_opted_in_active_zz_demo_user(tmp_path):
    settings = _settings(tmp_path)
    _make(settings)
    page = await _page(settings)
    assert re.search(r'name="username"[^>]*value="demo-moic"', page.text)
    assert re.search(r'name="password"[^>]*value="%s"' % DEMO_PASSWORD, page.text)
    assert page.headers["cache-control"].startswith("no-store")
    assert demo_login_refusal(settings) is None


@pytest.mark.parametrize(
    "overrides",
    [
        dict(demo_enabled=False),  # flag off
        dict(demo_login_username=""),  # variables unset
        dict(demo_login_password=""),
        dict(demo_login_username="", demo_login_password=""),
        dict(demo_login_username="someone-else"),  # user does not exist
    ],
)
async def test_no_prefill_unless_every_condition_holds(tmp_path, overrides):
    settings = _settings(tmp_path, **overrides)
    _make(settings)
    assert demo_login_prefill(settings) is None
    assert not _prefilled(await _page(settings))


@pytest.mark.parametrize("state", ["UP", "ZY", ""])
async def test_a_user_outside_the_demo_state_is_never_prefilled(tmp_path, state, caplog):
    settings = _settings(tmp_path)
    _make(settings, state=state or None)
    assert demo_login_prefill(settings) is None
    assert not _prefilled(await _page(settings))
    with caplog.at_level(logging.WARNING):
        log_demo_login_status(settings)
    assert "refused" in caplog.text and "not a demo" in caplog.text
    assert DEMO_PASSWORD not in caplog.text


async def test_an_inactive_demo_user_is_not_prefilled(tmp_path):
    import sqlalchemy as sa

    from asha_shahayak.db.engine import session_scope
    from asha_shahayak.db.models import User

    settings = _settings(tmp_path)
    _make(settings)
    with session_scope(settings) as db:
        db.execute(sa.update(User).values(is_active=False))
    assert demo_login_prefill(settings) is None


async def test_the_prefilled_form_still_needs_the_real_password_and_cookie_flow(tmp_path):
    settings = _settings(tmp_path)
    _make(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            wrong = await c.post("/dashboard/login", data={"username": "demo-moic", "password": "nope"})
            assert wrong.status_code == 401 and "dashboard_session" not in wrong.headers.get("set-cookie", "")
            blank = await c.post("/dashboard/login", data={})
            assert blank.status_code == 401
            ok = await c.post(
                "/dashboard/login", data={"username": "demo-moic", "password": DEMO_PASSWORD + "-long"}
            )
            assert ok.status_code == 303 and "httponly" in ok.headers["set-cookie"].lower()
    finally:
        app.dependency_overrides.clear()


async def test_the_password_appears_only_as_the_form_field_value(tmp_path):
    settings = _settings(tmp_path)
    _make(settings)
    page = await _page(settings)
    assert page.text.count(DEMO_PASSWORD) == 1
    assert DEMO_PASSWORD not in "".join(page.headers.values())


def test_startup_logs_a_clear_warning_when_active(tmp_path, caplog):
    settings = _settings(tmp_path)
    _make(settings)
    with caplog.at_level(logging.WARNING):
        log_demo_login_status(settings)
    assert "DEMO LOGIN PREFILL IS ACTIVE" in caplog.text and DEMO_PASSWORD not in caplog.text


def test_no_log_noise_when_not_requested(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        log_demo_login_status(make_settings(tmp_path))
    assert caplog.text == ""


async def test_the_sign_in_page_without_demo_mode_has_no_prefill_and_has_no_setup_banner(tmp_path):
    settings = make_settings(tmp_path, auth_secret_key="")
    page = await _page(settings)
    assert 'value="' not in page.text.split("<form")[1].split("</form>")[0].replace('value="submit"', "")
    assert "run_demo.sh" not in page.text
