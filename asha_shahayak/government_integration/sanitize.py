"""Strip personal fields from an external payload before it is stored or logged.

The layer stores no Aadhaar number, phone number or bank account number. Keys that look
like one are removed (recursively) and their names reported, so the loss is visible.
"""

import re
from typing import Any

_BANNED = re.compile(
    r"(aadhaar|aadhar|uidai|phone|mobile|msisdn|account_?(no|number|num)|acct|ifsc|"
    r"\bpan\b|pan_?(no|number)|password|secret|token|authorization)",
    re.I,
)


def strip_personal_fields(payload: Any, _removed: list[str] | None = None, _path: str = "") -> tuple[Any, list[str]]:
    removed = _removed if _removed is not None else []
    if isinstance(payload, dict):
        clean: dict[str, Any] = {}
        for key, value in payload.items():
            where = f"{_path}{key}"
            if _BANNED.search(str(key)):
                removed.append(where)
                continue
            clean[key], _ = strip_personal_fields(value, removed, f"{where}.")
        return clean, removed
    if isinstance(payload, list):
        return [strip_personal_fields(item, removed, f"{_path.rstrip('.')}[].")[0] for item in payload], removed
    return payload, removed
