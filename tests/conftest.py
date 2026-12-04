"""Shared fixtures for the platform (auth, RBAC, database) tests.

Database fixtures run on SQLite always and on PostgreSQL when ASHA_TEST_DATABASE_URL points
at a server (each test gets its own schema there, dropped afterwards). CI provides one; so
does a local `docker run postgres`.
"""

import os
import uuid

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.orm import Session

from asha_shahayak.api import app
from asha_shahayak.auth.service import AuthService
from asha_shahayak.config import Settings, get_settings
from asha_shahayak.db.engine import dispose_engines, get_engine, session_scope
from asha_shahayak.db.enums import Role

# Strong enough for the 32-character minimum, and obviously not a real secret.
TEST_AUTH_KEY = "test-only-signing-key-0123456789abcdef"
TEST_PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def _release_database_connections():
    yield
    dispose_engines()


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        database_path=str(tmp_path / "platform.sqlite3"),
        auth_secret_key=TEST_AUTH_KEY,
        session_salt="test-session-salt",
        officer_token="test-officer-token",
        api_key="test-api-key",
        cookie_secure=False,  # tests speak plain http
        password_scrypt_n=2**10,  # fast hashing; production default is 2**15
        retention_interval_hours=0,
        _env_file=None,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def make_user(settings):
    def create(role: Role | str = Role.BCPM, username: str | None = None, **fields):
        username = username or f"user-{uuid.uuid4().hex[:8]}"
        with session_scope(settings) as db:
            AuthService(db, settings).create_user(
                username=username, password=TEST_PASSWORD, role=role, **fields
            )
        return username

    return create


@pytest.fixture
async def client(settings):
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def bearer(client):
    """`await bearer(username)` signs in over the real API and returns the auth header."""

    async def sign_in(username: str, password: str = TEST_PASSWORD) -> dict:
        response = await client.post(
            "/api/v1/auth/login", json={"username": username, "password": password}
        )
        assert response.status_code == 200, response.text
        return {"authorization": f"Bearer {response.json()['access_token']}"}

    return sign_in


# --- Database fixtures (SQLite and, when available, PostgreSQL) -------------------------
POSTGRES_URL = os.environ.get("ASHA_TEST_DATABASE_URL", "")


@pytest.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
)
def db_settings(request, tmp_path):
    if request.param == "sqlite":
        yield make_settings(tmp_path)
        return
    if not POSTGRES_URL:
        pytest.skip("set ASHA_TEST_DATABASE_URL to run PostgreSQL tests")
    schema = f"t_{uuid.uuid4().hex[:12]}"
    admin = sa.create_engine(POSTGRES_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    separator = "&" if "?" in POSTGRES_URL else "?"
    url = f"{POSTGRES_URL}{separator}options=-csearch_path%3D{schema}"
    try:
        yield make_settings(tmp_path, database_url=url)
    finally:
        dispose_engines()
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def db(db_settings) -> Session:
    """A migrated database session (the real Alembic migrations, not create_all)."""
    from asha_shahayak.db.engine import ensure_schema

    ensure_schema(db_settings)
    session = Session(get_engine(db_settings))
    try:
        yield session
    finally:
        session.close()
