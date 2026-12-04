"""Validated CSV import. The whole file is checked before any row is returned.

A `CsvSpec` names the columns the platform's own template has. These templates are not
official government formats; a real export has to be converted to one, or a parser written
once its specification is known.
"""

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from ...connectors.base import InvalidFile
from ...connectors.file_import import _moment, _paise

MAX_REPORTED_ERRORS = 20


def parse_paise(text: str) -> int:
    return _paise(text)


def parse_moment(text: str):
    return _moment(text)


def parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as error:
        raise ValueError("not a YYYY-MM-DD date") from error


def parse_int(low: int, high: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError as error:
            raise ValueError("not a whole number") from error
        if not low <= value <= high:
            raise ValueError(f"must be between {low} and {high}")
        return value

    return parse


def parse_choice(*allowed: str) -> Callable[[str], str]:
    def parse(text: str) -> str:
        value = text.strip().lower()
        if value not in allowed:
            raise ValueError(f"must be one of {', '.join(allowed)}")
        return value

    return parse


@dataclass(frozen=True)
class Column:
    name: str
    required: bool = False
    parse: Callable[[str], Any] | None = None


@dataclass(frozen=True)
class CsvSpec:
    columns: tuple[Column, ...]
    unique_key: str | None = None  # a column whose values may not repeat in one file
    max_rows: int = 50_000


def import_csv(content: bytes, spec: CsvSpec) -> list[dict[str, Any]]:
    """Return one dict per row (empty cells are None). Raise InvalidFile listing the problems."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise InvalidFile("the file must be UTF-8 text (save as CSV UTF-8)") from error
    reader = csv.DictReader(io.StringIO(text))
    header = set(reader.fieldnames or ())
    known = {c.name for c in spec.columns}
    required = {c.name for c in spec.columns if c.required}
    missing, unknown = required - header, header - known
    if missing or unknown:
        problems = []
        if missing:
            problems.append("missing columns: " + ", ".join(sorted(missing)))
        if unknown:
            problems.append("unknown columns: " + ", ".join(sorted(unknown)))
        raise InvalidFile("; ".join(problems))
    by_name = {c.name: c for c in spec.columns}
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[str] = set()
    for line, raw in enumerate(reader, start=2):
        if len(rows) + len(errors) >= spec.max_rows:
            raise InvalidFile(f"more than {spec.max_rows} rows; split the file")
        if None in raw:
            errors.append(f"row {line}: row has more values than columns")
            continue
        row: dict[str, Any] = {}
        try:
            for name, column in by_name.items():
                cell = (raw.get(name) or "").strip()
                if not cell:
                    if column.required:
                        raise ValueError(f"{name} is required")
                    row[name] = None
                    continue
                try:
                    row[name] = column.parse(cell) if column.parse else cell
                except ValueError as error:
                    raise ValueError(f"{name}: {error}") from error
            if spec.unique_key:
                key = row[spec.unique_key]
                if key in seen:
                    raise ValueError(f"duplicate {spec.unique_key} {key!r}")
                seen.add(key)
            rows.append(row)
        except ValueError as error:
            errors.append(f"row {line}: {error}")
    if errors:
        shown = errors[:MAX_REPORTED_ERRORS]
        more = len(errors) - len(shown)
        raise InvalidFile("; ".join(shown) + (f"; and {more} more" if more else ""))
    if not rows:
        raise InvalidFile("the file has no data rows")
    return rows
