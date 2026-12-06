"""Three sample ASHAs, each with her own separate payment record (dummy phone numbers)."""

from pathlib import Path

from .config import Settings
from .registry import AshaRegistry
from .status import StatusStore

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "data" / "sample_upload"


def load_samples(settings: Settings) -> int:
    """Replace the working data with the 3 sample ASHAs. Returns the payment row count."""
    registry = (SAMPLE_DIR / "registry.csv").read_bytes()
    status = (SAMPLE_DIR / "status.csv").read_bytes()
    AshaRegistry(settings.database_path, settings.session_salt).import_csv(registry, replace=True)
    return StatusStore(settings.database_path).import_csv(status, replace=True)
