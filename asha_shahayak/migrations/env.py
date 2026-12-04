from logging.config import fileConfig

import sqlalchemy as sa
from alembic import context

from asha_shahayak.config import get_settings
from asha_shahayak.db import models  # noqa: F401  (registers every table on the metadata)
from asha_shahayak.db.base import Base, UTCDateTime
from asha_shahayak.db.engine import resolve_database_url

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# One fixed key so concurrent migrators on PostgreSQL queue up instead of racing.
_PG_MIGRATION_LOCK = 727274001


def _database_url() -> str:
    return config.attributes.get("sqlalchemy_url") or resolve_database_url(get_settings())


def render_item(type_, obj, autogen_context):
    """Keep application classes out of migration files (they must stay frozen)."""
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def _configure(**kwargs) -> None:
    context.configure(
        target_metadata=target_metadata,
        compare_type=True,
        render_item=render_item,
        **kwargs,
    )


def run_migrations_offline() -> None:
    """Emit SQL without a database connection: `alembic upgrade head --sql`."""
    _configure(
        url=_database_url(),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_on(connection: sa.Connection) -> None:
    _configure(
        connection=connection,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        if connection.dialect.name == "postgresql":
            connection.execute(sa.text(f"SELECT pg_advisory_xact_lock({_PG_MIGRATION_LOCK})"))
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run_on(connection)
        return
    engine = sa.create_engine(_database_url(), poolclass=sa.pool.NullPool)
    try:
        with engine.connect() as connection:
            _run_on(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
