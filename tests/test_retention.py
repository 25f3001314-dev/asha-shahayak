"""Stored webhook data is minimised, and old message content is removed on schedule."""

import hashlib
import hmac
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.complaints import ComplaintStore
from asha_shahayak.config import get_settings
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import Role
from asha_shahayak.db.models import AuditEvent, AuthSession
from asha_shahayak.privacy import minimize_whatsapp_message, scrub_numbers
from asha_shahayak.retention import run_retention
from asha_shahayak.session import QueryMemory
from asha_shahayak.storage import IntakeStore

from .conftest import TEST_PASSWORD, make_settings

PHONE = "15550001234"
PROFILE_NAME = "Sunita Devi"
SECRET = "test-app-secret"


def webhook_body(message_id="wamid-priv-1", text="vaccination march count 3 amount 300"):
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"display_phone_number": "919900000000", "phone_number_id": "pn-1"},
                            "contacts": [{"profile": {"name": PROFILE_NAME}, "wa_id": PHONE}],
                            "messages": [
                                {"from": PHONE, "id": message_id, "type": "text", "timestamp": "1700000000",
                                 "text": {"body": text}}
                            ],
                        },
                    }
                ]
            }
        ],
    }


def stored_payloads(settings):
    with sqlite3.connect(settings.database_path) as db:
        return [row[0] for row in db.execute("SELECT payload_json FROM intake_requests")]


# --- minimisation -----------------------------------------------------------------------------
def test_minimised_message_keeps_content_and_drops_identifiers():
    message = webhook_body()["entry"][0]["changes"][0]["value"]["messages"][0]
    kept = minimize_whatsapp_message(message, "salt")
    dump = json.dumps(kept, ensure_ascii=False)
    assert kept["text"]["body"] == "vaccination march count 3 amount 300"
    assert kept["id"] == "wamid-priv-1" and len(kept["sender_hash"]) == 64
    assert PHONE not in dump and "from" not in kept


def test_without_a_salt_the_sender_is_not_recorded_at_all():
    message = webhook_body()["entry"][0]["changes"][0]["value"]["messages"][0]
    kept = minimize_whatsapp_message(message, "")
    assert "sender_hash" not in kept and PHONE not in json.dumps(kept)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("call me on 9876543210 please", "call me on [number removed] please"),
        ("१२३४५६७८९०१२", "[number removed]"),
        ("amount 300 count 3 asha-106", "amount 300 count 3 asha-106"),  # claim details survive
    ],
)
def test_long_numbers_are_scrubbed_but_claim_details_are_not(text, expected):
    assert scrub_numbers(text) == expected


def test_unknown_message_types_keep_only_the_envelope():
    kept = minimize_whatsapp_message(
        {"from": PHONE, "id": "x1", "type": "location", "timestamp": "1", "location": {"latitude": 1}}, "salt"
    )
    assert set(kept) == {"id", "type", "timestamp", "sender_hash"}


async def test_signed_webhook_stores_no_phone_number_or_profile_name(tmp_path):
    settings = make_settings(
        tmp_path,
        meta_access_token="a", meta_phone_number_id="p", meta_verify_token="v", meta_app_secret=SECRET,
    )
    body = json.dumps(webhook_body()).encode()
    signature = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            response = await c.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": signature})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    (stored,) = stored_payloads(settings)
    for private in (PHONE, PROFILE_NAME, "919900000000", "wa_id", "contacts", "metadata"):
        assert private not in stored, private
    assert "vaccination march" in stored  # the claim text is still there for audit


# --- retention ----------------------------------------------------------------------------------
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def seed_intake(settings, *, age_days, message_id):
    store = IntakeStore(settings.database_path, settings.receipt_prefix)
    receipt, _, _ = store.save_or_get(
        source="whatsapp", external_message_id=message_id, payload_json=json.dumps({"text": "hello " + PHONE})
    )
    when = (NOW - timedelta(days=age_days)).isoformat()
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE intake_requests SET received_at = ? WHERE receipt_id = ?", (when, receipt))
    store.mark_status(receipt, "processed")
    return receipt


