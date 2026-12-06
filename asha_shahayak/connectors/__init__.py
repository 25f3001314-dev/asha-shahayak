"""Connectors: the only way payment information enters the platform.

`get_connector` is the single factory. There is deliberately no live implementation:
requesting one fails with LiveModeUnavailable, which is the correct answer until an
official integration (with credentials and a specification from the system's owner)
exists and has been written and reviewed.
"""

from ..db.enums import SourceMode
from .base import (
    Connector,
    ConnectorError,
    HealthReport,
    InvalidFile,
    LiveModeUnavailable,
    NotSupported,
    PaymentStatusRecord,
)
from .file_import import FilePaymentStatusConnector
from .mock import MockPaymentConnector


def get_connector(mode: SourceMode | str, **options) -> Connector:
    mode = SourceMode(mode)
    if mode is SourceMode.MOCK:
        return MockPaymentConnector(**options)
    if mode is SourceMode.FILE_IMPORT:
        return FilePaymentStatusConnector(**options)
    raise LiveModeUnavailable(
        "live mode needs an officially approved integration, and none is implemented. "
        "Use file import with an export from the authorised system."
    )


__all__ = [
    "Connector",
    "ConnectorError",
    "FilePaymentStatusConnector",
    "HealthReport",
    "InvalidFile",
    "LiveModeUnavailable",
    "MockPaymentConnector",
    "NotSupported",
    "PaymentStatusRecord",
    "get_connector",
]
