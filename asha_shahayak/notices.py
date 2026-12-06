"""Short Hindi notices to a registry-bound ASHA: delay alerts and officer-CSV status notices.

Both kinds are written from stored records with fixed Hindi templates, validated by
`validate_reply` against the facts behind each line, and put in one outbox (`notice_outbox`,
in the same SQLite file as the status store, so no migration). Nothing here reaches a language
model, and nothing is sent by itself: building and queueing are separate from sending, sending is
run on demand (CLI or admin route) and no background worker exists.

Dedupe: every notice has a `dedupe_key` that is unique in the outbox. The same delay (same claim,
same waiting stage, same stage start) or the same CSV content for the same ASHA is queued once,
and stays once even after it was sent.

Delivery needs a phone number, and the registry keeps only a hash of it. So a number is never
read from storage: the operator supplies `asha_id -> number` for one run (the CLI takes a CSV),
or the notice goes out right after the ASHA writes to the bot (the number is then known, and the
WhatsApp 24-hour window is open). Without Meta credentials nothing is sent and the notice stays
queued.

Worker isolation: a delay alert exists only for a worker the registry binds to a phone and
`worker_for_registered_asha_id` resolves. A CSV notice exists only for an ASHA ID the registry
binds. Anyone else gets nothing.

Officer scope: both builders take `principal`. A named officer reaches only the workers
`worker_filters` lets that account see (state, district, block); every other ASHA is skipped as
`outside_your_scope`, also when the registry binds her but no platform worker resolves (the scope
cannot be proved). `principal=None` means the local operator CLI, which has no officer account and
is the only unscoped caller. At send time the number given for an ASHA must be the one the
registry bound to her, or nothing is sent.

Retention: the outbox keeps notice text (which can hold an amount), so `NoticeStore.purge` deletes
sent and failed rows older than a retention period (`cli purge-notices`). Queued rows are never
purged. The outbox stays in the status SQLite file: moving it to the main database needs a
migration and a retention job, which a later change can add.
"""

import hashlib
import logging
import sqlite3
import tempfile
from contextlib import nullcontext
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping

import sqlalchemy as sa

from .config import Settings
from .db.base import utcnow
from .db.engine import session_scope
from .auth.principal import Principal
from .db.models import Claim, Worker
from .factset import EvidenceState, Fact, FactSet
from .government_integration.access import StateScope
from .government_integration.dashboards.common import ScopeError, worker_filters
from .government_integration.dashboards.stuck_payments import (
    _BY_STATUS, _DONE, _position, thresholds_from,
)
from .government_integration.dashboards.voice_status import MONTH_HI, MONTH_KEYS, WAITING_HI
from .government_integration.dashboards.worker_access import worker_for_registered_asha_id
from .government_integration.demo_marker import BADGE_HI, NOTE_HI, demo_claim_ids, is_demo_asha_id
from .registry import AshaRegistry
from .claims_intake.validation import active_rate_card
from .status import StatusStore, row_is_flagged, stage_words, v2_note_line, voucher_claim_line
from .validator import validate_reply

logger = logging.getLogger(__name__)

NEXT_STEP = "आगे जानकारी के लिए 'मेरा हिसाब' लिखें या बोलें, या अपने ब्लॉक से संपर्क करें।"
MAX_ATTEMPTS = 3
MAX_CSV_LINES_PER_ASHA = 5
KIND_DELAY = "delay_alert"
KIND_CSV = "csv_notice"
OUT_OF_SCOPE = "outside_your_scope"
DEFAULT_RETENTION_DAYS = 90


@dataclass
class Notice:
    asha_id: str
    kind: str
    dedupe_key: str
    text: str
    facts: FactSet = field(default_factory=FactSet, repr=False)


@dataclass
class Skipped:
    asha_id: str | None
    reason: str


