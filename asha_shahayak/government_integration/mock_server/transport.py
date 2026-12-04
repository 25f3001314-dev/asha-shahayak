"""An HttpTransport that talks to the mock server in-process, with no network."""

from collections.abc import Mapping
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from ..transports.rest_client import HttpResponse, TransportTimeout
from .app import MOCK_BASE_URL, MockGovernmentState, create_mock_app


class MockServerTransport:
    """Marked `synthetic`: adapters copy that onto every result, and nothing answered through
    it can be recorded as a sandbox or production connection."""

    synthetic = True

    def __init__(self, state: MockGovernmentState | None = None) -> None:
        self.state = state or MockGovernmentState()
        self._client = TestClient(create_mock_app(self.state), base_url=MOCK_BASE_URL)
        self.requests: list[tuple[str, str]] = []

    def send(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float) -> HttpResponse:
        parts = urlsplit(url)
        if f"{parts.scheme}://{parts.netloc}" != MOCK_BASE_URL:
            raise ValueError("the mock transport only serves the mock base URL")
        self.requests.append((method, parts.path))
        if self.state.mode == "timeout" and parts.path.startswith("/api/"):
            self.state.api_requests += 1
            raise TransportTimeout("mock server did not answer in time")
        response = self._client.request(method, parts.path, headers=dict(headers), content=body)
        return HttpResponse(response.status_code, response.content, dict(response.headers))
