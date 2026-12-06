"""Authentication, sessions and role-based access control."""

from datetime import datetime, timedelta, timezone

import jwt
import pytest
import sqlalchemy as sa

from asha_shahayak.auth.passwords import (
    hash_password,
    needs_rehash,
    validate_new_password,
    verify_password,
)
from asha_shahayak.auth.permissions import (
    LEGACY_OFFICER_PERMISSIONS,
    ROLE_PERMISSIONS,
    Permission,
    permissions_for,
)
from asha_shahayak.auth.service import AuthService, InvalidCredentials
from asha_shahayak.auth.tokens import (
    AuthNotConfigured,
    TokenInvalid,
    decode_access_token,
    issue_access_token,
)
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import AuditOutcome, Role
from asha_shahayak.db.models import AuditEvent, AuthSession, User

from .conftest import TEST_PASSWORD, make_settings

FAST = dict(n=2**10, r=8, p=1)


# --- passwords -------------------------------------------------------------------------
def test_password_hash_verifies_and_is_salted():
    first, second = hash_password("a long enough password", **FAST), hash_password(
        "a long enough password", **FAST
    )
    assert first != second  # random salt
    assert first.startswith("scrypt$1024$8$1$")
    assert "a long enough password" not in first
    assert verify_password("a long enough password", first)
    assert not verify_password("a different password", first)


@pytest.mark.parametrize("stored", ["", "plaintext", "md5$abc$def", "scrypt$x$8$1$aa$bb", "scrypt$1024$8$1$!!$!!"])
def test_malformed_stored_hashes_never_verify(stored):
    assert verify_password("anything", stored) is False


def test_oversized_password_is_refused_without_hashing():
    stored = hash_password("a long enough password", **FAST)
    assert verify_password("x" * 100_000, stored) is False


def test_cost_upgrade_is_detected():
    stored = hash_password("a long enough password", **FAST)
    assert needs_rehash(stored, n=2**15, r=8, p=3)
    assert not needs_rehash(stored, **FAST)


def test_password_policy_checks_length_not_composition():
    validate_new_password("all lowercase words work", username="someone", min_length=12)
    with pytest.raises(ValueError, match="at least 12"):
        validate_new_password("short", username="someone", min_length=12)
    with pytest.raises(ValueError, match="username"):
        validate_new_password("Operator-Account", username="operator-account", min_length=12)


# --- tokens ----------------------------------------------------------------------------
def test_access_token_roundtrip_and_wrong_key(settings, tmp_path):
    import uuid

    token = issue_access_token(
        settings, user_id=uuid.uuid4(), session_id=uuid.uuid4(), role="bcpm", ttl_seconds=60
    )
    assert decode_access_token(settings, token)["typ"] == "access"
    other_key = make_settings(tmp_path, auth_secret_key="z" * 40)
    with pytest.raises(TokenInvalid):  # signed with a different key: not ours
        decode_access_token(other_key, token)


def test_expired_token_is_rejected(settings):
    import uuid

    past = datetime.now(timezone.utc) - timedelta(hours=2)
    token = issue_access_token(
        settings, user_id=uuid.uuid4(), session_id=uuid.uuid4(), role="bcpm", ttl_seconds=60, now=past
    )
    with pytest.raises(TokenInvalid):
        decode_access_token(settings, token)


def test_unsigned_alg_none_token_is_rejected(settings):
    import uuid

    now = int(datetime.now(timezone.utc).timestamp())
    forged = jwt.encode(
        {"iss": settings.auth_issuer, "sub": str(uuid.uuid4()), "sid": str(uuid.uuid4()),
         "typ": "access", "iat": now, "exp": now + 600},
        key=None,
        algorithm="none",
    )
    with pytest.raises(TokenInvalid):
        decode_access_token(settings, forged)


def test_no_signing_key_means_authentication_is_off(tmp_path):
    unconfigured = make_settings(tmp_path, auth_secret_key="short")
    with pytest.raises(AuthNotConfigured):
        decode_access_token(unconfigured, "whatever")


