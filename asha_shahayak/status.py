import csv
import io
import os
import re
import sqlite3
from datetime import date
from pathlib import Path

from .claims_intake.validation import INFO, RateCard, make_issue, semantic_row_issues
from .extraction import MONTHS


#: How each block-record stage is said to an ASHA (used by the reply, the statement and the notices).
STAGE_LABELS = {
    "anm_pending": "ANM voucher pending",
    "moic_pending": "MOIC approval pending",
    "bam_pending": "BAM payment pending",
    # Added by CSV rule v2.
    "bcpm_pending": "BCPM verification pending",
    "returned": "सुधार के लिए लौटाया गया",
    "rejected": "अस्वीकृत",
}

#: Header of CSV rule v2 (the incentive form, one row = one ASHA, one month, one form activity).
V2_HEADER = "asha_id,month,head,units,claimed_amount,approved_amount,stage,stage_date,remark"
V2_SOURCE = "v2"
#: "paid" is accepted only under this header, where an officer enters it. The voucher format
#: keeps rejecting it. returned and rejected need a remark and an approved amount of 0.
V2_STAGES = (
    "anm_pending", "bcpm_pending", "moic_pending", "bam_pending", "paid", "returned", "rejected",
)
V2_REMARK_STAGES = ("returned", "rejected")
V2_FORM_SERIALS = range(1, 75)  # the form has A1 to A74
_SERIAL = re.compile(r"[Aa]([0-9]{1,3})")
V2_REMARK_MAX = 500
FLAGGED_NOTE_HI = "इस पंक्ति की राशि में कुछ जाँचना बाकी है, इसलिए इसे पक्का न मानें।"


#: Header of the voucher-shaped CSV (one row = one printed voucher line of one ASHA for one month).
VOUCHER_HEADER = (
    "asha_id,month,voucher_line,activity,count,rate_rupees,amount_rupees,stage,stage_date"
)
VOUCHER_SOURCE = "voucher"
#: A voucher is a claim. It has no approved or paid amount, so "paid" is not accepted here.
VOUCHER_STAGES = ("anm_pending", "moic_pending", "bam_pending")
_WHOLE_NUMBER = re.compile(r"[0-9]{1,9}")
VOUCHER_NOTE_HI = (
    "यह राशि वाउचर पर दावा की गई है, मंज़ूर या भुगतान की गई नहीं। "
    "रेट वाउचर से लिया गया है, प्लेटफ़ॉर्म ने जाँचा नहीं।"
)


def voucher_claim_line(row: dict) -> str | None:
    """Hindi sentence for a voucher-sourced row (None for any other row). It names the claimed
    amount only as a claim, so a reply can never read it as approved or paid."""
    if row.get("source") != VOUCHER_SOURCE or row.get("claimed_amount") is None:
        return None
    return f"वाउचर पर दावा: ₹{row['claimed_amount']}। {VOUCHER_NOTE_HI}"


def row_flag_codes(row: dict) -> list[str]:
    """Codes of the checks a v2 row failed (info notes excluded). Empty for every other row."""
    from .claims_intake.validation import _TEXT  # the one table of flag codes and severities

    codes = [c for c in (row.get("row_flags") or "").split(",") if c]
    return [c for c in codes if c in _TEXT and _TEXT[c][0] != INFO]


def row_is_flagged(row: dict) -> bool:
    """True for a v2 row whose checks failed. A bot says such a row is 'जाँच में', never settled."""
    return row.get("source") == V2_SOURCE and bool(row_flag_codes(row))


def stage_words(row: dict) -> str:
    """How the stage of an officer row is said. A flagged row is only ever 'जाँच में'."""
    return "जाँच में" if row_is_flagged(row) else STAGE_LABELS[row["stage"]]


def v2_note_line(row: dict) -> str | None:
    """Extra Hindi sentence for a v2 row: why it is under check, or the officer's reason for a
    returned or rejected row (cleaned; 'कारण दर्ज नहीं है' when there is none). None otherwise."""
    if row.get("source") != V2_SOURCE:
        return None
    if row_is_flagged(row):
        return FLAGGED_NOTE_HI
    if row["stage"] in V2_REMARK_STAGES:
        from .claims_intake.messages import clean_reason

        reason = clean_reason(row.get("remark"))
        return f"कारण: {reason}।" if reason else "कारण दर्ज नहीं है।"
    return None


