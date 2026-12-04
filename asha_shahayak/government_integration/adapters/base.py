"""Shared parts of the UP adapters.

Each adapter exists in two working modes, MOCK (synthetic, never authoritative) and
FILE_IMPORT (a file an authorised person provides, in THIS PLATFORM'S OWN TEMPLATE, which is
not an official government format). The third mode, LIVE, is reported honestly: until a
specification and written authorisation exist the status is DOCUMENTATION_PENDING and no
adapter contacts anything.
"""

import hashlib
from dataclasses import dataclass, field
from typing import Any, ClassVar

from ...connectors.base import Connector, HealthReport, LiveModeUnavailable
from ...db.enums import ConnectorStatus, SourceMode
from ..tracking.event_store import ObservedEvent

MOCK_NOTICE = "SYNTHETIC DEMONSTRATION DATA - NOT A REAL RECORD"

#: Honest status of each UP system's live connection, with the reason.
LIVE_STATUS: dict[str, tuple[ConnectorStatus, str]] = {
    "asha_incentive_app": (
        ConnectorStatus.DOCUMENTATION_PENDING,
        "No public API specification for the UP ASHA Incentive Application is documented.",
    ),
    "bcpm_mis": (
        ConnectorStatus.DOCUMENTATION_PENDING,
        "No documented API for the BCPM MIS is available to this project.",
    ),
    "bank_response": (
        ConnectorStatus.AUTHORIZATION_PENDING,
        "A bank or PFMS payment response feed needs written authorisation and a specification "
        "from the system owner.",
    ),
}


@dataclass(frozen=True)
class SyncBatch:
    """What one synchronisation returned. `next_cursor` is opaque to everyone but the adapter."""

    events: list[ObservedEvent]
    next_cursor: str | None
    source_description: str = ""
    synthetic: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


class UpAdapter(Connector):
    """Common behaviour. Subclasses set `name`, `mode`, `system` and implement `_events`."""

    system: ClassVar[str]

    def authenticate(self) -> None:
        """Mock and file modes have no session. Nothing to do, and nothing is contacted."""

    def live_status(self) -> tuple[ConnectorStatus, str]:
        return LIVE_STATUS[self.system]

    def get_last_sync_status(self, **options: Any) -> Any:
        status, reason = self.live_status()
        return {"live_status": status.value, "reason": reason, "mode": self.mode.value}

    def _events(self, cursor: str | None) -> tuple[list[ObservedEvent], str | None]:
        raise NotImplementedError

    def synchronize(self, *, cursor: str | None = None, **options: Any) -> SyncBatch:
        events, next_cursor = self._events(cursor)
        return SyncBatch(
            events=events, next_cursor=next_cursor,
            source_description=MOCK_NOTICE if self.mode is SourceMode.MOCK else getattr(self, "filename", ""),
            synthetic=self.mode is SourceMode.MOCK,
        )


def live_connector_unavailable(system: str) -> LiveModeUnavailable:
    status, reason = LIVE_STATUS[system]
    return LiveModeUnavailable(f"{system} live mode is {status.value}: {reason}")


def checksum(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
