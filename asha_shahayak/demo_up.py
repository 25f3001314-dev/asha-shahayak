"""One-command demo: `bash scripts/run_demo.sh` (or `python -m asha_shahayak.cli demo-up`).

Everything lives in one directory (default ./demo_run): the SQLite database and `.env.demo`,
which holds the randomly generated demo secrets. Later runs reuse that file, so a restart or a
new terminal never loses the settings. Demo data and demo accounts are all in state ZZ.

The server is pointed at demo_run/app.sqlite3 unless the operator sets ASHA_DATABASE_PATH
on purpose. A platform database URL from the environment is always ignored here, so this
command can never write demo users into a real PostgreSQL database.
"""

import os
import secrets
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa

DEMO_DIR = "demo_run"
ENV_FILE = ".env.demo"
DEMO_STATE, DEMO_DISTRICT, DEMO_BLOCK = "ZZ", "DEMO-D1", "DEMO-B1"
LOGIN_USERNAME = "demo-moic"
# (username, role, extra fields, display name)
DEMO_USERS = (
    ("demo-moic", "moic", {}, "Demo MOIC"),
    ("demo-bcpm", "bcpm", {}, "Demo BCPM"),
    ("demo-bam", "bam", {}, "Demo Payment Officer (BAM)"),
    ("demo-asha1", "asha", {"asha_id": "DEMO-ASHA-001"}, "Demo ASHA 1"),
)
# Test numbers for the five demo ASHAs (stored only as salted hashes).
DEMO_PHONES = {f"DEMO-ASHA-00{n}": f"91980000000{n}" for n in range(1, 6)}
SECRET_NAMES = (
    "ASHA_AUTH_SECRET_KEY",
    "ASHA_SESSION_SALT",
    "ASHA_INTEGRATION_HASH_KEY",
    "ASHA_INTEGRATION_ENCRYPTION_KEYS",
    "ASHA_DEMO_LOGIN_PASSWORD",
)


@dataclass
class DemoRun:
    directory: Path
    database_path: str
    password: str
    created_secrets: bool
    story_loaded: bool
    users_created: list[str]


def _new_secret(name: str) -> str:
    if name == "ASHA_INTEGRATION_ENCRYPTION_KEYS":
        from cryptography.fernet import Fernet

        return Fernet.generate_key().decode()
    if name == "ASHA_DEMO_LOGIN_PASSWORD":
        return secrets.token_urlsafe(12)  # 16 characters, above the 12 minimum
    return secrets.token_urlsafe(48)


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    return values


def load_or_create_secrets(directory: Path) -> tuple[dict[str, str], bool]:
    """Reuse the demo secrets if the file has them all; otherwise generate only the missing ones."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ENV_FILE
    values = read_env_file(path)
    missing = [name for name in SECRET_NAMES if not values.get(name)]
    if missing:
        for name in missing:
            values[name] = _new_secret(name)
        body = "# Demo-only secrets, generated randomly. Do not commit or reuse elsewhere.\n"
        body += "".join(f"{name}={values[name]}\n" for name in SECRET_NAMES)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
    return {name: values[name] for name in SECRET_NAMES}, bool(missing)


def apply_environment(values: dict[str, str], directory: Path) -> str:
    """Export the demo settings into this process (and so into the server it starts)."""
    # Never replace a value the host already set (for example the real ASHA_SESSION_SALT on Render):
    # changing the salt would stop every registered phone number from matching.
    for name, value in values.items():
        os.environ.setdefault(name, value)
    os.environ["ASHA_COOKIE_SECURE"] = "false"  # plain http (localhost or a forwarded port)
    os.environ["ASHA_DEMO_ENABLED"] = "true"
    os.environ.setdefault("ASHA_DEMO_OPEN_CHAT", "true")  # the chat needs no sign-in in the demo
    os.environ.setdefault("ASHA_DEMO_MODE", "1")  # serial-number demo rates for the printed form
    os.environ["ASHA_DEMO_LOGIN_USERNAME"] = LOGIN_USERNAME
    # Never write into a real platform database: only an explicit ASHA_DATABASE_PATH is honoured.
    os.environ["ASHA_DATABASE_URL"] = ""
    os.environ["DATABASE_URL"] = ""
    os.environ.setdefault("ASHA_DATABASE_PATH", str(directory.resolve() / "app.sqlite3"))
    return os.environ["ASHA_DATABASE_PATH"]


def prepare(directory: Path) -> DemoRun:
    """Create/reuse secrets, migrate, load the demo story once, create the demo users."""
    from .auth.passwords import verify_password
    from .auth.service import AuthService
    from .config import get_settings
    from .db.engine import run_migrations, session_scope
    from .db.enums import Role
    from .db.models import User, Worker
    from .government_integration.core.crypto import SecretBox
    from .government_integration.demo_story import build_demo_story
    from .registry import AshaRegistry

    values, created = load_or_create_secrets(directory)
    database_path = apply_environment(values, directory)
    get_settings.cache_clear()
    settings = get_settings()
    run_migrations(settings, "head")

    story_loaded = False
    with session_scope(settings) as db:
        has_story = db.scalar(sa.select(sa.func.count()).select_from(Worker).where(
            Worker.state_code == DEMO_STATE, Worker.asha_id == "DEMO-ASHA-001")) > 0
        if not has_story:
            build_demo_story(db, settings, SecretBox(settings), state_code=DEMO_STATE,
                             district_code=DEMO_DISTRICT, block_code=DEMO_BLOCK)
            story_loaded = True

    password = values["ASHA_DEMO_LOGIN_PASSWORD"]
    users_created: list[str] = []
    with session_scope(settings) as db:
        service = AuthService(db, settings)
        for username, role, extra, display in DEMO_USERS:
            user = db.scalar(sa.select(User).where(User.username == username))
            if user is None:
                service.create_user(username=username, password=password, role=Role(role),
                                    display_name=display, state_code=DEMO_STATE,
                                    district_code=DEMO_DISTRICT, block_code=DEMO_BLOCK, **extra)
                users_created.append(username)
            elif (user.state_code or "").upper() == DEMO_STATE and not verify_password(password, user.password_hash):
                # demo_run/.env.demo was recreated while the database was kept: re-key the demo
                # account (ZZ only) so the printed password works.
                user.password_hash = service._hash(password)
                user.failed_login_count = 0
                user.locked_until = None
                users_created.append(f"{username} (password reset)")

    registry = AshaRegistry(settings.database_path, settings.session_salt)
    for asha_id, phone in DEMO_PHONES.items():
        registry.import_csv(f"asha_id,phone_number\n{asha_id},{phone}\n".encode())
        registry.bind_sender(asha_id, phone)
    return DemoRun(directory, database_path, password, created, story_loaded, users_created)


def banner(run: DemoRun, port: int) -> str:
    return "\n".join([
        "",
        "MOIC Portal demo is starting. Demo data only; nothing here is a real payment.",
        f"  Sign-in page : http://localhost:{port}/dashboard/login   (in Codespaces: open the forwarded port {port})",
        f"  Username     : {LOGIN_USERNAME}   Password: {run.password}   (the form is pre-filled)",
        f"  Settings     : {run.directory / ENV_FILE} (reused on every restart)",
        f"  Database     : {run.database_path}",
        "  Other demo users: demo-bcpm, demo-asha1 (same password)",
        "",
    ])


def serve(bind: str, port: int) -> None:
    """Replace this process with the server; it inherits the exported demo settings."""
    command = [sys.executable, "-m", "uvicorn", "asha_shahayak.api:app", "--host", bind, "--port", str(port)]
    os.execvp(command[0], command)
