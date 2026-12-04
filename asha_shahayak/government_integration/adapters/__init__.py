"""UP adapters: mock and file-import modes work; live modes report their honest status."""

from ...db.enums import SourceMode
from ..core.connector_registry import ConnectorRegistry
from .asha_incentive_app import AshaIncentiveAppFileConnector, AshaIncentiveAppMockConnector
from .bank_response import BankResponseFileConnector, BankResponseMockConnector
from .base import LIVE_STATUS, MOCK_NOTICE, SyncBatch, UpAdapter, live_connector_unavailable
from .bcpm_mis import BcpmMisFileConnector, BcpmMisMockConnector

FILE_ADAPTERS = {
    "asha_incentive_app": AshaIncentiveAppFileConnector,
    "bcpm_mis": BcpmMisFileConnector,
    "bank_response": BankResponseFileConnector,
}
MOCK_ADAPTERS = {
    "asha_incentive_app": AshaIncentiveAppMockConnector,
    "bcpm_mis": BcpmMisMockConnector,
    "bank_response": BankResponseMockConnector,
}
SYSTEM_NAMES = {
    "asha_incentive_app": "UP ASHA Incentive Application",
    "bcpm_mis": "BCPM MIS",
    "bank_response": "Bank payment response",
}


def get_adapter(system: str, mode: SourceMode | str, **options) -> UpAdapter:
    """The one factory. LIVE always raises: no live adapter exists, and the message says why."""
    mode = SourceMode(mode)
    if system not in SYSTEM_NAMES:
        raise KeyError(f"unknown system {system}")
    if mode is SourceMode.MOCK:
        return MOCK_ADAPTERS[system](**options)
    if mode is SourceMode.FILE_IMPORT:
        return FILE_ADAPTERS[system](**options)
    raise live_connector_unavailable(system)


def build_registry(state_code: str = "UP") -> ConnectorRegistry:
    """Mock adapters can be built without input, so they are registered. File adapters need
    a file and are constructed by the import path."""
    registry = ConnectorRegistry()
    for system, cls in MOCK_ADAPTERS.items():
        registry.register(state_code, f"{system}_mock", cls)
    return registry


def seed_connector_rows(service, state_code: str | None = None) -> list:
    """Create the connector rows (idempotent): live rows at their honest pending status, plus a
    file-import row and a mock row per system."""
    from ...db.enums import ConnectorStatus

    existing = {c.connector_code for c in service.list()}
    created = []
    for system, name in SYSTEM_NAMES.items():
        wanted = (
            (system, SourceMode.LIVE, LIVE_STATUS[system][0]),
            (f"{system}_file", SourceMode.FILE_IMPORT, ConnectorStatus.NOT_CONFIGURED),
            (f"{system}_mock", SourceMode.MOCK, ConnectorStatus.NOT_CONFIGURED),
        )
        for code, mode, status in wanted:
            if code not in existing:
                created.append(service.create(code, name, mode, state_code=state_code, initial_status=status))
    return created


__all__ = [
    "AshaIncentiveAppFileConnector", "AshaIncentiveAppMockConnector", "BankResponseFileConnector",
    "BankResponseMockConnector", "BcpmMisFileConnector", "BcpmMisMockConnector", "FILE_ADAPTERS",
    "LIVE_STATUS", "MOCK_ADAPTERS", "MOCK_NOTICE", "SYSTEM_NAMES", "SyncBatch", "UpAdapter",
    "build_registry", "get_adapter", "live_connector_unavailable", "seed_connector_rows",
]
