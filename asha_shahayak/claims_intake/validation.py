"""Deterministic checks for OCR output; this module never infers eligibility."""

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Literal

from .readers import DocumentExtraction


@dataclass(frozen=True)
class ValidatedLine:
    sequence: int
    program: str
    activity_label: str
    activity_type: str | None
    quantity: int
    unit_rate_paise: int | None
    asha_total_paise: int | None
    bcpm_total_paise: int | None
    expected_total_paise: int | None
    demo_rate: bool = False
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class IntakeValidation:
    status: Literal["incomplete", "review", "ok"]
    flags: tuple[str, ...]
    missing_fields: tuple[str, ...]
    lines: tuple[ValidatedLine, ...]

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "flags": list(self.flags),
            "missing_fields": list(self.missing_fields),
            "lines": [asdict(line) for line in self.lines],
        }


def _paise(value: Decimal | None) -> int | None:
    if value is None:
        return None
    if not value.is_finite() or value < 0:
        raise InvalidOperation
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _key(value: str) -> str:
    return " ".join(value.casefold().split())


def validate_extraction(
    extraction: DocumentExtraction,
    *,
    expected_asha_id: str,
    expected_asha_name: str,
    activity_rates: dict[str, tuple[str, int]],
    demo_labels: set[str] | None = None,
    confidence_threshold: float = 0.6,
) -> IntakeValidation:
    flags: list[str] = []
    missing: list[str] = []
    # The ID printed on the form is optional: the sender's phone is already bound to this ASHA.
    # If an ID is written and it is a different one, that is still flagged.
    if extraction.asha_id and extraction.asha_id.strip().casefold() != expected_asha_id.strip().casefold():
        flags.append("asha_id_mismatch")
    if not extraction.asha_name:
        missing.append("asha_name")
    elif _key(extraction.asha_name) != _key(expected_asha_name):
        flags.append("asha_name_mismatch")
    if extraction.period_month is None or not 1 <= extraction.period_month <= 12:
        missing.append("period_month")
    if extraction.period_year is None or not 2000 <= extraction.period_year <= 2100:
        missing.append("period_year")
    if not extraction.rows:
        missing.append("rows")
    for field_name, confidence in extraction.field_confidences.items():
        if confidence < confidence_threshold:
            flags.append(f"low_confidence:{field_name}")

    rate_index = {_key(label): value for label, value in activity_rates.items()}
    demo_index = {_key(label) for label in (demo_labels or set())}
    lines: list[ValidatedLine] = []
    # The printed form lists every activity; a row nothing was written on means no work that
    # month. Only rows with something filled in are checked (and any partly filled row still is).
    def _untouched(row) -> bool:
        return all(v in (None, 0) for v in (row.monthly_quantity, row.asha_total_rupees, row.bcpm_total_rupees))

    if extraction.rows and all(_untouched(r) for r in extraction.rows) and "rows" not in missing:
        missing.append("rows")
    for position, row in enumerate((r for r in extraction.rows if not _untouched(r)), 1):
        line_flags: list[str] = []
        sequence = row.sequence or position
        label = (row.activity or "").strip()
        program = (row.program or "").strip()
        # Demo only: the printed serial number of the paper form identifies the row.
        seq_key = f"f{sequence}"
        by_serial = row.sequence is not None and seq_key in demo_index and _key(label) not in rate_index
        if not label and not by_serial:
            line_flags.append("activity_missing")
            missing.append(f"rows[{position}].activity")
        if not program and not by_serial:
            line_flags.append("program_missing")
            missing.append(f"rows[{position}].program")
        if row.monthly_quantity is None or not 1 <= row.monthly_quantity <= 50_000:
            line_flags.append("quantity_missing_or_invalid")
            missing.append(f"rows[{position}].monthly_quantity")
        match = rate_index.get(seq_key if by_serial else _key(label)) if (label or by_serial) else None
        activity_type = match[0] if match else None
        rate_paise = match[1] if match else None
        if match is None:
            line_flags.append("verified_rate_or_mapping_unavailable")
            flags.append("verified_rate_or_mapping_unavailable")
        try:
            submitted_rate = _paise(row.incentive_per_unit_rupees)
            asha_total = _paise(row.asha_total_rupees)
            bcpm_total = _paise(row.bcpm_total_rupees)
        except InvalidOperation:
            submitted_rate, asha_total, bcpm_total = None, None, None
            line_flags.append("invalid_amount")
        if row.incentive_per_unit_rupees is None:
            missing.append(f"rows[{position}].incentive_per_unit_rupees")
        if row.asha_total_rupees is None:
            missing.append(f"rows[{position}].asha_total_rupees")
        if row.bcpm_total_rupees is None and not by_serial:  # the BCPM fills this column later
            missing.append(f"rows[{position}].bcpm_total_rupees")
        if rate_paise is not None and submitted_rate is not None and submitted_rate != rate_paise:
            line_flags.append("unit_rate_mismatch")
        quantity = row.monthly_quantity if row.monthly_quantity and 1 <= row.monthly_quantity <= 50_000 else 0
        expected = rate_paise * quantity if rate_paise is not None and quantity else None
        if expected is not None and expected > 1_000_000_000:
            line_flags.append("calculated_amount_exceeds_limit")
            expected = None
        if expected is not None and asha_total is not None and asha_total != expected:
            line_flags.append("asha_total_mismatch")
        if expected is not None and bcpm_total is not None and bcpm_total != expected and not by_serial:
            line_flags.append("bcpm_total_mismatch")
        if line_flags:
            flags.extend(line_flags)
        lines.append(
            ValidatedLine(
                sequence=sequence,
                program=program,
                activity_label=label,
                activity_type=activity_type,
                quantity=quantity,
                unit_rate_paise=rate_paise,
                asha_total_paise=asha_total,
                bcpm_total_paise=bcpm_total,
                expected_total_paise=expected,
                demo_rate=by_serial or _key(label) in demo_index,
                flags=tuple(dict.fromkeys(line_flags)),
            )
        )

    unique_missing = tuple(dict.fromkeys(missing))
    unique_flags = tuple(dict.fromkeys(flags))
    if unique_missing or "verified_rate_or_mapping_unavailable" in unique_flags:
        status: Literal["incomplete", "review", "ok"] = "incomplete"
    elif unique_flags:
        status = "review"
    else:
        status = "ok"
    return IntakeValidation(status, unique_flags, unique_missing, tuple(lines))
