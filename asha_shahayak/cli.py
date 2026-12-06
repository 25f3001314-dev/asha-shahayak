"""Operator commands:  python -m asha_shahayak.cli <command>

  migrate [--revision head]   apply database migrations
  current                     show the database's migration revision
  create-user ...             create a user (the password is prompted for, never an argument)
  retention [--dry-run]       enforce the data-retention policy now
  demo-story [--state ZZ]     build example worker journeys (badged "डेमो डेटा", never a payment)
  demo-register --phone N     bind a demo ASHA (DEMO-ASHA-*) to a test phone so WhatsApp replies can be tried
  demo-up [--prepare-only]    one command: secrets, database, demo data, demo users, then the server
  demo-fast-forward           move demo claims through the ANM and BCPM steps (real checks, SYNTHETIC mark)
  rate-card-draft IMAGE...    draft rate card from form photos (every row verified=false)
  rate-card-verify --serial A5 --source "..."   mark draft rows verified, with a source reference
  demo-ask --phone N "text"   print the reply the WhatsApp bot would give (no Meta, nothing is sent)
"""

import argparse
import getpass
import json
import os
import sys

from alembic import command

from .auth.service import AuthService
from .auth.tokens import auth_is_configured
from .config import get_settings
from .db.engine import resolve_database_url, run_migrations, session_scope
from .db.enums import Role
from .migrations import alembic_config
from .retention import run_retention


def _read_password(prompt: bool = True) -> str:
    # An environment variable allows scripted use without the password appearing in `ps`.
    from_env = os.environ.get("ASHA_NEW_USER_PASSWORD")
    if from_env:
        return from_env
    if not prompt or not sys.stdin.isatty():
        raise SystemExit("set ASHA_NEW_USER_PASSWORD, or run interactively to be prompted")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        raise SystemExit("passwords do not match")
    return first


def _migrate(args: argparse.Namespace) -> int:
    settings = get_settings()
    run_migrations(settings, args.revision)
    url = resolve_database_url(settings)
    print(f"migrated to {args.revision} ({url.split('@')[-1]})")  # never print credentials
    return 0


def _current(_: argparse.Namespace) -> int:
    command.current(alembic_config(get_settings()), verbose=True)
    return 0


def _create_user(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not auth_is_configured(settings):
        raise SystemExit("set ASHA_AUTH_SECRET_KEY (at least 32 characters) first")
    password = _read_password()
    with session_scope(settings) as db:
        try:
            user = AuthService(db, settings).create_user(
                username=args.username,
                password=password,
                role=Role(args.role),
                display_name=args.display_name,
                state_code=args.state,
                district_code=args.district,
                block_code=args.block,
                asha_id=args.asha_id,
            )
        except ValueError as error:
            raise SystemExit(f"cannot create user: {error}") from error
    print(f"created {user.role} user {user.username} ({user.id})")
    return 0


def _retention(args: argparse.Namespace) -> int:
    report = run_retention(get_settings(), dry_run=args.dry_run)
    print(json.dumps(report.as_dict(), indent=2))
    return 0


def _demo_story(args: argparse.Namespace) -> int:
    # Imported here: the integration layer needs the encryption settings, other commands do not.
    from .government_integration.core.crypto import CryptoUnavailable, SecretBox
    from .government_integration.demo_story import DemoStoryRefused, build_demo_story

    settings = get_settings()
    try:
        box = SecretBox(settings)
    except CryptoUnavailable as error:
        raise SystemExit("set ASHA_INTEGRATION_ENCRYPTION_KEYS first (the ledger keeps payloads encrypted)") from error
    try:
        with session_scope(settings) as db:
            result = build_demo_story(db, settings, box, state_code=args.state,
                                      allow_non_demo_state=args.allow_non_demo_state,
                                      district_code=args.district, block_code=args.block)
    except DemoStoryRefused as error:
        raise SystemExit(f"demo story refused: {error}") from error
    print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False))
    return 0


DEMO_ASHA_PREFIX = "DEMO-ASHA-"


def _demo_register(args: argparse.Namespace) -> int:
    """Demo only: register a demo ASHA ID against a test phone, exactly as the bot's own
    registration does. Only DEMO-ASHA-* IDs are accepted. The registry keeps a hash, not the number."""
    from .registry import AshaRegistry

    settings = get_settings()
    asha_id = args.asha_id.strip().upper()
    if not asha_id.startswith(DEMO_ASHA_PREFIX):
        raise SystemExit(f"only demo IDs starting with {DEMO_ASHA_PREFIX} can be registered here")
    if not settings.session_salt:
        raise SystemExit("set ASHA_SESSION_SALT first (the registry stores only a salted hash of the phone)")
    registry = AshaRegistry(settings.database_path, settings.session_salt)
    registry.import_csv(f"asha_id,phone_number\n{asha_id},{args.phone}\n".encode())
    if not registry.bind_sender(asha_id, args.phone):
        raise SystemExit("this demo ASHA ID is already bound to a different phone")
    print(f"{asha_id} is now bound to the given test phone (only a hash is stored)")
    return 0


