"""Draft rate card from photos of the incentive form (P2), and the admin step that verifies it.

Nothing here invents a rate. A rate is only what the reader printed from the photo, and every
row of the draft starts as `verified=false`. A row becomes verified only through `verify_rows`,
which needs a non-empty source reference (for example the order or circular the rate comes from).

NOT TESTED ON REAL FORM PHOTOS: the repository holds no photo of the real form. It is tested
with the mock reader only. The draft is not read by the claim engines yet; the engines still
price only with the demo rates (ASHA_DEMO_MODE=1). Wiring verified rows in is a separate step.
"""

import csv
from pathlib import Path

from .readers import DocumentReader, ReaderError, sniff_media_type

DEFAULT_DRAFT = "data/incentive_rate_card_form_draft.csv"
FIELDS = ["serial", "activity", "rate_rupees", "verified", "source_ref", "read_confidence", "note"]


class RateCardError(Exception):
    pass


def _rupees(paise: int | None) -> str:
    if paise is None:
        return ""
    whole, rest = divmod(paise, 100)
    return str(whole) if rest == 0 else f"{whole}.{rest:02d}"


def draft_from_images(paths: list[str], reader: DocumentReader) -> list[dict]:
    """One draft row per form serial found on the given pages. All rows are verified=false.
    A serial read twice with different rates keeps no rate and says so in `note`."""
    if not paths:
        raise RateCardError("give at least one image or PDF path")
    rows: dict[str, dict] = {}
    for path in paths:
        content = Path(path).read_bytes()
        media_type = sniff_media_type(content)
        if media_type is None:
            raise RateCardError(f"{path}: not a JPEG, PNG, TIFF or PDF file")
        try:
            form = reader.read(content, media_type)
        except ReaderError as error:
            raise RateCardError(f"{path}: could not be read ({error.code})") from error
        for line in form.rows:
            if not line.serial:
                continue
            row = {"serial": line.serial, "activity": line.activity_text or "",
                   "rate_rupees": _rupees(line.unit_rate_paise), "verified": "false",
                   "source_ref": "",
                   "read_confidence": "" if line.confidence is None else f"{line.confidence:.2f}",
                   "note": ""}
            seen = rows.get(row["serial"])
            if seen is None:
                rows[row["serial"]] = row
            elif seen["rate_rupees"] != row["rate_rupees"]:
                seen["rate_rupees"] = ""
                seen["note"] = "rate read differently on two pages, check the form"
    return sorted(rows.values(), key=lambda r: int(r["serial"][1:]))


def read_rows(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_rows(path: str, rows: list[dict]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows({name: row.get(name, "") for name in FIELDS} for row in rows)


def write_draft(path: str, rows: list[dict], *, force: bool = False) -> None:
    """Write the draft. A file that already holds verified rows is never overwritten silently."""
    if Path(path).exists() and not force and any(r.get("verified") == "true" for r in read_rows(path)):
        raise RateCardError(f"{path} already has verified rows; use --force to overwrite it")
    write_rows(path, rows)


def verify_rows(path: str, serials: list[str], source_ref: str) -> int:
    """Mark the named rows verified. Needs a source reference and a rate on every named row."""
    source_ref = (source_ref or "").strip()
    if not source_ref:
        raise RateCardError("a source reference is required to verify a rate")
    rows = read_rows(path)
    wanted = {s.strip().upper() for s in serials}
    found = {r["serial"] for r in rows}
    if not wanted or wanted - found:
        raise RateCardError(f"not in the draft: {', '.join(sorted(wanted - found)) or '(no serial given)'}")
    for row in rows:
        if row["serial"] in wanted and not (row.get("rate_rupees") or "").strip():
            raise RateCardError(f"{row['serial']} has no rate to verify")
    for row in rows:
        if row["serial"] in wanted:
            row["verified"], row["source_ref"] = "true", source_ref
    write_rows(path, rows)
    return len(wanted)