class NoticeStore:
    """The outbox. `dedupe_key` is UNIQUE, so queueing the same notice twice is a no-op."""

    def __init__(self, database_path: str) -> None:
        self.database_path = database_path
        if database_path != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS notice_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedupe_key TEXT NOT NULL UNIQUE,
                    asha_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    text TEXT NOT NULL,
                    text_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    sent_at TEXT
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def queue(self, notice: Notice, *, now: datetime | None = None) -> bool:
        """True if newly queued, False if this notice was queued (or sent) before."""
        with self._connect() as db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO notice_outbox "
                "(dedupe_key, asha_id, kind, text, text_sha256, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (notice.dedupe_key, notice.asha_id.upper(), notice.kind, notice.text,
                 hashlib.sha256(notice.text.encode()).hexdigest(), (now or utcnow()).isoformat()),
            )
            return cursor.rowcount == 1

    def pending(self, asha_id: str | None = None) -> list[dict]:
        sql = "SELECT * FROM notice_outbox WHERE status = 'queued'"
        args: tuple = ()
        if asha_id:
            sql += " AND asha_id = ?"
            args = (asha_id.upper(),)
        with self._connect() as db:
            return [dict(row) for row in db.execute(sql + " ORDER BY id", args)]

    def all(self) -> list[dict]:
        with self._connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM notice_outbox ORDER BY id")]

    def mark_sent(self, notice_id: int, now: datetime | None = None) -> None:
        with self._connect() as db:
            db.execute("UPDATE notice_outbox SET status = 'sent', sent_at = ? WHERE id = ?",
                       ((now or utcnow()).isoformat(), notice_id))

    def mark_failed(self, notice_id: int, error: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE notice_outbox SET attempts = attempts + 1, last_error = ?, "
                "status = CASE WHEN attempts + 1 >= ? THEN 'failed' ELSE 'queued' END WHERE id = ?",
                (error[:200], MAX_ATTEMPTS, notice_id))


    def purge(self, older_than_days: int = DEFAULT_RETENTION_DAYS, *, now: datetime | None = None) -> int:
        """Delete sent and failed notices older than the retention period. Queued ones stay."""
        cutoff = ((now or utcnow()) - timedelta(days=older_than_days)).isoformat()
        with self._connect() as db:
            return db.execute(
                "DELETE FROM notice_outbox WHERE status IN ('sent', 'failed') AND created_at < ?",
                (cutoff,)).rowcount


def _reaches(db, principal: Principal | None, worker: Worker | None) -> bool:
    """May this officer's notice reach this worker? None principal is the operator CLI. Fails closed."""
    if principal is None:
        return True
    if worker is None:
        return False
    scope = StateScope.for_principal(principal)
    if not scope.allows(worker.state_code):
        return False
    try:
        conditions = worker_filters(principal, scope)
    except ScopeError:
        return False
    return db.scalar(sa.select(Worker.id).where(Worker.id == worker.id, *conditions)) is not None


# --- delay alerts ----------------------------------------------------------------------------
def _month_label(claim: Claim) -> str:
    return f"{MONTH_HI[claim.period_month - 1]} {claim.period_year}"


def delay_alerts(settings: Settings, *, principal: Principal | None,
                 now: datetime | None = None) -> tuple[list[Notice], list[Skipped]]:
    """An alert for every open claim of a registry-bound worker that waited past its stage threshold.

    Days come from the stage start in stored records. No date, amount or reason is added: the
    alert says who the claim waits on and for how many days, and what the ASHA can do. With a
    `principal`, only workers that officer reaches get an alert."""
    now = now or utcnow()
    limits = thresholds_from(settings.stuck_after_days)
    registry = AshaRegistry(settings.database_path, settings.session_salt)
    notices: list[Notice] = []
    skipped: list[Skipped] = []
    with session_scope(settings) as db:
        for asha_id in sorted(registry.bound_ids()):
            worker = worker_for_registered_asha_id(db, asha_id)
            if not _reaches(db, principal, worker):
                skipped.append(Skipped(asha_id, OUT_OF_SCOPE))
                continue
            if worker is None:
                skipped.append(Skipped(asha_id, "no_unique_platform_worker"))
                continue
            claims = list(db.scalars(sa.select(Claim).where(
                Claim.worker_id == worker.id, Claim.status.notin_(_DONE)).order_by(Claim.status_changed_at)))
            demo = demo_claim_ids(db, [c.id for c in claims])
            for claim in claims:
                position = _position(db, StateScope.for_state(claim.state_code), claim, now)
                if position is None or position.get("done") or position["since"] is None:
                    continue
                waiting = position["waiting_on"]
                days = max((now - position["since"]).days, 0)
                if waiting not in WAITING_HI or days < limits[waiting]:
                    continue
                key = f"delay:{claim.id}:{waiting}:{position['since'].date().isoformat()}"
                line = f"{_month_label(claim)} का दावा {days} दिन से रुका है: {WAITING_HI[waiting]}।"
                facts = FactSet((Fact("payment_status", f"waiting:{waiting}", EvidenceState.VERIFIED,
                                      position["source"]),))
                lines = [line, NEXT_STEP]
                pairs = [(line, facts)]
                if claim.id in demo:
                    lines.insert(0, f"{BADGE_HI}: {NOTE_HI}।")
                notices.append(Notice(asha_id, KIND_DELAY, key, "\n".join(lines), FactSet(lines=tuple(pairs))))
    return _only_valid(notices, skipped)