# --- login over HTTP ---------------------------------------------------------------------
async def test_login_me_and_logout_roundtrip(client, make_user, bearer):
    username = make_user(Role.BCPM)
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD}
    )
    body = response.json()
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert body["token_type"] == "bearer" and body["refresh_token"] and body["expires_in"] == 900
    assert "password" not in response.text and "scrypt$" not in response.text

    headers = {"authorization": f"Bearer {body['access_token']}"}
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["role"] == "bcpm"
    assert "dashboard:upload" in me.json()["permissions"]

    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 204
    # Logging out kills the access token at once, not when it eventually expires.
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_wrong_password_and_unknown_user_look_identical(client, make_user):
    username = make_user(Role.BCPM)
    wrong = await client.post("/api/v1/auth/login", json={"username": username, "password": "not the password"})
    unknown = await client.post("/api/v1/auth/login", json={"username": "nobody-here", "password": "not the password"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"authorization": "Bearer not-a-token"},
        {"authorization": "Basic dXNlcjpwYXNz"},
        {"authorization": "Bearer "},
    ],
)
async def test_protected_route_rejects_missing_or_bad_credentials(client, headers):
    response = await client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_login_is_unavailable_without_a_signing_key(tmp_path, make_user):
    from httpx import ASGITransport, AsyncClient

    from asha_shahayak.api import app
    from asha_shahayak.config import get_settings

    off = make_settings(tmp_path, auth_secret_key="")
    app.dependency_overrides[get_settings] = lambda: off
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            response = await c.post("/api/v1/auth/login", json={"username": "x", "password": "y"})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 503


async def test_deactivating_a_user_ends_their_sessions_immediately(client, make_user, bearer):
    admin = make_user(Role.ADMIN)
    victim = make_user(Role.BCPM)
    victim_headers = await bearer(victim)
    admin_headers = await bearer(admin)
    users = (await client.get("/api/v1/admin/users", headers=admin_headers)).json()
    victim_id = next(u["id"] for u in users if u["username"] == victim)

    response = await client.patch(
        f"/api/v1/admin/users/{victim_id}", json={"is_active": False}, headers=admin_headers
    )
    assert response.status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=victim_headers)).status_code == 401
    relogin = await client.post("/api/v1/auth/login", json={"username": victim, "password": TEST_PASSWORD})
    assert relogin.status_code == 401


async def test_role_is_read_from_the_database_not_the_token(client, settings, make_user, bearer):
    username = make_user(Role.BCPM)
    headers = await bearer(username)
    with session_scope(settings) as db:
        db.execute(sa.update(User).where(User.username == username).values(role="anm"))
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.json()["role"] == "anm"
    assert "dashboard:upload" not in me.json()["permissions"]  # demoted at once


# --- lockout, rotation, replay --------------------------------------------------------------
def test_repeated_failures_lock_the_account_until_the_window_passes(settings, make_user):
    username = make_user(Role.BCPM)
    start = datetime.now(timezone.utc)
    with session_scope(settings) as db:
        service = AuthService(db, settings, clock=lambda: start)
        for _ in range(settings.login_max_failed_attempts):
            with pytest.raises(InvalidCredentials):
                service.authenticate(username, "wrong password here")
        # Locked: even the right password is refused now.
        with pytest.raises(InvalidCredentials):
            service.authenticate(username, TEST_PASSWORD)
    later = start + timedelta(seconds=settings.login_lockout_seconds + 1)
    with session_scope(settings) as db:
        assert AuthService(db, settings, clock=lambda: later).authenticate(username, TEST_PASSWORD)


def test_a_successful_login_resets_the_failure_counter(settings, make_user):
    username = make_user(Role.BCPM)
    with session_scope(settings) as db:
        service = AuthService(db, settings)
        for _ in range(settings.login_max_failed_attempts - 1):
            with pytest.raises(InvalidCredentials):
                service.authenticate(username, "wrong password here")
        service.authenticate(username, TEST_PASSWORD)
        assert db.scalar(sa.select(User.failed_login_count).where(User.username == username)) == 0


