"""Phase 9 security (marker `govint`): rate limiting, the inbound webhook endpoint, retention of raw
payloads, and the rule that no personal data reaches a language or speech service. Synthetic only."""

import ast
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

import asha_shahayak.government_integration as gi_package
from asha_shahayak.api import app
from asha_shahayak.config import get_settings
from asha_shahayak.db import models
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import ConnectorStatus, CredentialKind, Role, SourceMode
from asha_shahayak.government_integration.core import CredentialManager, SecretBox, sign_request
from asha_shahayak.government_integration.rate_limit import LIMITER, RateLimiter
from asha_shahayak.government_integration.retention import purge_expired_raw_payloads
from asha_shahayak.government_integration.service import ConnectorService
from asha_shahayak.retention import run_retention
from tests.conftest import make_settings
from tests.test_database_foundation import make_user
from tests.test_government_integration import box, cfg  # noqa: F401  (fixtures)
from tests.test_government_systems import BASE, UP, seed, sign_in

pytestmark = pytest.mark.govint

HOOK_PATH = "/api/v1/integration/webhooks/UP/pfms_feed"
SECRET = "hook-secret-synthetic"
BODY = json.dumps({"events": [{
    "external_event_id": "W-1", "event_type": "payment_success", "claim_number": "CLM-NONE",
    "transaction_reference": "UTR-W", "amount_paise": 30000, "occurred_at": "2026-04-12T10:00:00+05:30"}]}).encode()


@pytest.fixture(autouse=True)
def _fresh_limiter():
    LIMITER.reset()
    yield
    LIMITER.reset()


# --- the limiter ----------------------------------------------------------------------------------
def test_sliding_window_limits_per_caller_and_recovers():
    now = [0.0]
    limiter = RateLimiter(clock=lambda: now[0])
    assert [limiter.allow("b", "a", 3) for _ in range(3)] == [None, None, None]
    wait = limiter.allow("b", "a", 3)
    assert wait is not None and 0 < wait <= 60
    assert limiter.allow("b", "other-caller", 3) is None  # another caller is unaffected
    assert limiter.allow("other-bucket", "a", 3) is None  # and so is another bucket
    now[0] = 61
    assert limiter.allow("b", "a", 3) is None  # the window slid past the old calls


def test_a_limit_of_zero_turns_the_limiter_off():
    limiter = RateLimiter()
    assert all(limiter.allow("b", "a", 0) is None for _ in range(500))


# --- the HTTP endpoints ----------------------------------------------------------------------------
@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path, integration_encryption_keys=Fernet.generate_key().decode(),
                         integration_hash_key="test-hash-key", integration_rate_limit_per_minute=1000)


@pytest.fixture
async def client(settings):
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.clear()


def make_live_connector(settings, *, status=ConnectorStatus.SANDBOX_CONNECTED):
    """A LIVE connector authorised on paper and with a webhook secret (synthetic)."""
    with session_scope(settings) as db:
        user = make_user(db, "state_officer")
        service = ConnectorService(db, UP)
        row = service.create("pfms_feed", "Synthetic feed", SourceMode.LIVE,
                             initial_status=ConnectorStatus.AUTHORIZATION_PENDING)
        service.record_authorization(row, "SYNTHETIC-AUTH-1", user.id)
        service.transition(row, ConnectorStatus.CONFIGURED, reason="test")
        if status is ConnectorStatus.SANDBOX_CONNECTED:
            service.transition(row, ConnectorStatus.SANDBOX_CONNECTED, reason="synthetic sandbox test")
        CredentialManager(db, SecretBox(settings), UP).store(
            row.id, "webhook_secret", CredentialKind.HMAC_SECRET, secret=SECRET)


def signed(body: bytes, nonce: str, *, path=HOOK_PATH, secret=SECRET, now=None) -> dict[str, str]:
    return sign_request(secret.encode(), "POST", path, body, nonce=nonce, now=now).as_headers()