def _only_valid(notices: list[Notice], skipped: list[Skipped]) -> tuple[list[Notice], list[Skipped]]:
    good = []
    for notice in notices:
        ok, reasons = validate_reply(notice.text, notice.facts)
        if ok:
            good.append(notice)
        else:
            logger.warning("notice blocked by validator: %s", ",".join(reasons))
            skipped.append(Skipped(notice.asha_id, "validator:" + ",".join(sorted(set(reasons)))))
    return good, skipped


# --- officer CSV notices ---------------------------------------------------------------------
def csv_notices(settings: Settings, content: bytes, *, principal: Principal | None) -> tuple[list[Notice], list[Skipped], int]:
    """Notices from an officer status CSV (same format as the dashboard upload). Stores nothing.

    Returns (notices, skipped, rows). One notice per registry-bound ASHA, one line per row, in the
    wording of the WhatsApp block-record reply. Rows with no ASHA ID or an ASHA the registry has
    not bound to a phone produce no notice. With a `principal`, rows of ASHAs outside that
    officer's reach are skipped as `outside_your_scope`."""
    with tempfile.TemporaryDirectory() as folder:
        store = StatusStore(str(Path(folder) / "preview.sqlite3"))
        store.import_csv(content, rates=active_rate_card(settings))  # raises ValueError on a bad file, exactly as the upload does
        rows = store.all()
    bound = AshaRegistry(settings.database_path, settings.session_salt).bound_ids()
    by_asha: dict[str, list[dict]] = defaultdict(list)
    skipped: list[Skipped] = []
    reach: dict[str, bool] = {}
    with (session_scope(settings) if principal is not None else nullcontext()) as db:
        for row in rows:
            asha_id = (row["asha_id"] or "").upper()
            if not asha_id:
                skipped.append(Skipped(None, "row_without_asha_id"))
                continue
            if principal is not None and asha_id not in reach:
                reach[asha_id] = _reaches(db, principal, worker_for_registered_asha_id(db, asha_id))
            if principal is not None and not reach[asha_id]:
                skipped.append(Skipped(asha_id, OUT_OF_SCOPE))  # also hides whether she is registered
            elif asha_id not in bound:
                skipped.append(Skipped(asha_id, "asha_not_registered_on_whatsapp"))
            else:
                by_asha[asha_id].append(row)
    month_names = dict(zip(MONTH_KEYS, MONTH_HI))
    notices: list[Notice] = []
    for asha_id, asha_rows in sorted(by_asha.items()):
        pairs: list[tuple[str, FactSet]] = []
        for row in asha_rows[-MAX_CSV_LINES_PER_ASHA:]:
            label = f"{row['head']} ({month_names.get(row['month'], row['month'])})"
            facts = [Fact("payment_status", row["stage"], EvidenceState.VERIFIED, "block_csv"),
                     Fact("block_stage", row["stage"], EvidenceState.VERIFIED, "block_csv")]
            if row["stage"] == "paid" and not row_is_flagged(row):
                facts.append(Fact("approved_amount", row["approved_amount"], EvidenceState.VERIFIED, "block_csv"))
                line = (f"आपके {label} के लिए ब्लॉक रिकॉर्ड में भुगतान हो चुका है: ₹{row['approved_amount']}। "
                        "यह ब्लॉक का अपना रिकॉर्ड है, बैंक की पुष्टि नहीं।")
            else:
                if row.get("source") == "v2":
                    line = f"आपके {label} की स्थिति ब्लॉक रिकॉर्ड में: {stage_words(row)}।"
                else:
                    line = f"आपके {label} का भुगतान अब ब्लॉक रिकॉर्ड में {stage_words(row)} चरण पर है।"
                claim = voucher_claim_line(row)
                if claim:
                    facts.append(Fact("claimed_amount", row["claimed_amount"], EvidenceState.VERIFIED, "block_csv"))
                    line = f"{line} {claim}"
                note = v2_note_line(row)
                if note:
                    line = f"{line} {note}"
            pairs.append((line, FactSet(tuple(facts))))
        lines = [line for line, _ in pairs]
        if is_demo_asha_id(asha_id):
            lines.insert(0, f"{BADGE_HI}: {NOTE_HI}।")  # a demo ASHA's notice is never mistaken for a real one
        text = "\n".join([*lines, NEXT_STEP])
        digest = hashlib.sha256(text.encode()).hexdigest()[:20]
        notices.append(Notice(asha_id, KIND_CSV, f"csv:{asha_id}:{digest}", text, FactSet(lines=tuple(pairs))))
    good, skipped = _only_valid(notices, skipped)
    return good, skipped, len(rows)