def test_refresh_rotates_and_a_replayed_old_token_revokes_the_session(settings, make_user):
    username = make_user(Role.BCPM)
    with session_scope(settings) as db:
        service = AuthService(db, settings)
        first = service.login(username, TEST_PASSWORD)
        second = service.refresh(first.refresh_token)
        assert second.refresh_token != first.refresh_token
        assert service.principal_from_access_token(second.access_token).username == username

        with pytest.raises(TokenInvalid):  # the rotated-out token comes back
            service.refresh(first.refresh_token)
        # ...so the whole session is dead, including the newest tokens.
        with pytest.raises(TokenInvalid):
            service.principal_from_access_token(second.access_token)
        with pytest.raises(TokenInvalid):
            service.refresh(second.refresh_token)
        reason = db.scalar(sa.select(AuthSession.revoked_reason).where(AuthSession.id == first.session_id))
        assert reason == "refresh_token_reuse"


def test_refresh_token_is_stored_only_as_a_hash(settings, make_user):
    username = make_user(Role.BCPM)
    with session_scope(settings) as db:
        pair = AuthService(db, settings).login(username, TEST_PASSWORD)
        stored = db.scalar(sa.select(AuthSession.refresh_token_hash).where(AuthSession.id == pair.session_id))
    assert stored and stored != pair.refresh_token and len(stored) == 64


def test_expired_session_cannot_refresh(settings, make_user):
    username = make_user(Role.BCPM)
    with session_scope(settings) as db:
        pair = AuthService(db, settings).login(username, TEST_PASSWORD)
        later = datetime.now(timezone.utc) + timedelta(seconds=settings.refresh_token_ttl_seconds + 5)
        with pytest.raises(TokenInvalid):
            AuthService(db, settings, clock=lambda: later).refresh(pair.refresh_token)


# --- audit ---------------------------------------------------------------------------------
def test_login_outcomes_are_audited_without_secrets(settings, make_user):
    username = make_user(Role.BCPM)
    with session_scope(settings) as db:
        service = AuthService(db, settings)
        with pytest.raises(InvalidCredentials):
            service.authenticate(username, "hunter2-wrong-password")
        service.login(username, TEST_PASSWORD)
        events = list(db.scalars(sa.select(AuditEvent).where(AuditEvent.action == "auth.login")))
    assert {e.outcome for e in events} == {AuditOutcome.DENIED.value, AuditOutcome.SUCCESS.value}
    dump = " ".join(str(e.detail) + str(e.actor_label) for e in events)
    assert "hunter2" not in dump and TEST_PASSWORD not in dump


# --- RBAC matrix --------------------------------------------------------------------------
EXPECTED = {
    Role.ASHA: {
        Permission.AUTH_SELF, Permission.CHAT_USE, Permission.WORKER_PAYMENTS_VIEW,
        Permission.WORKER_GRIEVANCE_RAISE, Permission.CLAIMS_RECORD,
    },
    Role.ANM: {Permission.AUTH_SELF, Permission.TRACKING_ANM, Permission.CLAIMS_VERIFY},
    Role.MOIC: {
        Permission.AUTH_SELF, Permission.DASHBOARD_VIEW, Permission.DASHBOARD_UPLOAD,
        Permission.DASHBOARD_REGISTRY_RESET, Permission.DASHBOARD_REVIEW_COMPLAINTS,
        Permission.TRACKING_MOIC, Permission.CLAIMS_APPROVE, Permission.STATUS_DECIDE,
    },
    Role.BAM: {
        Permission.AUTH_SELF, Permission.PAYMENTS_IMPORT, Permission.PAYMENTS_ATTEST,
        Permission.LEDGER_READ, Permission.RECONCILE_VIEW, Permission.RECONCILE_RUN,
        Permission.RECONCILE_RESOLVE, Permission.TRACKING_BAM, Permission.CLAIMS_PROCESS,
        Permission.STATUS_FUND,
    },
    Role.DISTRICT_OFFICER: {
        Permission.AUTH_SELF, Permission.LEDGER_READ, Permission.RECONCILE_VIEW, Permission.TRACKING_REGION,
    },
    Role.STATE_OFFICER: {
        Permission.AUTH_SELF, Permission.INTEGRATION_VIEW, Permission.LEDGER_READ,
        Permission.RECONCILE_VIEW, Permission.TRACKING_REGION,
    },
}


