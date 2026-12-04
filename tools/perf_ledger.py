"""Bulk-import synthetic payment events and time the timeline queries.

Development tool, not part of the application. It writes ONLY synthetic data (marked mock, never
authoritative) into the database named by ASHA_DATABASE_URL, or into a fresh SQLite file when that is
unset. It never contacts anything.

    .venv/bin/python tools/perf_ledger.py [--events 10000] [--claims 500]

Run it against PostgreSQL by pointing ASHA_DATABASE_URL at a scratch schema or database.
"""

import argparse
import os
import statistics
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography.fernet import Fernet  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from asha_shahayak.config import Settings  # noqa: E402
from asha_shahayak.db import models  # noqa: E402
from asha_shahayak.db.engine import ensure_schema, get_engine  # noqa: E402
from asha_shahayak.db.enums import LedgerEventType, SourceMode  # noqa: E402
from asha_shahayak.government_integration.access import StateScope  # noqa: E402
from asha_shahayak.government_integration.core import SecretBox  # noqa: E402
from asha_shahayak.government_integration.tracking import EventStore, ObservedEvent, build_timeline  # noqa: E402
from asha_shahayak.government_integration.tracking.payment_timeline import claim_events  # noqa: E402

TYPES = [LedgerEventType.ACTIVITY_REPORTED, LedgerEventType.CLAIM_SUBMITTED, LedgerEventType.CLAIM_VERIFIED,
         LedgerEventType.CLAIM_APPROVED, LedgerEventType.PAYMENT_PROCESSING]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=10_000)
    parser.add_argument("--claims", type=int, default=500)
    args = parser.parse_args()
    url = os.environ.get("ASHA_DATABASE_URL")
    values = dict(auth_secret_key="perf-" + "x" * 40, session_salt="perf", integration_hash_key="perf",
                  integration_encryption_keys=Fernet.generate_key().decode(), _env_file=None)
    values.update(database_url=url) if url else values.update(
        database_path=str(Path(tempfile.mkdtemp()) / "perf.sqlite3"))
    settings = Settings(**values)
    ensure_schema(settings)
    scope, box = StateScope.for_state("UP"), SecretBox(settings)
    engine = get_engine(settings)
    print(f"database: {engine.dialect.name}; events: {args.events}; claims: {args.claims}")

    with Session(engine) as db:
        worker = models.Worker(full_name="Synthetic Worker", asha_id=f"PERF-{uuid.uuid4().hex[:8]}", state_code="UP")
        db.add(worker)
        db.flush()
        claims = []
        for i in range(args.claims):
            claim = models.Claim(claim_number=f"PERF-{uuid.uuid4().hex[:8]}-{i}", worker_id=worker.id, state_code="UP",
                                 period_year=2026, period_month=3, claim_source="asha_submitted")
            db.add(claim)
            claims.append(claim)
        db.commit()
        claim_numbers = [(c.id, c.claim_number) for c in claims]

        store = EventStore(db, scope, box, settings)
        start = datetime(2026, 4, 1, tzinfo=timezone.utc)
        t0 = time.perf_counter()
        for n in range(args.events):
            _, number = claim_numbers[n % len(claim_numbers)]
            store.record(ObservedEvent(
                external_system="bank_response", source_mode=SourceMode.MOCK, event_type=TYPES[n % len(TYPES)],
                external_event_id=f"perf-{n}", claim_ref=number, amount_paise=30000,
                source_timestamp=start + timedelta(seconds=n), raw={"n": n}), actor_identity="perf",
                now=start + timedelta(seconds=n))
            if n % 500 == 499:
                db.commit()
        db.commit()
        elapsed = time.perf_counter() - t0
        print(f"bulk import: {args.events} events in {elapsed:.2f}s ({args.events / elapsed:.0f} events/s)")

        def timed(label: str, fn, repeat: int) -> None:
            samples = []
            for i in range(repeat):
                t = time.perf_counter()
                fn(claim_numbers[(i * 7) % len(claim_numbers)][0])
                samples.append((time.perf_counter() - t) * 1000)
            samples.sort()
            print(f"{label}: median {statistics.median(samples):.1f} ms, p95 {samples[int(len(samples) * .95) - 1]:.1f} ms "
                  f"(n={repeat}, {args.events // args.claims} events per claim)")

        timed("claim_events (query only)", lambda cid: claim_events(db, scope, cid), 100)
        timed("build_timeline (claim)", lambda cid: build_timeline(db, scope, cid), 100)


if __name__ == "__main__":
    main()