def _demo_ask(args: argparse.Namespace) -> int:
    """Demo only: the same reply code the WhatsApp webhook uses, run locally. Nothing is sent."""
    from .factset import FactSet
    from .validator import safe_fallback, validate_reply
    from .whatsapp import FORMAT_HINT, reply_context_for_text

    settings = get_settings()
    try:
        reply, facts = reply_context_for_text(args.text, "DEMO-LOCAL", settings, args.phone)
    except Exception:  # the webhook answers with the same hint when a message cannot be understood
        reply, facts = FORMAT_HINT, FactSet()
    ok, _reasons = validate_reply(reply, facts or FactSet())
    print(reply if ok else safe_fallback("DEMO-LOCAL"))
    return 0


def _demo_up(args: argparse.Namespace) -> int:
    from pathlib import Path

    from . import demo_up

    try:
        run = demo_up.prepare(Path(args.dir))
    except Exception as error:  # a clear one-line failure beats a traceback for a demo operator
        raise SystemExit(f"demo-up failed: {error}") from error
    print(demo_up.banner(run, args.port), flush=True)
    if not args.prepare_only:
        demo_up.serve(args.bind, args.port)
    return 0


def _demo_fast_forward(args: argparse.Namespace) -> int:
    """Demo only: do the ANM and BCPM steps with the demo accounts so the claim reaches the MOIC.
    Uses the same transition as the real officers; nothing is skipped or loosened."""
    from . import demo_up

    settings = get_settings()
    if not settings.demo_mode:
        raise SystemExit("demo-fast-forward needs ASHA_DEMO_MODE=1 (the demo launcher sets it)")
    try:
        taken = demo_up.fast_forward(settings, args.claim, "anm" if args.anm_only else "bcpm")
    except RuntimeError as error:
        raise SystemExit(f"demo-fast-forward failed: {error}") from error
    print(json.dumps({"mark": "SYNTHETIC / डेमो", "steps": taken}, indent=2, ensure_ascii=False))
    return 0


def _rate_card_draft(args: argparse.Namespace) -> int:
    from .claims_intake import rate_card
    from .claims_intake.readers import ReaderError, build_reader

    try:
        reader = build_reader(get_settings())
        rows = rate_card.draft_from_images(args.images, reader)
        rate_card.write_draft(args.output, rows, force=args.force)
    except (ReaderError, rate_card.RateCardError, OSError) as error:
        raise SystemExit(f"rate-card-draft: {error}") from error
    print(json.dumps({"rows": len(rows), "output": args.output, "all_verified": False}))
    return 0


def _rate_card_verify(args: argparse.Namespace) -> int:
    from .claims_intake import rate_card

    try:
        count = rate_card.verify_rows(args.file, args.serial, args.source)
    except (rate_card.RateCardError, OSError) as error:
        raise SystemExit(f"rate-card-verify: {error}") from error
    print(json.dumps({"verified": count, "source": args.source.strip()}))
    return 0


def _delay_alerts(args: argparse.Namespace) -> int:
    from .notices import NoticeStore, delay_alerts, preview, queue_notices

    settings = get_settings()
    notices, skipped = delay_alerts(settings, principal=None)
    store = NoticeStore(settings.database_path)
    result = {**queue_notices(store, notices), "nothing_sent": True} if args.queue else preview(notices, skipped, store)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _send_notices(args: argparse.Namespace) -> int:
    import asyncio
    import csv as csv_module

    from .notices import meta_client, send_pending

    settings = get_settings()
    with open(args.phones_csv, encoding="utf-8-sig", newline="") as handle:
        phones = {(row.get("asha_id") or "").strip().upper(): (row.get("phone_number") or "").strip()
                  for row in csv_module.DictReader(handle)}
    if meta_client(settings) is None:
        print("Meta credentials are not set: nothing will be sent, notices stay queued.", file=sys.stderr)
    result = asyncio.run(send_pending(settings, phones))
    print(json.dumps(result, indent=2))
    return 0