def test_every_role_has_an_explicit_permission_set():
    assert set(ROLE_PERMISSIONS) == set(Role)
    for role, expected in EXPECTED.items():
        assert set(ROLE_PERMISSIONS[role]) == expected, role


def test_only_admin_manages_users_and_block_officer_cannot():
    assert Permission.USERS_MANAGE in ROLE_PERMISSIONS[Role.ADMIN]
    assert all(
        Permission.USERS_MANAGE not in perms for role, perms in ROLE_PERMISSIONS.items() if role is not Role.ADMIN
    )
    assert Permission.CHAT_ANY_WORKER not in ROLE_PERMISSIONS[Role.ASHA]
    assert Permission.DASHBOARD_VIEW not in ROLE_PERMISSIONS[Role.ASHA]
    assert LEGACY_OFFICER_PERMISSIONS <= ROLE_PERMISSIONS[Role.BCPM]
    assert Permission.USERS_MANAGE not in LEGACY_OFFICER_PERMISSIONS


def test_unknown_role_has_no_permissions():
    assert permissions_for("superuser") == frozenset()


@pytest.mark.parametrize("role", [Role.ASHA, Role.ANM, Role.BCPM, Role.MOIC, Role.BAM])
async def test_non_admin_cannot_manage_users_and_the_denial_is_audited(client, settings, make_user, bearer, role):
    extra = {"asha_id": "ASHA-1"} if role is Role.ASHA else {}
    username = make_user(role, **extra)
    headers = await bearer(username)
    response = await client.post(
        "/api/v1/admin/users",
        json={"username": "new-person", "password": TEST_PASSWORD, "role": "anm"},
        headers=headers,
    )
    assert response.status_code == 403
    with session_scope(settings) as db:
        denied = db.scalar(
            sa.select(sa.func.count()).select_from(AuditEvent).where(AuditEvent.action == "authz.denied")
        )
    assert denied == 1


async def test_admin_can_create_list_and_cannot_deactivate_self(client, make_user, bearer):
    admin = make_user(Role.ADMIN, username="the-admin")
    headers = await bearer(admin)
    created = await client.post(
        "/api/v1/admin/users",
        json={"username": "Block.Officer", "password": TEST_PASSWORD, "role": "bcpm",
              "state_code": "up", "block_code": "b-7"},
        headers=headers,
    )
    assert created.status_code == 201
    body = created.json()
    assert body["username"] == "block.officer" and body["state_code"] == "UP" and body["block_code"] == "B-7"
    assert "password" not in created.text and "scrypt" not in created.text

    again = await client.post(
        "/api/v1/admin/users",
        json={"username": "block.officer", "password": TEST_PASSWORD, "role": "bcpm"}, headers=headers,
    )
    assert again.status_code == 409
    weak = await client.post(
        "/api/v1/admin/users", json={"username": "someone-else", "password": "short", "role": "bcpm"}, headers=headers
    )
    assert weak.status_code == 422
    no_id = await client.post(
        "/api/v1/admin/users",
        json={"username": "asha-no-id", "password": TEST_PASSWORD, "role": "asha"}, headers=headers,
    )
    assert no_id.status_code == 422

    listing = (await client.get("/api/v1/admin/users", headers=headers)).json()
    me_id = next(u["id"] for u in listing if u["username"] == "the-admin")
    assert {u["username"] for u in listing} == {"the-admin", "block.officer"}
    own = await client.patch(f"/api/v1/admin/users/{me_id}", json={"is_active": False}, headers=headers)
    assert own.status_code == 409


def test_bootstrap_admin_only_when_no_users_exist(settings):
    with session_scope(settings) as db:
        service = AuthService(db, settings)
        assert service.bootstrap_admin("first-admin", TEST_PASSWORD) is True
        assert service.bootstrap_admin("second-admin", TEST_PASSWORD) is False
        assert db.scalar(sa.select(sa.func.count()).select_from(User)) == 1
