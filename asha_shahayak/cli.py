"""Operator commands:  python -m asha_shahayak.cli <command>

  migrate [--revision head]   apply database migrations
  current                     show the database's migration revision
  create-user ...             create a user (the password is prompted for, never an argument)
  retention [--dry-run]       enforce the data-retention policy now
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

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
