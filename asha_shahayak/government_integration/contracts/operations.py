"""The common connector interface and its result type.

Every operation of the V3 interface exists on `connectors.base.Connector`. A connector
supports an operation only by overriding it. `execute_operation` is the one way the layer
calls an operation: an operation that is not overridden, or that raises NotSupported,
becomes a NOT_SUPPORTED result. It is never turned into an empty or successful one.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ...connectors.base import Connector, ConnectorError, NotSupported

REQUIRED_OPERATIONS: tuple[str, ...] = (
    "health_check",
    "authenticate",
    "fetch_workers",
    "fetch_activities",
    "fetch_claims",
    "fetch_approvals",
    "fetch_payment_batches",
    "fetch_payment_status",
    "fetch_payment_responses",
    "fetch_facility_mappings",
    "validate_incoming_data",
    "normalize_response",
    "synchronize",
    "get_last_sync_status",
)


class ResultStatus(StrEnum):
    OK = "ok"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    FAILED = "failed"


@dataclass(frozen=True)
class OperationResult:
    status: ResultStatus
    operation: str
    connector: str
    data: Any = None
    message: str = ""
    error_code: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status is ResultStatus.OK

    @property
    def supported(self) -> bool:
        return self.status is not ResultStatus.NOT_SUPPORTED


def missing_operations(connector: type[Connector] | Connector) -> list[str]:
    """Required operations the connector class does not define at all (a compliance gap)."""
    return [op for op in REQUIRED_OPERATIONS if not callable(getattr(connector, op, None))]


def supported_operations(connector: type[Connector] | Connector) -> frozenset[str]:
    """Operations the connector really implements (overrides the base default)."""
    cls = connector if isinstance(connector, type) else type(connector)
    return frozenset(
        op
        for op in REQUIRED_OPERATIONS
        if getattr(cls, op, None) is not None
        and getattr(cls, op) is not getattr(Connector, op, None)
    )


def execute_operation(connector: Connector, operation: str, **options: Any) -> OperationResult:
    """Run one required operation and wrap the outcome. Lists are materialised."""
    name = getattr(connector, "name", type(connector).__name__)
    if operation not in REQUIRED_OPERATIONS:
        raise ValueError(f"unknown operation: {operation}")
    if operation not in supported_operations(connector):
        return OperationResult(
            ResultStatus.NOT_SUPPORTED, operation, name,
            message=f"{name} does not implement {operation}", error_code=NotSupported.code,
        )
    try:
        data = getattr(connector, operation)(**options)
        if not isinstance(data, (str, bytes, dict, list, tuple)) and hasattr(data, "__iter__"):
            data = list(data)
    except NotSupported as exc:
        return OperationResult(
            ResultStatus.NOT_SUPPORTED, operation, name, message=str(exc), error_code=exc.code
        )
    except ConnectorError as exc:
        return OperationResult(
            ResultStatus.FAILED, operation, name, message=str(exc), error_code=exc.code
        )
    return OperationResult(ResultStatus.OK, operation, name, data=data)
