"""Registry of connector classes keyed by (state_code, connector_code).

Registration checks the interface (all required operations present, a name, a mode), so
a connector that does not comply never gets in. Creating a LIVE connector also checks
its status: a connector that may not contact the outside cannot be created.
"""

from typing import Callable

from ...connectors.base import Connector
from ...db.enums import ConnectorStatus, SourceMode
from ..contracts.operations import missing_operations
from ..status import StatusError, may_contact_external


class RegistryError(Exception):
    pass


class ConnectorRegistry:
    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], Callable[[], Connector]] = {}
        self._classes: dict[tuple[str, str], type[Connector]] = {}

    @staticmethod
    def _key(state_code: str, connector_code: str) -> tuple[str, str]:
        return state_code.strip().upper(), connector_code.strip().lower()

    def register(
        self,
        state_code: str,
        connector_code: str,
        connector_cls: type[Connector],
        factory: Callable[[], Connector] | None = None,
    ) -> None:
        key = self._key(state_code, connector_code)
        if key in self._entries:
            raise RegistryError(f"{key[1]} is already registered for {key[0]}")
        if not (isinstance(connector_cls, type) and issubclass(connector_cls, Connector)):
            raise RegistryError("a connector must subclass Connector")
        gaps = missing_operations(connector_cls)
        if gaps:
            raise RegistryError(f"connector does not implement: {', '.join(gaps)}")
        if not getattr(connector_cls, "name", None) or not isinstance(
            getattr(connector_cls, "mode", None), SourceMode
        ):
            raise RegistryError("a connector needs a name and a mode")
        if getattr(connector_cls, "__abstractmethods__", None):
            raise RegistryError("connector class is abstract")
        self._entries[key] = factory or connector_cls
        self._classes[key] = connector_cls

    def is_registered(self, state_code: str, connector_code: str) -> bool:
        return self._key(state_code, connector_code) in self._entries

    def connector_class(self, state_code: str, connector_code: str) -> type[Connector]:
        try:
            return self._classes[self._key(state_code, connector_code)]
        except KeyError:
            raise RegistryError("no such connector for this state") from None

    def create(
        self, state_code: str, connector_code: str, *, status: ConnectorStatus | str | None = None
    ) -> Connector:
        """Instantiate a connector. A LIVE connector needs a status that allows contact."""
        cls = self.connector_class(state_code, connector_code)
        if cls.mode is SourceMode.LIVE:
            if status is None or not may_contact_external(status):
                raise StatusError(
                    f"{connector_code} may not contact an external system in status "
                    f"{ConnectorStatus(status).value if status else 'unknown'}"
                )
        return self._entries[self._key(state_code, connector_code)]()

    def list(self, state_code: str | None = None) -> list[tuple[str, str]]:
        keys = sorted(self._entries)
        return [k for k in keys if state_code is None or k[0] == state_code.strip().upper()]
