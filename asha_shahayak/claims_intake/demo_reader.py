"""The offline reader used by the demo launcher (ASHA_DOC_READER=mock with ASHA_DEMO_MODE=1).

It does not look at the picture. It plays a fixed script, one answer per photo, so the demo can
show the whole flow with no network: first a form with a missing item (the bot says what is
missing), then a good form, then more good forms for earlier months (so a second claim can be
made). The script restarts when the server restarts. The service tells it which ASHA is bound,
so the form carries her ID like a form she filled herself.

SYNTHETIC: the numbers are invented and the rates are demo rates. It is built only when
ASHA_DEMO_MODE is on; otherwise `build_reader` still refuses "mock".
"""

import threading
from datetime import datetime, timezone

from .readers import ExtractedForm, FormRow


def _months_back(now: datetime, back: int) -> tuple[int, int]:
    index = now.year * 12 + (now.month - 1) - back
    return index // 12, index % 12 + 1


class DemoScriptReader:
    name = "mock"

    def __init__(self) -> None:
        self.calls = 0
        self._asha_id: str | None = None
        self._lock = threading.Lock()

    def bind(self, asha_id: str | None) -> None:
        self._asha_id = asha_id

    def read(self, content: bytes, media_type: str) -> ExtractedForm:
        with self._lock:
            number = self.calls
            self.calls += 1
        year, month = _months_back(datetime.now(timezone.utc), 2 if number < 2 else number + 1)
        if number == 0:
            # A5 is read, A12 has no number: the bot lists what is missing.
            rows = [FormRow("A5", None, 3, 30000, None, 0.95), FormRow("A12", None, None, None, None, 0.9)]
            return ExtractedForm(month=month, year=year, asha_id=self._asha_id, total_paise=None,
                                 signature_present=True, rows=rows, reader="mock")
        a5, a12 = 3 + number % 3, 2
        rows = [FormRow("A5", None, a5, a5 * 10000, None, 0.95), FormRow("A12", None, a12, a12 * 20000, None, 0.92)]
        # One uncertain line in later forms gives the MOIC a warning mark to look at.
        if number >= 2:
            rows[1] = FormRow("A12", None, a12, a12 * 20000, None, 0.6)
        return ExtractedForm(month=month, year=year, asha_id=self._asha_id, total_paise=a5 * 10000 + a12 * 20000,
                             signature_present=True, rows=rows, reader="mock")


_shared = DemoScriptReader()


def shared_demo_reader() -> DemoScriptReader:
    """One script per process: the service is built again for every message."""
    return _shared
