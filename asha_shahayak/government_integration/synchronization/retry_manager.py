"""Which failures are worth retrying, and how long to wait.

Retry: timeouts, server errors, rate limits, SFTP connection problems.
Never retry: a refused or expired credential, an invalid file, a bad signature. Retrying
those cannot help and a refused credential must not be hammered against an official system."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from ...connectors.base import ConnectorError, InvalidFile, LiveModeUnavailable, NotSupported
from ..core.request_signing import SignatureError
from ..status import StatusError
from ..transports.rest_client import (
    RestAuthError, RestClientError, RestError, RestServerError, RestTimeout, TransportTimeout,
)
from ..transports.sftp_client import SftpError, SftpRefused


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_seconds: float = 30.0
    factor: float = 2.0
    cap_seconds: float = 3600.0

    def delay(self, attempt: int) -> timedelta:
        """Wait after failed attempt number `attempt` (1 is the first failure)."""
        return timedelta(seconds=min(self.cap_seconds, self.base_seconds * self.factor ** max(attempt - 1, 0)))

    def next_run(self, attempt: int, now: datetime) -> datetime:
        return now + self.delay(attempt)


_NEVER = (RestAuthError, RestClientError, InvalidFile, SignatureError, SftpRefused, StatusError,
          NotSupported, LiveModeUnavailable)
_TRANSIENT = (TransportTimeout, SftpError, TimeoutError, ConnectionError)


def is_retryable(error: BaseException) -> bool:
    if isinstance(error, _NEVER):
        return False
    if isinstance(error, RestError):
        return error.retryable
    if isinstance(error, _TRANSIENT):
        return True
    if isinstance(error, ConnectorError):
        return False
    return False


def error_code(error: BaseException) -> str:
    if isinstance(error, ConnectorError):
        return error.code
    for kind, code in (
        (RestAuthError, "auth_failed"), (RestTimeout, "timeout"), (TransportTimeout, "timeout"),
        (TimeoutError, "timeout"), (RestServerError, "server_error"), (RestClientError, "client_error"),
        (SftpError, "sftp_error"), (SignatureError, "bad_signature"), (StatusError, "status_refused"),
    ):
        if isinstance(error, kind):
            return code
    return type(error).__name__[:60].lower()


def safe_message(error: BaseException) -> str:
    """A short message with no payload, no URL query and no credential text."""
    return str(error).replace("\n", " ")[:200]