def test_old_message_content_is_redacted_but_the_receipt_stays(tmp_path):
    settings = make_settings(tmp_path)
    old = seed_intake(settings, age_days=45, message_id="old")
    fresh = seed_intake(settings, age_days=3, message_id="fresh")
    report = run_retention(settings, now=NOW)
    assert report.intake_payloads_redacted == 1
    with sqlite3.connect(settings.database_path) as db:
        rows = {r[0]: r[1:] for r in db.execute(
            "SELECT receipt_id, payload_json, external_message_id, status FROM intake_requests")}
    assert json.loads(rows[old][0])["redacted"] is True and PHONE not in rows[old][0]
    assert rows[old][1:] == ("old", "processed")  # receipt, external id and status untouched
    assert PHONE in rows[fresh][0]  # inside the window: untouched


def test_retention_is_idempotent_and_replays_are_still_recognised(tmp_path):
    settings = make_settings(tmp_path)
    receipt = seed_intake(settings, age_days=45, message_id="old")
    assert run_retention(settings, now=NOW).intake_payloads_redacted == 1
    assert run_retention(settings, now=NOW).intake_payloads_redacted == 0
    again, duplicate, _ = IntakeStore(settings.database_path, "ASHA").save_or_get(
        source="whatsapp", external_message_id="old", payload_json="{}"
    )
    assert duplicate is True and again == receipt  # idempotency survives redaction


def test_dry_run_counts_but_changes_nothing(tmp_path):
    settings = make_settings(tmp_path)
    seed_intake(settings, age_days=45, message_id="old")
    report = run_retention(settings, now=NOW, dry_run=True)
    assert report.dry_run and report.intake_payloads_redacted == 1
    assert PHONE in stored_payloads(settings)[0]


def test_only_unconfirmed_stale_complaint_drafts_are_deleted(tmp_path):
    settings = make_settings(tmp_path)
    store = ComplaintStore(settings.database_path)
    for name in ("stale-draft", "fresh-draft", "old-filed", "old-rejected"):
        store.create(name, f"R-{name}", "draft text", sender_hash="h")
    store.decide("old-filed", True)
    store.decide("old-rejected", False)
    long_ago = (NOW - timedelta(days=20)).isoformat()
    with sqlite3.connect(settings.database_path) as db:
        db.execute(
            "UPDATE complaints SET created_at = ? WHERE complaint_id IN ('stale-draft','old-filed','old-rejected')",
            (long_ago,),
        )
    report = run_retention(settings, now=NOW)
    remaining = {c["complaint_id"] for c in [*store.pending(), *store.confirmed()]}
    assert report.complaint_drafts_deleted == 1
    assert remaining == {"fresh-draft", "old-filed"}  # decisions on record are never touched
    with sqlite3.connect(settings.database_path) as db:
        states = dict(db.execute("SELECT complaint_id, state FROM complaints"))
    assert states["old-rejected"] == "rejected"


def test_expired_conversation_memory_is_removed_even_if_the_sender_never_returns(tmp_path):
    settings = make_settings(tmp_path)
    memory = QueryMemory(settings.database_path, settings.session_salt, clock=lambda: NOW - timedelta(hours=3))
    memory.save("15550000001", "vaccination", "2026-12-01", "ASHA-1")
    memory.save("15550000002", "vaccination", "2026-12-01", "ASHA-2")
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE confirmed_queries SET confirmed_at = ? WHERE receipt_id = 'ASHA-2'", (NOW.isoformat(),))
    report = run_retention(settings, now=NOW)
    assert report.query_memory_deleted == 1
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT receipt_id FROM confirmed_queries").fetchall() == [("ASHA-2",)]


def test_finished_login_sessions_are_purged_and_the_run_is_audited(settings, make_user):
    from asha_shahayak.auth.service import AuthService

    username = make_user(Role.BCPM)
    with session_scope(settings) as db:
        service = AuthService(db, settings)
        old = service.login(username, TEST_PASSWORD)
        live = service.login(username, TEST_PASSWORD)
        service.logout(old.session_id)
        db.execute(sa.update(AuthSession).where(AuthSession.id == old.session_id)
                   .values(revoked_at=NOW - timedelta(days=90)))
    report = run_retention(settings, now=NOW)
    assert report.auth_sessions_deleted == 1
    with session_scope(settings) as db:
        ids = set(db.scalars(sa.select(AuthSession.id)))
        audit = db.scalar(sa.select(AuditEvent).where(AuditEvent.action == "retention.run"))
    assert ids == {live.session_id}
    assert audit.detail["intake_payloads_redacted"] == 0 and audit.actor_label == "system"
