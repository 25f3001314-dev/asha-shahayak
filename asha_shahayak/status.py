import csv
import io
import re
import sqlite3
from datetime import date
from pathlib import Path

from .extraction import MONTHS


#: How each block-record stage is said to an ASHA (used by the reply, the statement and the notices).
STAGE_LABELS = {
    "anm_pending": "ANM voucher pending",
    "moic_pending": "MOIC approval pending",
    "bam_pending": "BAM payment pending",
}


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


def _whole(value: str | None, name: str, line_number: int, *, minimum: int) -> int:
    text = (value or "").strip()
    if not _WHOLE_NUMBER.fullmatch(text):
        raise ValueError(f"{name} must be a whole number on row {line_number}")
    number = int(text)
    if number < minimum:
        raise ValueError(f"{name} must be at least {minimum} on row {line_number}")
    return number


class StatusStore:
    columns = {
        "asha_id", "month", "head", "claimed_amount", "approved_amount",
        "stage", "stage_date",
    }
    stages = {"anm_pending", "moic_pending", "bam_pending", "paid", "rejected"}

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
                "remark": "TEXT",
                "intake_id": "TEXT",
                "claim_number": "TEXT",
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

    def import_csv(self, content: bytes, *, replace: bool = False) -> int:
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
        else:
            raise ValueError(
                (
                    "CSV columns must be: activity, month, status, amount; or "
                    "asha_id, month, head, claimed_amount, approved_amount, "
                    "stage, stage_date; or the voucher format: " + VOUCHER_HEADER
                )
            )
        rows = [tuple(row) + (None,) * (11 - len(row)) for row in rows]
        with self._connect() as db:
            if replace:
                db.execute("DELETE FROM officer_status")
                db.execute("DELETE FROM head_aliases")
            db.executemany(
                "INSERT INTO officer_status "
                "(asha_id, month, head, claimed_amount, approved_amount, stage, stage_date, "
                "source, voucher_line, unit_count, rate_rupees) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            db.executemany(
                "INSERT OR IGNORE INTO head_aliases (spoken_name, head) VALUES (?, ?)",
                getattr(self, "_pending_aliases", []),
            )
            self._pending_aliases = []
        return len(rows)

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
                "stage, stage_date, source, voucher_line, unit_count, rate_rupees "
                "FROM officer_status ORDER BY id"
            ).fetchall()]

    def for_asha(self, asha_id: str) -> list[dict]:
        with self._connect() as db:
            return [self._present(row) for row in db.execute(
                "SELECT asha_id, month, head, claimed_amount, approved_amount, "
                "stage, stage_date, remark, source, voucher_line, unit_count, rate_rupees "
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
                "stage, stage_date, remark, source, voucher_line, unit_count, rate_rupees "
                "FROM officer_status "
                "WHERE head = ? AND month = ? AND asha_id = ? ORDER BY id DESC LIMIT 1",
                (head, month, asha_id),
            ).fetchone()
        return self._present(row) if row else None

    # --- Officer flow: MOIC decision and payment officer funding record -----------------

    _ROW_COLUMNS = (
        "id, asha_id, month, head, claimed_amount, approved_amount, stage, stage_date, "
        "remark, intake_id, claim_number, source, voucher_line, unit_count, rate_rupees"
    )

    def rows_with_id(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute(
                f"SELECT {self._ROW_COLUMNS} FROM officer_status ORDER BY id"
            ).fetchall()
        return [{"id": row["id"], **self._present(row)} for row in rows]

    def get_row(self, row_id: int) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                f"SELECT {self._ROW_COLUMNS} FROM officer_status WHERE id = ?", (row_id,)
            ).fetchone()
        return {"id": row["id"], **self._present(row)} if row else None

    def advance(
        self, row_id: int, *, expected_stage: str, new_stage: str, stage_date: str,
        remark: str, approved_amount: int | None = None,
    ) -> dict:
        """Move one row to its next stage, only if it is still in `expected_stage`."""
        if new_stage not in self.stages:
            raise ValueError(f"unknown stage: {new_stage}")
        sets, params = "stage = ?, stage_date = ?, remark = ?", [new_stage, stage_date, remark]
        if approved_amount is not None:
            sets += ", approved_amount = ?"
            params.append(approved_amount)
        with self._connect() as db:
            changed = db.execute(
                f"UPDATE officer_status SET {sets} WHERE id = ? AND stage = ?",
                (*params, row_id, expected_stage),
            ).rowcount
        if not changed:
            raise ValueError("this payment is no longer in the stage you expected")
        return self.get_row(row_id)

    def add_photo_rows(
        self, asha_id: str, month: str, lines: list[tuple[str, int, int]], *,
        intake_id: str, claim_number: str, stage_date: str,
    ) -> int:
        """Rows from a confirmed photo form. Each is (head, claimed rupees, count). They start at
        `moic_pending`: the amount is computed by the rate rules, never read from the photo."""
        with self._connect() as db:
            have = db.execute(
                "SELECT 1 FROM officer_status WHERE claim_number = ? AND stage != 'rejected' LIMIT 1", (claim_number,)
            ).fetchone()
            if have:
                return 0
            db.executemany(
                "INSERT INTO officer_status (asha_id, month, head, claimed_amount, approved_amount, "
                "stage, stage_date, remark, intake_id, claim_number) "
                "VALUES (?, ?, ?, ?, ?, 'moic_pending', ?, ?, ?, ?)",
                [(asha_id, month, head, amount, amount, stage_date,
                  f"From photo form, {count} done", intake_id, claim_number)
                 for head, amount, count in lines],
            )
        return len(lines)