def preview(notices: list[Notice], skipped: list[Skipped], store: NoticeStore | None = None) -> dict[str, Any]:
    """What a queue call would do, with nothing stored. `already_queued` are skipped by dedupe."""
    existing = {row["dedupe_key"] for row in store.all()} if store else set()
    fresh = [n for n in notices if n.dedupe_key not in existing]
    reasons: dict[str, int] = defaultdict(int)
    for item in skipped:
        reasons[item.reason] += 1
    return {
        "will_queue": len(fresh),
        "already_queued": len(notices) - len(fresh),
        "asha_count": len({n.asha_id for n in fresh}),
        "skipped": dict(reasons),
        "sample": [{"asha_id": n.asha_id, "text": n.text} for n in fresh[:5]],
        "nothing_sent": True,
    }


def queue_notices(store: NoticeStore, notices: list[Notice], *, now: datetime | None = None) -> dict[str, int]:
    queued = sum(1 for notice in notices if store.queue(notice, now=now))
    return {"queued": queued, "already_queued": len(notices) - queued}


# --- sending ---------------------------------------------------------------------------------
def meta_client(settings: Settings) -> Any | None:
    """The Meta client, or None when credentials are absent (nothing is then sent)."""
    from .meta import MetaWhatsApp
    if not settings.meta_access_token or not settings.meta_phone_number_id:
        return None
    return MetaWhatsApp(settings.meta_access_token, settings.meta_phone_number_id, settings.meta_graph_version)


async def send_pending(settings: Settings, phones: Mapping[str, str], *, client: Any | None = None,
                       store: NoticeStore | None = None, voice: bool = True) -> dict[str, int]:
    """Send queued notices to the numbers given for this run (asha_id -> number). Never stores a number.

A number is used only if the registry bound exactly that number to that ASHA (`phone_mismatch`)."""
    from .whatsapp import _send_voice
    store = store or NoticeStore(settings.database_path)
    client = client if client is not None else meta_client(settings)
    wanted = {key.upper(): value for key, value in phones.items() if value}
    result = {"sent": 0, "failed": 0, "no_phone": 0, "no_credentials": 0, "phone_mismatch": 0}
    registry = AshaRegistry(settings.database_path, settings.session_salt)
    for row in store.pending():
        phone = wanted.get(row["asha_id"])
        if phone is None:
            result["no_phone"] += 1
            continue
        if registry.resolve_sender(phone) != row["asha_id"]:
            # a typo or swapped row must never send one ASHA's status to another person's phone
            logger.warning("notice not sent: number does not match the registry binding")
            result["phone_mismatch"] += 1
            continue
        if client is None:
            result["no_credentials"] += 1
            continue
        if hashlib.sha256(row["text"].encode()).hexdigest() != row["text_sha256"]:
            store.mark_failed(row["id"], "text changed after validation")
            result["failed"] += 1
            continue
        try:
            await client.send_text(phone, row["text"])
        except Exception as error:
            logger.warning("notice send failed: %s", type(error).__name__)
            store.mark_failed(row["id"], type(error).__name__)
            result["failed"] += 1
            continue
        store.mark_sent(row["id"])
        result["sent"] += 1
        if voice:
            await _send_voice(client, phone, row["text"])
    return result
