"""A block payment record is shown only to the worker it belongs to.

Before this fix, any sender without a verified identity (no registry uploaded, or no
session salt, which is the default) received the newest matching row of *any* ASHA.
"""

import re

import pytest
from httpx import ASGITransport, AsyncClient

from asha_shahayak.api import app
from asha_shahayak.config import Settings, get_settings
from asha_shahayak.factset import factset_from_result
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.status import StatusStore
from asha_shahayak.validator import validate_reply
from asha_shahayak.whatsapp import (
    IDENTITY_UNVERIFIED_NOTE,
    reply_context_for_text,
    reply_for_text,
)

QUESTION = "vaccination march count 3 amount 250"
# The approved amounts are chosen so they can never equal what the sample rate card
# computes for QUESTION (3 x Rs 100 = 300), which legitimately appears in every reply.
ROWS = (
    b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
    b"ASHA-1,march,vaccination,250,888,paid,2026-03-28\n"
    b"ASHA-2,march,vaccination,450,777,moic_pending,2026-03-30\n"
)


def settings_for(tmp_path, **overrides):
    values = dict(database_path=str(tmp_path / "iso.sqlite3"), _env_file=None)
    values.update(overrides)
    return Settings(**values)


def with_rows(settings):
    StatusStore(settings.database_path).import_csv(ROWS)
    return settings


def assert_no_record_shown(reply: str):
    # Receipt IDs in a reply are random hex and can contain any digits, so strip them before
    # looking for another worker's amounts; otherwise this test fails about 1 run in 40.
    visible = re.sub(r"ASHA-[0-9A-Fa-f]{12}|ASHA-r\d+|ASHA-input", "", reply)
    for leak in ("777", "888", "भुगतान हो चुका", "MOIC", "BAM", "ANM voucher", "2026-03"):
        assert leak not in visible, f"{leak!r} leaked: {reply}"


# --- the vulnerable default: no registry and/or no salt ------------------------------------
@pytest.mark.parametrize("salt", ["", "some-salt"])
def test_unidentified_sender_gets_no_block_record(tmp_path, salt):
    settings = with_rows(settings_for(tmp_path, session_salt=salt))
    reply = reply_for_text(QUESTION, "ASHA-r1", settings, "15559999999")
    assert_no_record_shown(reply)
    assert IDENTITY_UNVERIFIED_NOTE in reply


def test_the_reply_that_declines_to_show_a_record_passes_the_validator(tmp_path):
    settings = with_rows(settings_for(tmp_path))
    reply, facts = reply_context_for_text(QUESTION, "ASHA-r1", settings, "15559999999")
    assert validate_reply(reply, facts)[0] is True  # it asserts no status, so nothing to block
    assert facts.get("payment_status").value is None


def test_unidentified_sender_gets_neither_the_old_global_row_nor_the_alias_hints(tmp_path):
    settings = settings_for(tmp_path)
    StatusStore(settings.database_path).import_csv(
        b"activity,month,status,amount\nvaccination,march,paid,300\n"  # legacy rows carry no ASHA ID
    )
    assert_no_record_shown(reply_for_text(QUESTION, "ASHA-r1", settings, "15559999999"))


def test_unidentified_sender_cannot_tell_whether_block_data_exists(tmp_path):
    """A month with no recognisable activity used to list every head in the block's data."""
    populated = with_rows(settings_for(tmp_path / "a"))
    empty = settings_for(tmp_path / "b")

    def outcome(settings):
        try:
            return reply_for_text("march", "ASHA-r2", settings, "15559999999")
        except ValueError as error:
            return f"error: {error}"

    assert outcome(populated) == outcome(empty)
    assert "vaccination" not in outcome(populated)


