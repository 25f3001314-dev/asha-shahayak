"""Engine, session and migration helpers for the platform database.

The platform tables (users, sessions, audit, payment domain) live in the database named
by ASHA_DATABASE_URL, or, when that is empty, in the same SQLite file the chatbot already
uses (ASHA_DATABASE_PATH). That keeps every existing deployment working unchanged.
"""

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ..config import Settings

logger = logging.getLogger(__name__)

_engines: dict[str, Engine] = {}
_factories: dict[str, sessionmaker] = {}
_migrated: set[str] = set()
_lock = threading.RLock()


def resolve_database_url(settings: Settings) -> str:
    """Return the SQLAlchemy URL for the platform database."""
    configured = settings.database_url.get_secret_value().strip()
    if configured:
        # Managed hosts hand out postgres:// or postgresql://; use the psycopg 3 driver.
        for prefix in ("postgres://", "postgresql://"):
            if configured.startswith(prefix):
                return "postgresql+psycopg://" + configured.removeprefix(prefix)
        return configured
    if settings.database_path == ":memory:":
        return "sqlite+pysqlite:///:memory:"
    path = Path(settings.database_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+pysqlite:///{path}"


def _set_sqlite_pragmas(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    # Foreign keys are off by default in SQLite. No journal_mode change on purpose: the
    # chatbot's own connections share this file and operators may back it up by copying.
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def _build_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        kwargs: dict = {}
        if ":memory:" in url:
            kwargs.update(poolclass=StaticPool, connect_args={"check_same_thread": False})
        engine = sa.create_engine(url, **kwargs)
        event.listen(engine, "connect", _set_sqlite_pragmas)
        return engine
    return sa.create_engine(url, pool_pre_ping=True)


def get_engine(settings: Settings) -> Engine:
    url = resolve_database_url(settings)
    with _lock:
        engine = _engines.get(url)
        if engine is None:
            engine = _build_engine(url)
            _engines[url] = engine
            _factories[url] = sessionmaker(engine, expire_on_commit=False)
        return engine


def run_migrations(settings: Settings, revision: str = "head") -> None:
    """Apply Alembic migrations up to `revision` against the platform database."""
    from alembic import command

    from ..migrations import alembic_config

    command.upgrade(alembic_config(settings), revision)


def ensure_schema(settings: Settings) -> None:
    """Migrate once per process per database, unless ASHA_AUTO_MIGRATE is off.

    Multi-replica PostgreSQL deployments should set ASHA_AUTO_MIGRATE=false and run
    `python -m asha_shahayak.cli migrate` as a release step instead.
    """
    if not settings.auto_migrate:
        return
    url = resolve_database_url(settings)
    with _lock:
        if url in _migrated:
            return
        run_migrations(settings)
        _migrated.add(url)


@contextmanager
def session_scope(settings: Settings) -> Iterator[Session]:
    """A transaction: commits when the block ends normally, rolls back on an error."""
    ensure_schema(settings)
    get_engine(settings)
    factory = _factories[resolve_database_url(settings)]
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def dispose_engines() -> None:
    """Close every pooled connection. Used by tests and on shutdown."""
    with _lock:
        for engine in _engines.values():
            engine.dispose()
        _engines.clear()
        _factories.clear()
        _migrated.clear()
