"""An in-repo stand-in for a government system. It serves only synthetic records and exists
so connector code can be tested. Talking to it is never evidence of a real connection."""

from .app import MOCK_BASE_URL, MockGovernmentState, create_mock_app
from .transport import MockServerTransport

__all__ = ["MOCK_BASE_URL", "MockGovernmentState", "MockServerTransport", "create_mock_app"]
