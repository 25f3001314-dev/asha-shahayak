"""JSON schemas for the canonical contracts and a small validator.

Only what the layer needs is supported: type, required, properties, enum, minLength and
additionalProperties=false. Unknown properties are refused, which is how a payload that
carries Aadhaar, a phone number or an account number is rejected before it is stored.
"""

from typing import Any

_STR = {"type": "string", "minLength": 1}
_OPT_STR = {"type": ["string", "null"]}
_OPT_INT = {"type": ["integer", "null"]}

SOURCE_MODES = ["mock", "file_import", "live"]

_SOURCE = {
    "type": "object",
    "required": ["state_code", "source_system", "source_mode", "external_id"],
    "additionalProperties": False,
    "properties": {
        "state_code": _STR,
        "source_system": _STR,
        "source_mode": {"type": "string", "enum": SOURCE_MODES},
        "external_id": _STR,
        "observed_at": _OPT_STR,
    },
}


def _record(**properties: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["source"],
        "additionalProperties": False,
        "properties": {"source": _SOURCE, **properties},
    }


SCHEMAS: dict[str, dict[str, Any]] = {
    "worker": _record(
        asha_id=_OPT_STR, government_worker_id=_OPT_STR, external_beneficiary_id=_OPT_STR,
        pfms_beneficiary_code=_OPT_STR, facility_code=_OPT_STR, hfr_id=_OPT_STR,
        district_code=_OPT_STR, block_code=_OPT_STR, phc_code=_OPT_STR,
        subcentre_code=_OPT_STR, external_status=_OPT_STR,
    ),
    "activity": _record(
        asha_id=_OPT_STR, government_worker_id=_OPT_STR, activity_code=_OPT_STR,
        scheme_code=_OPT_STR, performed_on=_OPT_STR, external_status=_OPT_STR,
    ),
    "claim": _record(
        external_claim_ref=_STR, asha_id=_OPT_STR, government_worker_id=_OPT_STR,
        scheme_code=_OPT_STR, incentive_head_code=_OPT_STR, amount_paise=_OPT_INT,
        external_status=_OPT_STR,
    ),
    "approval": _record(
        external_claim_ref=_STR, stage=_OPT_STR, decision=_OPT_STR, decided_at=_OPT_STR,
        external_status=_OPT_STR,
    ),
    "payment": _record(
        event_type=_STR, external_reference=_OPT_STR, external_claim_ref=_OPT_STR,
        batch_reference=_OPT_STR, asha_id=_OPT_STR, previous_status=_OPT_STR,
        new_status=_OPT_STR, amount_paise=_OPT_INT, source_timestamp=_OPT_STR,
        raw={"type": "object"},
    ),
    "reconciliation": _record(
        external_claim_ref=_STR, expected_amount_paise=_OPT_INT,
        observed_amount_paise=_OPT_INT, status=_STR, note=_OPT_STR,
    ),
}

_TYPES = {
    "string": str, "integer": int, "object": dict, "array": list, "boolean": bool,
    "null": type(None),
}


def _type_ok(value: Any, expected: str | list[str]) -> bool:
    names = [expected] if isinstance(expected, str) else expected
    for name in names:
        if name == "integer" and isinstance(value, bool):
            continue
        if isinstance(value, _TYPES[name]):
            return True
    return False


def validate(schema: dict[str, Any], value: Any, path: str = "$") -> list[str]:
    """Return a list of problems (empty means valid). Never raises on bad input."""
    problems: list[str] = []
    if "type" in schema and not _type_ok(value, schema["type"]):
        return [f"{path}: expected {schema['type']}"]
    if isinstance(value, str) and len(value) < schema.get("minLength", 0):
        problems.append(f"{path}: must not be empty")
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: not one of {schema['enum']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        problems += [f"{path}.{key}: required" for key in schema.get("required", []) if key not in value]
        for key, item in value.items():
            if key in props:
                problems += validate(props[key], item, f"{path}.{key}")
            elif schema.get("additionalProperties", True) is False:
                problems.append(f"{path}.{key}: field not allowed")
    return problems


def validate_contract(kind: str, payload: Any) -> list[str]:
    return validate(SCHEMAS[kind], payload)
