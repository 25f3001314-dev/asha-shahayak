"""REST client with a timeout, bounded retries and exponential backoff.

It only talks to an external system when the connector's status allows it, never follows
redirects, never logs the token, and treats token expiry and authentication failure
differently: an expired token is refreshed once; a refused credential is never retried.
The transport is injected, so tests use a fake and nothing here calls a real endpoint.
"""

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from ...db.enums import ConnectorStatus
from ..status import StatusError, may_contact_external


class RestError(Exception):
    retryable = False


class RestTimeout(RestError):
    retryable = True


class RestServerError(RestError):
    retryable = True


class RestAuthError(RestError):
    """401/403 after a refresh, or a token that cannot be obtained. Retrying cannot help."""


class RestClientError(RestError):
    """Other 4xx: our request is wrong."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        try:
            return json.loads(self.body or b"null")
        except ValueError as error:
            raise RestClientError("the response was not valid JSON") from error


class TransportTimeout(Exception):
    pass


class HttpTransport(Protocol):
    def send(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float
    ) -> HttpResponse: ...


@dataclass(frozen=True)
class Token:
    value: str
    expires_at: datetime | None = None

    def expired(self, now: datetime, skew_seconds: int = 30) -> bool:
        return self.expires_at is not None and (self.expires_at - now).total_seconds() <= skew_seconds


class TokenProvider(Protocol):
    def fetch(self) -> Token: ...


class HttpxTransport:
    """The production transport. Not used by any test."""

    def send(self, method, url, headers, body, timeout) -> HttpResponse:
        import httpx

        try:
            response = httpx.request(
                method, url, headers=dict(headers), content=body, timeout=timeout, follow_redirects=False
            )
        except httpx.TimeoutException as error:
            raise TransportTimeout(str(error)) from error
        return HttpResponse(response.status_code, response.content, dict(response.headers))


def backoff_delay(attempt: int, *, base: float = 0.5, factor: float = 2.0, cap: float = 60.0) -> float:
    """Seconds to wait before retry number `attempt` (1 is the first retry)."""
    return min(cap, base * factor ** max(attempt - 1, 0))


class RestClient:
    def __init__(
        self,
        transport: HttpTransport,
        base_url: str,
        *,
        connector_status: ConnectorStatus | str,
        token_provider: TokenProvider | None = None,
        timeout: float = 10.0,
        max_retries: int = 3,
        base_delay: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if not may_contact_external(connector_status):
            raise StatusError(f"a connector in status {ConnectorStatus(connector_status).value} may not call out")
        if not base_url.startswith("https://"):
            raise ValueError("base_url must be https")
        self.transport, self.base_url = transport, base_url.rstrip("/")
        self.token_provider, self.timeout, self.max_retries = token_provider, timeout, max_retries
        self.base_delay, self._sleep, self._clock = base_delay, sleep, clock
        self._token: Token | None = None
        self.delays: list[float] = []  # the waits actually taken, for health metrics and tests

    def _bearer(self, refresh: bool = False) -> dict[str, str]:
        if self.token_provider is None:
            return {}
        if refresh or self._token is None or self._token.expired(self._clock()):
            try:
                self._token = self.token_provider.fetch()
            except RestError:
                raise
            except Exception as error:  # the provider's own failure is an auth failure
                raise RestAuthError("could not obtain a token") from error
        return {"Authorization": f"Bearer {self._token.value}"}

    def request(self, method: str, path: str, *, json_body: Any = None) -> HttpResponse:
        url = f"{self.base_url}/{path.lstrip('/')}"
        body = None if json_body is None else json.dumps(json_body).encode("utf-8")
        headers = {"Accept": "application/json", **({"Content-Type": "application/json"} if body else {})}
        refreshed = False
        attempt = 0
        while True:
            try:
                response = self.transport.send(
                    method, url, {**headers, **self._bearer(refresh=False)}, body, self.timeout
                )
                if response.status == 401 and not refreshed and self.token_provider is not None:
                    refreshed = True  # the token may have expired early: one refresh, then give up
                    self._token = None
                    continue
                if response.status in (401, 403):
                    raise RestAuthError("the external system refused the credential")
                if response.status == 429 or response.status >= 500:
                    raise RestServerError(f"the external system answered {response.status}")
                if response.status >= 400:
                    raise RestClientError(f"the external system rejected the request ({response.status})")
                return response
            except TransportTimeout as error:
                failure: RestError = RestTimeout("the external system did not answer in time")
                failure.__cause__ = error
            except RestError as error:
                if not error.retryable:
                    raise
                failure = error
            attempt += 1
            if attempt > self.max_retries:
                raise failure
            delay = backoff_delay(attempt, base=self.base_delay)
            self.delays.append(delay)
            self._sleep(delay)