def _whole(value: str | None, name: str, line_number: int, *, minimum: int) -> int:
    text = (value or "").strip()
    if not _WHOLE_NUMBER.fullmatch(text):
        raise ValueError(f"{name} must be a whole number on row {line_number}")
    number = int(text)
    if number < minimum:
        raise ValueError(f"{name} must be at least {minimum} on row {line_number}")
    return number


def _default_rates() -> RateCard:
    """The rates used when the caller gives none: the demo rates, only with ASHA_DEMO_MODE on."""
    from .claims_intake.validation import demo_rate_card

    on = os.environ.get("ASHA_DEMO_MODE", "").strip().lower() in {"1", "true", "yes", "on"}
    return demo_rate_card() if on else RateCard()


class StatusStore:
    columns = {
        "asha_id", "month", "head", "claimed_amount", "approved_amount",
        "stage", "stage_date",
    }
    stages = {"anm_pending", "moic_pending", "bam_pending", "paid"}

    def __init__(self, database_path: str) -> None:
        self.database_path = database_path
        if database_path != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS officer_status (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asha_id TEXT,
                    month TEXT NOT NULL,
                    head TEXT NOT NULL,
                    claimed_amount INTEGER,
                    approved_amount INTEGER NOT NULL,
                    stage TEXT NOT NULL,
                    stage_date TEXT
                )
                """
            )
            columns = {
                row[1] for row in db.execute("PRAGMA table_info(officer_status)")
            }
            migrations = {
                "asha_id": "TEXT",
                "head": "TEXT",
                "claimed_amount": "INTEGER",
                "approved_amount": "INTEGER",
                "stage": "TEXT",
                "stage_date": "TEXT",
                # Voucher-shaped rows (additive; older rows keep NULL here).
                "source": "TEXT",
                "voucher_line": "TEXT",
                "unit_count": "INTEGER",
                "rate_rupees": "INTEGER",
                # CSV rule v2 (additive). The v2 `units` is stored in `unit_count`, the same
                # column the voucher format uses for "how many times", so there is one
                # whole-number count column. `row_flags` holds comma separated check codes.
                "remark": "TEXT",
                "row_flags": "TEXT",
            }
            for name, definition in migrations.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE officer_status ADD COLUMN {name} {definition}")
            db.execute(
                "CREATE TABLE IF NOT EXISTS head_aliases "
                "(spoken_name TEXT PRIMARY KEY, head TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def import_csv(
        self, content: bytes, *, replace: bool = False, rates: RateCard | None = None,
        registered_ids: set[str] | None = None,
    ) -> int:
        """Store an officer CSV in one of four headers. `rates` are the verified rates used by
        the v2 arithmetic check (default: the demo rates only when ASHA_DEMO_MODE is on, else none);
        `registered_ids`, when given, makes a v2 row of an ASHA outside it a flagged row."""
        try:
            text = content.decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text))
        except UnicodeDecodeError as error:
            raise ValueError("CSV must be UTF-8") from error
        fields = set(reader.fieldnames or ())
        old_columns = {"activity", "month", "status", "amount"}
        if fields == old_columns:
            rows = []
            for line_number, row in enumerate(reader, 2):
                stage = (row.get("status") or "").strip().lower()
                if stage not in self.stages:
                    raise ValueError(
                        f"unknown stage on row {line_number}: {stage}"
                    )
                month = (row.get("month") or "").strip().lower()
                if month not in MONTHS:
                    raise ValueError(f"invalid month on row {line_number}: {month}")
                try:
                    amount = int((row.get("amount") or "").strip())
                except ValueError as error:
                    raise ValueError(f"amount must be a number on row {line_number}") from error
                rows.append((None, month, row["activity"].strip(), None, amount, stage, None))
                self._pending_aliases = getattr(self, "_pending_aliases", [])
                self._pending_aliases.append((row["activity"].strip(), row["activity"].strip()))
        elif fields == self.columns:
            rows = []
            for line_number, row in enumerate(reader, 2):
                month = (row.get("month") or "").strip().lower()
                if month not in MONTHS:
                    raise ValueError(f"invalid month on row {line_number}: {month}")
                stage = (row.get("stage") or "").strip().lower()
                if stage not in self.stages:
                    raise ValueError(f"unknown stage on row {line_number}: {stage}")
                try:
                    approved = int((row.get("approved_amount") or "").strip())
                    claimed = (row.get("claimed_amount") or "").strip()
                    claimed_value = int(claimed) if claimed else None
                except ValueError as error:
                    raise ValueError(f"amount must be a number on row {line_number}") from error
                if approved < 0 or (claimed_value is not None and claimed_value < 0):
                    raise ValueError(f"invalid values on row {line_number}")
                rows.append((
                    (row.get("asha_id") or "").strip() or None,
                    month,
                    row["head"].strip(),
                    claimed_value,
                    approved,
                    stage,
                    (row.get("stage_date") or "").strip() or None,
                ))
                self._pending_aliases = getattr(self, "_pending_aliases", [])
                self._pending_aliases.append((row["head"].strip(), row["head"].strip()))
        elif fields == set(VOUCHER_HEADER.split(",")):
            rows = self._voucher_rows(reader)
            self._pending_aliases = [(row[2], row[2]) for row in rows]
        elif fields == set(V2_HEADER.split(",")):
            rows = self._v2_rows(reader, rates, registered_ids)
            self._pending_aliases = [(row[2].casefold(), row[2]) for row in rows]
        else:
            raise ValueError(
                (
                    "CSV columns must be: activity, month, status, amount; or "
                    "asha_id, month, head, claimed_amount, approved_amount, "
                    "stage, stage_date; or the voucher format: " + VOUCHER_HEADER
                    + "; or the form format (rule v2): " + V2_HEADER
                )
            )
        rows = [tuple(row) + (None,) * (13 - len(row)) for row in rows]
        with self._connect() as db:
            if replace:
                db.execute("DELETE FROM officer_status")
                db.execute("DELETE FROM head_aliases")
            db.executemany(
                "INSERT INTO officer_status "
                "(asha_id, month, head, claimed_amount, approved_amount, stage, stage_date, "
                "source, voucher_line, unit_count, rate_rupees, remark, row_flags) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            db.executemany(
                "INSERT OR IGNORE INTO head_aliases (spoken_name, head) VALUES (?, ?)",
                getattr(self, "_pending_aliases", []),
            )
            self._pending_aliases = []
        return len(rows)

    def _v2_rows(self, reader: csv.DictReader, rates: RateCard | None,
                 registered_ids: set[str] | None) -> list[tuple]:
        """Rows of rule v2. A format error rejects the whole file (with the row number); a
        semantic problem is stored on the row as flag codes. The arithmetic is the same
        function the photo flow uses (validation.semantic_row_issues)."""
        if rates is None:
            rates = _default_rates()
        rows: list[tuple] = []
        seen: set[tuple[str, str, str]] = set()
        for line_number, row in enumerate(reader, 2):
            if None in row or any(v is None for v in row.values()):
                raise ValueError(f"wrong number of columns on row {line_number}")
            asha_id = (row.get("asha_id") or "").strip().upper()
            if not asha_id:
                raise ValueError(f"asha_id is required on row {line_number}")
            month = (row.get("month") or "").strip().lower()
            if month not in MONTHS:
                raise ValueError(f"invalid month on row {line_number}: {month}")
            head = (row.get("head") or "").strip()
            serial: str | None = None
            match = _SERIAL.fullmatch(head)
            if match:
                if int(match.group(1)) not in V2_FORM_SERIALS:
                    raise ValueError(f"head {head} is not a form activity (A1 to A74) on row {line_number}")
                serial = f"A{int(match.group(1))}"
                head = serial
            elif not head or len(head) > 300:
                raise ValueError(f"head is required (up to 300 characters) on row {line_number}")
            units_text = (row.get("units") or "").strip()
            if units_text:
                units: int | None = _whole(units_text, "units", line_number, minimum=0)
            elif serial:
                raise ValueError(f"units is required for form activity {serial} on row {line_number}")
            else:
                units = None  # an old-style head name has no units
            claimed = _whole(row.get("claimed_amount"), "claimed_amount", line_number, minimum=0)
            approved = _whole(row.get("approved_amount"), "approved_amount", line_number, minimum=0)
            stage = (row.get("stage") or "").strip().lower()
            if stage not in V2_STAGES:
                raise ValueError(
                    f"unknown stage on row {line_number}: {stage} (allowed: {', '.join(V2_STAGES)})")
            stage_date = (row.get("stage_date") or "").strip() or None
            if stage_date:
                try:
                    date.fromisoformat(stage_date)
                except ValueError as error:
                    raise ValueError(f"stage_date must be YYYY-MM-DD on row {line_number}") from error
            remark = (row.get("remark") or "").strip()
            if len(remark) > V2_REMARK_MAX:
                raise ValueError(f"remark is longer than {V2_REMARK_MAX} characters on row {line_number}")
            if stage in V2_REMARK_STAGES:
                if not remark:
                    raise ValueError(f"remark is required for stage {stage} on row {line_number}")
                if approved != 0:
                    raise ValueError(f"approved_amount must be 0 for stage {stage} on row {line_number}")

            rate = rates.get(serial)
            issues = semantic_row_issues(
                units=units or 0, rate_paise=rate.rate_paise if rate and units is not None else None,
                claimed_paise=claimed * 100, approved_paise=approved * 100,
                row=line_number, serial=head)
            key = (asha_id, month, head)
            if key in seen:
                issues.append(make_issue("duplicate_row", row=line_number, serial=head))
            seen.add(key)
            if registered_ids is not None and asha_id not in registered_ids:
                issues.append(make_issue("asha_not_registered", row=line_number, serial=head))
            codes = ",".join(dict.fromkeys(i.code for i in issues))
            rows.append((asha_id, month, head, claimed, approved, stage, stage_date,
                         V2_SOURCE, None, units, None, remark or None, codes or None))
        return rows

    def _voucher_rows(self, reader: csv.DictReader) -> list[tuple]:
        """Rows of the voucher format. The amount is what the voucher CLAIMS (count x rate),
        never an approved or paid amount; approved_amount is stored as 0 and read back as None."""
        rows: list[tuple] = []
        seen: set[tuple[str, str, str]] = set()
        for line_number, row in enumerate(reader, 2):
            if None in row:
                raise ValueError(f"too many columns on row {line_number}")
            asha_id = (row.get("asha_id") or "").strip().upper()
            if not asha_id:
                raise ValueError(f"asha_id is required on row {line_number}")
            month = (row.get("month") or "").strip().lower()
            if month not in MONTHS:
                raise ValueError(f"invalid month on row {line_number}: {month}")
            line = (row.get("voucher_line") or "").strip()
            if not line or len(line) > 20:
                raise ValueError(f"voucher_line is required (up to 20 characters) on row {line_number}")
            activity = (row.get("activity") or "").strip()
            if not activity or len(activity) > 300:
                raise ValueError(f"activity is required (up to 300 characters) on row {line_number}")
            count = _whole(row.get("count"), "count", line_number, minimum=1)
            rate = _whole(row.get("rate_rupees"), "rate_rupees", line_number, minimum=1)
            amount = count * rate
            given = (row.get("amount_rupees") or "").strip()
            if given and _whole(given, "amount_rupees", line_number, minimum=0) != amount:
                raise ValueError(
                    f"amount_rupees {given} does not equal count x rate_rupees "
                    f"({count} x {rate} = {amount}) on row {line_number}"
                )
            stage = (row.get("stage") or "").strip().lower()
            if stage not in VOUCHER_STAGES:
                raise ValueError(
                    f"unknown stage on row {line_number}: {stage} "
                    f"(voucher rows allow {', '.join(VOUCHER_STAGES)})"
                )
            stage_date = (row.get("stage_date") or "").strip() or None
            if stage_date:
                try:
                    date.fromisoformat(stage_date)
                except ValueError as error:
                    raise ValueError(f"stage_date must be YYYY-MM-DD on row {line_number}") from error
            key = (asha_id, month, line)
            if key in seen:
                raise ValueError(f"voucher_line {line} is repeated for the same ASHA and month on row {line_number}")
            seen.add(key)
            rows.append((asha_id, month, activity, amount, 0, stage, stage_date,
                         VOUCHER_SOURCE, line, count, rate))
        return rows

    @staticmethod
    def _present(row: sqlite3.Row) -> dict:
        """Older rows come back exactly as before; voucher rows add their own fields and have no
        approved amount (None), so nothing downstream can read the claim as an approval."""
        data = dict(row)
        if data.get("source") == V2_SOURCE:
            # A form row: units live in unit_count, the officer's own approved amount is kept.
            for name in ("voucher_line", "rate_rupees"):
                data.pop(name, None)
            data["units"] = data["unit_count"]
            data["flagged"] = row_is_flagged(data)
            return data
        for name in ("remark", "row_flags"):
            data.pop(name, None)
        if data.get("source") != VOUCHER_SOURCE:
            for name in ("source", "voucher_line", "unit_count", "rate_rupees"):
                data.pop(name, None)
        else:
            data["approved_amount"] = None
        return data

    def all(self) -> list[dict]:
        with self._connect() as db:
            return [self._present(row) for row in db.execute(
                "SELECT asha_id, month, head, claimed_amount, approved_amount, "
                "stage, stage_date, source, voucher_line, unit_count, rate_rupees, remark, row_flags "
                "FROM officer_status ORDER BY id"
            ).fetchall()]

    def for_asha(self, asha_id: str) -> list[dict]:
        with self._connect() as db:
            return [self._present(row) for row in db.execute(
                "SELECT asha_id, month, head, claimed_amount, approved_amount, "
                "stage, stage_date, source, voucher_line, unit_count, rate_rupees, remark, row_flags "
                "FROM officer_status WHERE asha_id = ? "
                "ORDER BY id DESC",
                (asha_id.upper(),),
            ).fetchall()]

    def add_alias(self, spoken_name: str, head: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO head_aliases (spoken_name, head) VALUES (?, ?)",
                (spoken_name.casefold().strip(), head.strip()),
            )

    def resolve_head(self, spoken_name: str) -> str | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT head FROM head_aliases WHERE spoken_name = ?",
                (spoken_name.casefold().strip(),),
            ).fetchone()
        return row["head"] if row else None

    def aliases(self) -> list[tuple[str, str]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT spoken_name, head FROM head_aliases ORDER BY length(spoken_name) DESC"
            ).fetchall()
        return [(row["spoken_name"], row["head"]) for row in rows]

    # Worker isolation lives here, at the data source: a lookup that does not name a
    # worker returns nothing. It used to fall back to "the newest matching row of any
    # ASHA", which handed one worker's payment record to an unidentified caller.
    def heads_for_month(self, month: str, asha_id: str | None = None) -> list[str]:
        if not asha_id:
            return []
        with self._connect() as db:
            rows = db.execute(
                "SELECT DISTINCT head FROM officer_status WHERE month = ? "
                "AND asha_id = ? ORDER BY head",
                (month, asha_id),
            ).fetchall()
        return [row["head"] for row in rows]

    def find(self, head: str, month: str, asha_id: str | None = None) -> dict | None:
        if not asha_id:
            return None
        with self._connect() as db:
            row = db.execute(
                "SELECT asha_id, month, head, claimed_amount, approved_amount, "
                "stage, stage_date, source, voucher_line, unit_count, rate_rupees, remark, row_flags "
                "FROM officer_status "
                "WHERE head = ? AND month = ? AND asha_id = ? ORDER BY id DESC LIMIT 1",
                (head, month, asha_id),
            ).fetchone()
        return self._present(row) if row else None