def test_every_worker_is_isolated_once_a_registry_exists(tmp_path):
    settings = with_rows(settings_for(tmp_path, session_salt="salt"))
    AshaRegistry(settings.database_path, "salt").import_csv(
        b"asha_id,phone_number\nASHA-1,15550000001\nASHA-2,15550000002\n"
    )
    reply_for_text("ASHA-1", "b1", settings, "15550000001")
    reply_for_text("ASHA-2", "b2", settings, "15550000002")
    first = reply_for_text(QUESTION, "q1", settings, "15550000001")
    second = reply_for_text(QUESTION, "q2", settings, "15550000002")
    assert "भुगतान हो चुका है" in first and "₹888" in first and "777" not in first
    assert "MOIC approval pending" in second and "888" not in second
    # A third person, never registered, sees neither.
    assert_no_record_shown(reply_for_text(QUESTION, "q3", settings, "15550000003"))


def test_unregistered_sender_cannot_claim_someone_elses_id(tmp_path):
    settings = with_rows(settings_for(tmp_path, session_salt="salt"))
    AshaRegistry(settings.database_path, "salt").import_csv(b"asha_id,phone_number\nASHA-1,15550000001\n")
    attempt = reply_for_text("ASHA-1", "b1", settings, "15550000009")  # right ID, wrong phone
    assert "match नहीं हुई" in attempt
    assert_no_record_shown(reply_for_text(QUESTION, "q1", settings, "15550000009"))


# --- the data layer refuses on its own -----------------------------------------------------
def test_status_store_returns_nothing_without_a_worker(tmp_path):
    store = StatusStore(str(tmp_path / "s.sqlite3"))
    store.import_csv(ROWS)
    assert store.find("vaccination", "march") is None
    assert store.find("vaccination", "march", asha_id=None) is None
    assert store.find("vaccination", "march", asha_id="") is None
    assert store.heads_for_month("march") == []
    assert store.find("vaccination", "march", asha_id="ASHA-2")["approved_amount"] == 777
    assert store.heads_for_month("march", "ASHA-1") == ["vaccination"]


# --- the machine API (trusted caller, must still name the worker) ------------------------------
@pytest.fixture
async def machine(tmp_path):
    settings = with_rows(settings_for(tmp_path, api_key="test-api-key", session_salt="salt"))
    StatusStore(settings.database_path).add_alias("vaccination", "vaccination")
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def reconcile(client, message_id, **extra):
    return await client.post(
        "/v1/reconcile",
        json={"external_message_id": message_id, "text": QUESTION, **extra},
        headers={"x-api-key": "test-api-key"},
    )


async def test_reconcile_without_a_worker_looks_up_no_block_record(machine):
    body = (await reconcile(machine, "m-1")).json()
    assert body["officer_status"] is None
    assert body["officer_status_checked"] is False
    assert body["identity_unverified"] is True
    assert "asha_id" not in body


async def test_reconcile_returns_only_the_named_workers_record(machine):
    one = (await reconcile(machine, "m-2", asha_id="asha-1")).json()
    two = (await reconcile(machine, "m-3", asha_id="ASHA-2")).json()
    assert one["officer_status"]["approved_amount"] == 888 and one["asha_id"] == "ASHA-1"
    assert two["officer_status"]["approved_amount"] == 777 and two["asha_id"] == "ASHA-2"
    # Compare the record itself (not the whole response, which holds random receipt IDs).
    assert one["officer_status"]["asha_id"] == "ASHA-1" and two["officer_status"]["asha_id"] == "ASHA-2"
    assert 777 not in one["officer_status"].values() and 888 not in two["officer_status"].values()


async def test_reconcile_for_a_worker_with_no_row_says_so_rather_than_borrowing_another(machine):
    body = (await reconcile(machine, "m-4", asha_id="ASHA-3")).json()
    assert body["officer_status"] is None and body["officer_status_checked"] is True


def test_reconcile_contract_is_unchanged_for_existing_callers():
    from asha_shahayak.api import ReconcileRequest

    legacy = ReconcileRequest(external_message_id="x", text="y")  # no asha_id: still valid
    assert legacy.asha_id is None
    assert factset_from_result({"identity_unverified": True}).get("no_block_record") is None
