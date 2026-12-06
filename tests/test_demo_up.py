"""The one-command demo launcher (everything except actually starting uvicorn)."""

import os
import stat

import pytest
import sqlalchemy as sa

from asha_shahayak import demo_up
from asha_shahayak.cli import main
from asha_shahayak.config import get_settings
from asha_shahayak.db.engine import dispose_engines, session_scope
from asha_shahayak.db.models import User, Worker
from asha_shahayak.demo_login import demo_login_prefill


@pytest.fixture
def clean_env(monkeypatch):
    """prepare() exports settings into os.environ; give each test its own copy."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASHA_") and k != "DATABASE_URL"}
    monkeypatch.setattr(os, "environ", env)
    yield env
    get_settings.cache_clear()
    dispose_engines()


def test_secrets_are_random_private_and_reused(tmp_path):
    first, created = demo_up.load_or_create_secrets(tmp_path)
    again, created_again = demo_up.load_or_create_secrets(tmp_path)
    assert created and not created_again and first == again
    assert set(first) == set(demo_up.SECRET_NAMES)
    assert len(first["ASHA_AUTH_SECRET_KEY"]) >= 32 and len(first["ASHA_DEMO_LOGIN_PASSWORD"]) >= 12
    assert stat.S_IMODE((tmp_path / ".env.demo").stat().st_mode) == 0o600
    other, _ = demo_up.load_or_create_secrets(tmp_path / "other")
    assert other["ASHA_AUTH_SECRET_KEY"] != first["ASHA_AUTH_SECRET_KEY"]
    from cryptography.fernet import Fernet

    Fernet(first["ASHA_INTEGRATION_ENCRYPTION_KEYS"].encode())  # a valid key


def test_only_missing_secrets_are_generated(tmp_path):
    first, _ = demo_up.load_or_create_secrets(tmp_path)
    lines = [line for line in (tmp_path / ".env.demo").read_text().splitlines() if "SESSION_SALT" not in line]
    (tmp_path / ".env.demo").write_text("\n".join(lines) + "\n")
    second, created = demo_up.load_or_create_secrets(tmp_path)
    assert created and second["ASHA_AUTH_SECRET_KEY"] == first["ASHA_AUTH_SECRET_KEY"]
    assert second["ASHA_SESSION_SALT"] != first["ASHA_SESSION_SALT"]


def test_environment_is_demo_only_and_ignores_a_platform_database_url(tmp_path, clean_env):
    clean_env["ASHA_DATABASE_URL"] = "postgresql+psycopg://real:secret@prod/db"
    clean_env["DATABASE_URL"] = "postgresql+psycopg://real:secret@prod/db"
    values, _ = demo_up.load_or_create_secrets(tmp_path)
    path = demo_up.apply_environment(values, tmp_path)
    assert path == str(tmp_path.resolve() / "app.sqlite3")
    assert clean_env["ASHA_DATABASE_URL"] == "" and clean_env["DATABASE_URL"] == ""
    assert clean_env["ASHA_COOKIE_SECURE"] == "false" and clean_env["ASHA_DEMO_ENABLED"] == "true"
    assert clean_env["ASHA_DEMO_LOGIN_USERNAME"] == "demo-moic"


def test_an_explicit_database_path_is_honoured(tmp_path, clean_env):
    clean_env["ASHA_DATABASE_PATH"] = str(tmp_path / "mine.sqlite3")
    values, _ = demo_up.load_or_create_secrets(tmp_path)
    assert demo_up.apply_environment(values, tmp_path) == str(tmp_path / "mine.sqlite3")


def _state(run_dir):
    settings = get_settings()
    with session_scope(settings) as db:
        users = sorted(db.scalars(sa.select(User.username)))
        workers = db.scalar(sa.select(sa.func.count()).select_from(Worker))
        events = db.scalar(sa.text("SELECT count(*) FROM payment_event_details"))
    return users, workers, events


def test_prepare_builds_everything_and_is_idempotent(tmp_path, clean_env):
    run = demo_up.prepare(tmp_path / "demo_run")
    assert run.created_secrets and run.story_loaded
    assert run.users_created == ["demo-moic", "demo-bcpm", "demo-anm", "demo-asha1"]
    before = _state(tmp_path)
    assert {"demo-moic", "demo-bcpm", "demo-anm", "demo-asha1"} <= set(before[0]) and before[1] >= 5

    again = demo_up.prepare(tmp_path / "demo_run")
    assert not again.created_secrets and not again.story_loaded and again.users_created == []
    assert again.password == run.password
    assert _state(tmp_path) == before  # nothing duplicated

    settings = get_settings()
    assert settings.demo_enabled and demo_login_prefill(settings) == {
        "username": "demo-moic", "password": run.password}
    assert (tmp_path / "demo_run" / "app.sqlite3").exists()


def test_a_recreated_secrets_file_resets_only_the_demo_passwords(tmp_path, clean_env):
    run = demo_up.prepare(tmp_path / "demo_run")
    (tmp_path / "demo_run" / ".env.demo").unlink()
    again = demo_up.prepare(tmp_path / "demo_run")
    assert again.password != run.password and again.created_secrets
    assert all("password reset" in name for name in again.users_created) and len(again.users_created) == 4
    from asha_shahayak.auth.passwords import verify_password

    with session_scope(get_settings()) as db:
        user = db.scalar(sa.select(User).where(User.username == "demo-moic"))
        assert verify_password(again.password, user.password_hash)


def test_a_non_demo_account_with_a_demo_name_is_never_touched(tmp_path, clean_env):
    demo_up.prepare(tmp_path / "demo_run")
    from asha_shahayak.auth.passwords import hash_password

    with session_scope(get_settings()) as db:
        user = db.scalar(sa.select(User).where(User.username == "demo-bcpm"))
        user.state_code = "UP"
        user.password_hash = hash_password("a-real-password-1", n=2**10, r=8, p=1)
        original = user.password_hash
    (tmp_path / "demo_run" / ".env.demo").unlink()
    demo_up.prepare(tmp_path / "demo_run")
    with session_scope(get_settings()) as db:
        assert db.scalar(sa.select(User.password_hash).where(User.username == "demo-bcpm")) == original


def test_cli_demo_up_prepare_only_prints_the_login(tmp_path, clean_env, capsys):
    assert main(["demo-up", "--dir", str(tmp_path / "d"), "--prepare-only", "--port", "9123"]) == 0
    out = capsys.readouterr().out
    password = demo_up.read_env_file(tmp_path / "d" / ".env.demo")["ASHA_DEMO_LOGIN_PASSWORD"]
    assert "demo-moic" in out and password in out and ":9123/dashboard/login" in out


def test_the_launcher_turns_photo_claims_on_with_the_offline_reader(tmp_path, clean_env):
    demo_up.prepare(tmp_path / "demo_run")
    settings = get_settings()
    assert settings.photo_claims_enabled and settings.demo_mode and settings.doc_reader == "mock"
    from asha_shahayak.claims_intake.readers import build_reader

    assert build_reader(settings).name == "mock"


def test_an_operator_choice_of_reader_is_kept(tmp_path, clean_env):
    clean_env["ASHA_DOC_READER"] = "sarvam"
    demo_up.prepare(tmp_path / "demo_run")
    assert get_settings().doc_reader == "sarvam"


def test_demo_asha_claims_can_be_verified_by_the_demo_anm_and_bcpm(tmp_path, clean_env):
    demo_up.prepare(tmp_path / "demo_run")
    with session_scope(get_settings()) as db:
        anm = db.scalar(sa.select(User.id).where(User.username == "demo-anm"))
        bcpm = db.scalar(sa.select(User.id).where(User.username == "demo-bcpm"))
        workers = db.scalars(sa.select(Worker).where(Worker.asha_id.like("DEMO-ASHA-%"))).all()
        assert workers and all(w.assigned_anm_user_id == anm and w.assigned_bcpm_user_id == bcpm for w in workers)