def _purge_notices(args: argparse.Namespace) -> int:
    from .notices import NoticeStore

    settings = get_settings()
    removed = NoticeStore(settings.database_path).purge(args.days)
    print(json.dumps({"purged": removed, "older_than_days": args.days}))
    return 0


def rate_card_default() -> str:
    from .claims_intake.rate_card import DEFAULT_DRAFT

    return DEFAULT_DRAFT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="asha-admin", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    migrate = sub.add_parser("migrate", help="apply database migrations")
    migrate.add_argument("--revision", default="head")
    migrate.set_defaults(func=_migrate)

    sub.add_parser("current", help="show the migration revision").set_defaults(func=_current)

    create = sub.add_parser("create-user", help="create a user account")
    create.add_argument("--username", required=True)
    create.add_argument("--role", required=True, choices=[r.value for r in Role])
    create.add_argument("--display-name")
    create.add_argument("--state")
    create.add_argument("--district")
    create.add_argument("--block")
    create.add_argument("--asha-id", help="required for the asha role")
    create.set_defaults(func=_create_user)

    retention = sub.add_parser("retention", help="enforce the retention policy")
    retention.add_argument("--dry-run", action="store_true", help="count, change nothing")
    retention.set_defaults(func=_retention)

    demo = sub.add_parser("demo-story", help="build example worker journeys (demo data, never a payment)")
    demo.add_argument("--state", default="ZZ", help="the demo state (default ZZ)")
    demo.add_argument("--allow-non-demo-state", action="store_true",
                      help="write the demo workers to another state on purpose")
    demo.add_argument("--district", default="DEMO-D1")
    demo.add_argument("--block", default="DEMO-B1")
    demo.set_defaults(func=_demo_story)

    register = sub.add_parser("demo-register", help="bind a demo ASHA (DEMO-ASHA-*) to a test phone")
    register.add_argument("--phone", required=True, help="a test number; stored only as a salted hash")
    register.add_argument("--asha-id", default="DEMO-ASHA-001")
    register.set_defaults(func=_demo_register)

    ask = sub.add_parser("demo-ask", help="print the WhatsApp bot's reply to a message (nothing is sent)")
    ask.add_argument("--phone", required=True)
    ask.add_argument("text")
    ask.set_defaults(func=_demo_ask)

    up = sub.add_parser("demo-up", help="one command: demo secrets, database, demo data and users, then the server")
    up.add_argument("--dir", default="demo_run", help="folder for the database and .env.demo (default demo_run)")
    up.add_argument("--bind", default="0.0.0.0", help="0.0.0.0 so Codespaces port forwarding works")
    up.add_argument("--port", type=int, default=8000)
    up.add_argument("--prepare-only", action="store_true", help="do everything except start the server")
    up.set_defaults(func=_demo_up)

    alerts = sub.add_parser("delay-alerts", help="find delayed claims of WhatsApp-registered ASHAs (preview; --queue stores)")
    alerts.add_argument("--queue", action="store_true", help="put the alerts in the outbox (nothing is sent)")
    alerts.set_defaults(func=_delay_alerts)

    send = sub.add_parser("send-notices", help="send queued notices to the numbers in a CSV (asha_id, phone_number)")
    send.add_argument("--phones-csv", required=True, help="read for this run only, never stored")
    send.set_defaults(func=_send_notices)

    purge = sub.add_parser("purge-notices", help="delete sent and failed notices older than N days (queued stay)")
    purge.add_argument("--days", type=int, default=90)
    purge.set_defaults(func=_purge_notices)

    fast = sub.add_parser("demo-fast-forward", help="demo only: ANM and BCPM steps via the demo accounts")
    fast.add_argument("--claim", help="one claim number (default: every waiting demo claim)")
    fast.add_argument("--anm-only", action="store_true", help="stop after the ANM step")
    fast.set_defaults(func=_demo_fast_forward)

    draft = sub.add_parser("rate-card-draft", help="draft rate card from photos of the form (untested on real photos)")
    draft.add_argument("images", nargs="+", help="image or PDF paths of the form pages")
    draft.add_argument("--output", default=rate_card_default())
    draft.add_argument("--force", action="store_true", help="overwrite a draft that has verified rows")
    draft.set_defaults(func=_rate_card_draft)

    verify = sub.add_parser("rate-card-verify", help="admin: mark draft rate rows verified, with a source")
    verify.add_argument("--file", default=rate_card_default())
    verify.add_argument("--serial", action="append", required=True, help="e.g. A5 (repeat for more)")
    verify.add_argument("--source", required=True, help="where the rate is officially printed (order, circular)")
    verify.set_defaults(func=_rate_card_verify)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