async def post_hook(client, body=BODY, **kwargs):
    return await client.post(HOOK_PATH, content=body, headers=signed(body, uuid.uuid4().hex, **kwargs))


def ledger_rows(settings) -> int:
    with session_scope(settings) as db:
        return db.scalar(sa.select(sa.func.count()).select_from(models.PaymentEventLedger))


async def test_a_signed_webhook_is_accepted_once_and_a_replay_is_refused(client, settings):
    make_live_connector(settings)
    body, headers = BODY, signed(BODY, "nonce-1")
    first = await client.post(HOOK_PATH, content=body, headers=headers)
    assert first.status_code == 200 and first.json() == {"accepted": 1, "duplicates": 0, "rejected": 0}
    replay = await client.post(HOOK_PATH, content=body, headers=headers)
    assert replay.status_code == 401 and "already received" in replay.json()["detail"]
    redelivery = await post_hook(client)  # same event, new nonce: nothing added
    assert redelivery.json() == {"accepted": 0, "duplicates": 1, "rejected": 0}
    assert ledger_rows(settings) == 1


async def test_unauthenticated_webhook_refusals_are_identical_and_store_nothing(client, settings):
    make_live_connector(settings)
    wrong_secret = await post_hook(client, secret="not-the-secret")
    wrong_path = await client.post(HOOK_PATH, content=BODY, headers=signed(BODY, "n2", path="/other"))
    tampered = await client.post(HOOK_PATH, content=BODY + b" ", headers=signed(BODY, "n3"))
    stale = await post_hook(client, now=datetime.now(timezone.utc) - timedelta(hours=1))
    no_headers = await client.post(HOOK_PATH, content=BODY)
    unknown = await client.post("/api/v1/integration/webhooks/UP/nope", content=BODY, headers=signed(BODY, "n4"))
    other_state = await client.post("/api/v1/integration/webhooks/RJ/pfms_feed", content=BODY, headers=signed(BODY, "n5"))
    for response in (wrong_secret, wrong_path, tampered, stale, no_headers, unknown, other_state):
        assert response.status_code == 401, response.text
        assert SECRET not in response.text and "Traceback" not in response.text
    assert ledger_rows(settings) == 0
    with session_scope(settings) as db:
        assert db.scalars(sa.select(models.IntegrationWebhookEvent.status)).all() == []  # nothing unauthenticated is stored
    assert len({r.text for r in (wrong_secret, wrong_path, tampered, stale, no_headers, unknown, other_state)}) == 1


async def test_a_connector_that_is_not_connected_does_not_accept_webhooks(client, settings):
    make_live_connector(settings, status=ConnectorStatus.CONFIGURED)
    response = await post_hook(client)
    assert response.status_code == 401 and ledger_rows(settings) == 0
    with_secret = await post_hook(client, secret="not-the-secret")
    assert response.text == with_secret.text  # same answer as a bad signature: no connector status oracle


async def test_a_disabled_connector_does_not_accept_webhooks_even_if_its_status_says_connected(client, settings):
    make_live_connector(settings)
    with session_scope(settings) as db:
        db.execute(sa.update(models.IntegrationConnector).values(enabled=False))
    response = await post_hook(client)
    assert response.status_code == 401 and ledger_rows(settings) == 0


async def test_an_oversized_webhook_body_is_refused(client, settings):
    make_live_connector(settings)
    big = b"{" + b" " * (300 * 1024) + b"}"
    assert (await client.post(HOOK_PATH, content=big, headers=signed(big, "big"))).status_code == 413


async def test_webhook_import_and_console_endpoints_are_rate_limited(client, settings):
    make_live_connector(settings)
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(update={"integration_rate_limit_per_minute": 3})
    seed(settings)
    headers = await sign_in(client, settings, Role.ADMIN)
    codes = [(await client.post(HOOK_PATH, content=BODY, headers=signed(BODY, f"r{i}"))).status_code for i in range(5)]
    assert 429 not in codes[:3]
    assert codes[3:] == [429, 429]
    limited = await client.post(HOOK_PATH, content=BODY, headers=signed(BODY, "r9"))
    assert limited.headers["retry-after"].isdigit()
    assert [(await client.get(f"{BASE}/connectors", headers=headers)).status_code for _ in range(4)] == [200, 200, 200, 429]
    files = {"file": ("a.csv", b"x\n")}
    imports = [(await client.post("/api/v1/integration/connectors/bank_response_file/import", files=files,
                                  headers=headers)).status_code for _ in range(4)]
    assert imports[-1] == 429 and 429 not in imports[:3]


