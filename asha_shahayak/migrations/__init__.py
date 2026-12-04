"""Alembic migrations for the platform database.

Run them with `python -m asha_shahayak.cli migrate` (or `alembic upgrade head` from the
repository root). The application also migrates on first use unless ASHA_AUTO_MIGRATE is
false, which is what multi-replica PostgreSQL deployments should set.
"""

from pathlib import Path

from alembic.config import Config

from ..config import Settings
from ..db.engine import resolve_database_url


def alembic_config(settings: Settings) -> Config:
    config = Config()  # no .ini: nothing here reconfigures the application's logging
    config.set_main_option("script_location", str(Path(__file__).parent))
    config.attributes["sqlalchemy_url"] = resolve_database_url(settings)
    return config