# --- retention of raw payloads ---------------------------------------------------------------------
def test_expired_raw_payloads_are_deleted_and_the_ledger_keeps_its_hash(db, cfg, box):
    from asha_shahayak.db.enums import LedgerEventType
    from asha_shahayak.government_integration.ledger import LedgerService

    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    ledger = LedgerService(db, UP, box, cfg)
    events = [ledger.append(
        event_type=LedgerEventType.PAYMENT_PROCESSING, external_system="bank_response", idempotency_key=f"k{i}",
        actor_identity="t", source_mode=SourceMode.MOCK, raw_payload={"i": i}, external_reference=f"R{i}",
        now=now - timedelta(days=100 * (1 - i) + 1)).event for i in range(2)]  # i=0 old, i=1 recent
    assert purge_expired_raw_payloads(db, now, dry_run=True) == 1
    assert db.scalar(sa.select(sa.func.count()).select_from(models.IntegrationRawPayload)) == 2
    assert purge_expired_raw_payloads(db, now) == 1
    remaining = db.scalars(sa.select(models.IntegrationRawPayload.ledger_event_id)).all()
    assert remaining == [events[1].id]
    assert all(e.source_payload_hash for e in events)  # the ledger still proves what was received
    assert db.scalar(sa.select(sa.func.count()).select_from(models.PaymentEventLedger)) == 2


def test_the_retention_job_removes_expired_raw_payloads(settings):
    from asha_shahayak.db.enums import LedgerEventType
    from asha_shahayak.government_integration.ledger import LedgerService

    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    with session_scope(settings) as db:
        LedgerService(db, UP, SecretBox(settings), settings).append(
            event_type=LedgerEventType.PAYMENT_PROCESSING, external_system="bank_response", idempotency_key="old",
            actor_identity="t", source_mode=SourceMode.MOCK, raw_payload={"i": 1}, external_reference="R",
            now=now - timedelta(days=200))
    assert run_retention(settings, now=now, dry_run=True).integration_raw_payloads_deleted == 1
    assert run_retention(settings, now=now).integration_raw_payloads_deleted == 1
    assert run_retention(settings, now=now).integration_raw_payloads_deleted == 0
    with session_scope(settings) as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(models.PaymentEventLedger)) == 1


# --- no personal data to a language or speech service -----------------------------------------------
FORBIDDEN = ("asr", "tts", "extraction", "intent", "sarvam", "openai", "anthropic", "whatsapp")


def test_the_integration_package_imports_no_speech_or_language_service():
    root = Path(gi_package.__file__).parent
    offenders = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [(node.module or "")] + [a.name for a in node.names]
            for name in names:
                if any(part in FORBIDDEN for part in name.lower().split(".")):
                    offenders.append(f"{path.name}: {name}")
    assert offenders == []


def test_secrets_tokens_and_personal_fields_are_stripped_from_stored_payloads():
    from asha_shahayak.government_integration.sanitize import strip_personal_fields

    payload = {"claim": "C1", "api_token": "t", "client_secret": "s", "password": "p", "Authorization": "Bearer x",
               "aadhaar_no": "1", "phone": "2", "account_number": "3", "ifsc": "4",
               "nested": {"mobile": "5", "keep": 1}, "rows": [{"secret_key": "k", "amount": 2}]}
    clean, removed = strip_personal_fields(payload)
    assert clean == {"claim": "C1", "nested": {"keep": 1}, "rows": [{"amount": 2}]}
    assert len(removed) == 10
