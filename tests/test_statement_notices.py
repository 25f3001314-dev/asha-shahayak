"""WhatsApp multi-month statement, delay alerts and officer-CSV notices.

What is under test: one validated Hindi line per month for a registry-bound ASHA only, nothing for
a demo or unbound sender, no other worker's data, alerts built from records and deduped, officer CSV
notices only for bound ASHAs, a preview before anything is queued, and sending only through a mocked
client (no live Meta or Sarvam)."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient

from asha_shahayak import notices as notices_module
from asha_shahayak.auth.permissions import ROLE_PERMISSIONS
from asha_shahayak.auth.principal import Principal
from asha_shahayak.auth.service import AuthService
from asha_shahayak.api import app
from asha_shahayak.config import Settings, get_settings
from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import Role
from asha_shahayak.factset import EvidenceState, Fact, FactSet
from asha_shahayak.government_integration.dashboards.voice_status import (
    NOT_SHOWN, STATEMENT_NEXT_STEP, months_from_text,
)
from asha_shahayak.intent import classify_intent
from asha_shahayak.notices import (
    NoticeStore, csv_notices, delay_alerts, preview, queue_notices, send_pending,
)
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.validator import safe_fallback, validate_reply
from asha_shahayak.whatsapp import reply_context_for_text
from tests.conftest import TEST_PASSWORD
from tests.test_database_foundation import make_claim, make_worker

pytestmark = pytest.mark.govint

NOW = datetime.now(timezone.utc)
QUERY = "पिछले 3 महीने का हिसाब"
PHONE_A, PHONE_B = "919800000011", "919800000012"


def bind(settings, asha_id, phone):
    registry = AshaRegistry(settings.database_path, settings.session_salt)
    registry.import_csv(f"asha_id,phone_number\n{asha_id},{phone}\n".encode())
    assert registry.bind_sender(asha_id, phone)


def claim_at(db, worker, number, status, days, month):
    claim = make_claim(db, worker, claim_number=number, status=status, period_month=month)
    claim.status_changed_at = NOW - timedelta(days=days)
    db.flush()
    return claim


@pytest.fixture
def world(db, db_settings):
    a = make_worker(db, asha_id="ASHA-A", district_code="D1", block_code="B1")
    b = make_worker(db, asha_id="ASHA-B", district_code="D1", block_code="B2")
    claim_at(db, a, "A-1", "moic_approval_pending", 40, 1)
    claim_at(db, a, "A-2", "anm_verification_pending", 20, 2)
    claim_at(db, a, "A-3", "bcpm_entry_pending", 3, 3)
    claim_at(db, b, "B-1", "moic_approved", 50, 3)  # waits on BAM; must never reach ASHA-A
    db.commit()
    bind(db_settings, "ASHA-A", PHONE_A)
    bind(db_settings, "ASHA-B", PHONE_B)
    return dict(db=db, settings=db_settings, a=a, b=b)


# --- statement -------------------------------------------------------------------------------
def test_three_months_give_one_validated_line_per_month(world):
    reply, facts = reply_context_for_text(QUERY, "R-1", world["settings"], PHONE_A)
    lines = reply.split("\n")
    month_lines = [line for line in lines if "2026:" in line]
    assert len(month_lines) == 3
    assert [l.split(":")[0] for l in month_lines] == ["मार्च 2026", "फ़रवरी 2026", "जनवरी 2026"]
    assert lines[-1] == STATEMENT_NEXT_STEP and "ब्लॉक" in lines[-1]
    assert validate_reply(reply, facts)[0] and reply != safe_fallback("R-1")
    for text, line_facts in facts.lines:
        assert validate_reply(text, line_facts)[0]
    assert "BCPM द्वारा दावा प्रविष्टि" in reply and "ANM सत्यापन" in reply and "MOIC स्वीकृति" in reply


def test_no_other_workers_claim_appears_and_no_amounts_or_dates_are_invented(world):
    reply, _ = reply_context_for_text(QUERY, "R-2", world["settings"], PHONE_A)
    assert "BAM" not in reply and "B-1" not in reply
    assert "₹" not in reply and "-2026" not in reply  # claim lines carry no amount or date
    other, _ = reply_context_for_text(QUERY, "R-3", world["settings"], PHONE_B)
    assert "BAM द्वारा वित्तीय प्रक्रिया का इंतज़ार" in other and "मार्च 2026" in other
    assert "ANM सत्यापन" not in other


def test_month_count_in_the_question_is_honoured_and_capped():
    assert months_from_text("पिछले 2 महीने का हिसाब") == 2
    assert months_from_text("मेरा हिसाब") == 3
    assert months_from_text("पिछले 12 महीने का हिसाब") == 6
    assert months_from_text("पिछले तीन महीने") == 3


def test_unbound_or_demo_sender_gets_no_payment_data(world):
    settings = world["settings"]
    demo, facts = reply_context_for_text(QUERY, "R-4", settings, PHONE_A, demo_asha_id="ASHA-A")
    assert demo == NOT_SHOWN and facts.all() == ()
    unbound, _ = reply_context_for_text(QUERY, "R-5", settings, "919800000099")
    assert "register" in unbound and "मार्च" not in unbound
    bind(settings, "ASHA-NOBODY", "919800000098")  # bound, but no platform worker holds this ID
    nobody, _ = reply_context_for_text(QUERY, "R-6", settings, "919800000098")
    assert nobody == NOT_SHOWN


def test_an_unsupported_amount_or_date_in_a_statement_line_is_blocked(world):
    reply, facts = reply_context_for_text(QUERY, "R-7", world["settings"], PHONE_A)
    first = facts.lines[0][0]
    for forged in (first + " राशि ₹500 है।", first + " तारीख 01-03-2026।"):
        assert not validate_reply(reply.replace(first, forged), facts)[0]
    unknown = FactSet(lines=(("मार्च: ANM voucher pending है।", FactSet((
        Fact("payment_status", None, EvidenceState.UNKNOWN, "x"),))),))
    assert not validate_reply("मार्च: ANM voucher pending है।", unknown)[0]


def test_one_months_evidence_cannot_vouch_for_another_months_line():
    evidenced = FactSet((Fact("payment_status", "x", EvidenceState.VERIFIED, "s"),
                         Fact("block_stage", "x", EvidenceState.VERIFIED, "s")))
    text = "जनवरी: ANM voucher pending।\nफ़रवरी: MOIC approval pending।"
    facts = FactSet(lines=(("जनवरी: ANM voucher pending।", evidenced),))
    ok, reasons = validate_reply(text, facts)
    assert not ok and "status_not_evidenced" in reasons


def test_block_csv_rows_join_the_statement_for_that_asha_only(world):
    from asha_shahayak.status import StatusStore
    StatusStore(world["settings"].database_path).import_csv(
        b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
        b"ASHA-A,march,vaccination,250,888,paid,2026-03-28\n"
        b"ASHA-B,march,vaccination,450,777,moic_pending,2026-03-30\n")
    reply, facts = reply_context_for_text(QUERY, "R-8", world["settings"], PHONE_A)
    assert "ब्लॉक रिकॉर्ड में भुगतान हो चुका है: ₹888" in reply
    assert "777" not in reply and "MOIC approval pending" not in reply
    assert validate_reply(reply, facts)[0] and reply != safe_fallback("R-8")


def test_the_statement_goes_through_the_existing_voice_path(world, monkeypatch):
    """send_reply speaks the validated text with the Sarvam helper (mocked here, no network)."""
    import asyncio
    from asha_shahayak import whatsapp

    spoken, sent = [], []

    async def fake_tts(text):
        spoken.append(text)
        return b"wav"

    class Client:
        async def upload_media(self, ogg):
            return "m1"

        async def send_audio(self, to, media_id):
            sent.append(("audio", media_id))

    monkeypatch.setattr(whatsapp, "synthesize_hindi", fake_tts)
    monkeypatch.setattr(whatsapp, "to_ogg_opus", lambda audio: b"ogg")
    reply, _ = reply_context_for_text(QUERY, "R-9", world["settings"], PHONE_A)
    asyncio.run(whatsapp._send_voice(Client(), PHONE_A, reply))
    assert spoken == [reply] and sent == [("audio", "m1")]
    assert len(reply) < 2400  # fits one Sarvam request


def test_intent_for_statement_does_not_change_other_intents():
    assert classify_intent("मेरा हिसाब") == "payment_statement"
    assert classify_intent("statement") == "payment_statement"
    assert classify_intent("पिछले 3 महीने का भुगतान") == "payment_statement"
    assert classify_intent("मेरा पिछले महीने का पैसा किस स्टेज पर है?") == "payment_stage"
    assert classify_intent("पैसा कब आएगा") == "payment_status"


# --- delay alerts ----------------------------------------------------------------------------
def test_delay_alerts_only_for_bound_workers_past_threshold_and_validated(world):
    settings = world["settings"]
    found, skipped = delay_alerts(settings, principal=None, now=NOW)
    by_asha = {}
    for notice in found:
        by_asha.setdefault(notice.asha_id, []).append(notice)
    assert sorted(by_asha) == ["ASHA-A", "ASHA-B"]
    assert len(by_asha["ASHA-A"]) == 2  # A-3 is only 3 days old
    for notice in found:
        assert validate_reply(notice.text, notice.facts)[0]
        assert "₹" not in notice.text and "दिन से रुका है" in notice.text and "ब्लॉक" in notice.text
    assert all("BAM" not in n.text for n in by_asha["ASHA-A"])
    assert skipped == []


def test_an_unbound_asha_gets_no_alert(db, db_settings):
    worker = make_worker(db, asha_id="ASHA-U")
    claim_at(db, worker, "U-1", "moic_approval_pending", 60, 1)
    db.commit()
    AshaRegistry(db_settings.database_path, db_settings.session_salt).import_csv(
        b"asha_id,phone_number\nASHA-U,919800000077\n")  # uploaded but never bound
    assert delay_alerts(db_settings, principal=None, now=NOW) == ([], [])


def test_alert_dedupe_and_mocked_send(world, monkeypatch):
    import asyncio
    settings = world["settings"]
    store = NoticeStore(settings.database_path)
    found, _ = delay_alerts(settings, principal=None, now=NOW)
    assert preview(found, [], store)["will_queue"] == 3
    assert queue_notices(store, found)["queued"] == 3
    again, _ = delay_alerts(settings, principal=None, now=NOW + timedelta(hours=5))
    assert queue_notices(store, again) == {"queued": 0, "already_queued": 3}

    voiced = []

    async def fake_voice(client, to, text):
        voiced.append((to, text))

    monkeypatch.setattr("asha_shahayak.whatsapp._send_voice", fake_voice)

    class Client:
        def __init__(self):
            self.texts = []

        async def send_text(self, to, text):
            self.texts.append((to, text))

    client = Client()
    result = asyncio.run(send_pending(settings, {"ASHA-A": PHONE_A}, client=client))
    assert result["sent"] == 2 and result["no_phone"] == 1 and len(voiced) == 2
    assert {to for to, _ in client.texts} == {PHONE_A}
    assert asyncio.run(send_pending(settings, {"ASHA-A": PHONE_A}, client=client))["sent"] == 0
    assert len(client.texts) == 2
    assert [r["status"] for r in store.all()].count("sent") == 2


def test_without_meta_credentials_nothing_is_sent_and_notices_stay_queued(world):
    import asyncio
    settings = world["settings"]
    store = NoticeStore(settings.database_path)
    queue_notices(store, delay_alerts(settings, principal=None, now=NOW)[0])
    assert notices_module.meta_client(settings) is None
    result = asyncio.run(send_pending(settings, {"ASHA-A": PHONE_A, "ASHA-B": PHONE_B}))
    assert result["sent"] == 0 and result["no_credentials"] == 3
    assert len(store.pending()) == 3


def test_a_failed_send_is_retried_then_given_up_and_a_changed_text_is_not_sent(world):
    import asyncio
    settings = world["settings"]
    store = NoticeStore(settings.database_path)
    queue_notices(store, delay_alerts(settings, principal=None, now=NOW)[0])

    class Broken:
        async def send_text(self, to, text):
            raise RuntimeError("down")

    for _ in range(3):
        asyncio.run(send_pending(settings, {"ASHA-B": PHONE_B}, client=Broken(), voice=False))
    assert [r["status"] for r in store.all() if r["asha_id"] == "ASHA-B"] == ["failed"]
    row = next(r for r in store.all() if r["asha_id"] == "ASHA-A")
    with store._connect() as conn:
        conn.execute("UPDATE notice_outbox SET text = 'बदला हुआ' WHERE id = ?", (row["id"],))

    class Fine:
        sent = 0

        async def send_text(self, to, text):
            Fine.sent += 1

    asyncio.run(send_pending(settings, {"ASHA-A": PHONE_A}, client=Fine(), voice=False))
    assert Fine.sent == 1  # only the untouched ASHA-A notice


# --- officer CSV notices ---------------------------------------------------------------------
CSV = (b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
       b"ASHA-1,march,vaccination,250,888,paid,2026-03-28\n"
       b"ASHA-2,march,home visit,450,777,moic_pending,2026-03-30\n"
       b"ASHA-3,march,vaccination,450,666,anm_pending,2026-03-30\n"
       b",march,vaccination,450,555,bam_pending,\n")


@pytest.fixture
def csv_settings(tmp_path):
    settings = Settings(database_path=str(tmp_path / "n.sqlite3"), officer_token="test-token",
                        session_salt="test-salt", _env_file=None)
    registry = AshaRegistry(settings.database_path, settings.session_salt)
    registry.import_csv(b"asha_id,phone_number\nASHA-1,919800000021\nASHA-2,919800000022\nASHA-3,919800000023\n")
    assert registry.bind_sender("ASHA-1", "919800000021") and registry.bind_sender("ASHA-2", "919800000022")
    return settings  # ASHA-3 is uploaded but not bound


def test_csv_notices_only_for_bound_ashas_in_plain_hindi(csv_settings):
    found, skipped, rows = csv_notices(csv_settings, CSV, principal=None)
    assert rows == 4 and sorted(n.asha_id for n in found) == ["ASHA-1", "ASHA-2"]
    assert sorted(s.reason for s in skipped) == ["asha_not_registered_on_whatsapp", "row_without_asha_id"]
    by = {n.asha_id: n.text for n in found}
    assert "भुगतान हो चुका है: ₹888" in by["ASHA-1"]
    assert "आपके home visit (मार्च) का भुगतान अब ब्लॉक रिकॉर्ड में MOIC approval pending चरण पर है।" in by["ASHA-2"]
    assert "666" not in str(by) and "555" not in str(by)
    assert all(validate_reply(n.text, n.facts)[0] and "मेरा हिसाब" in n.text for n in found)


def test_csv_preview_counts_and_stores_nothing_then_queue_dedupes(csv_settings):
    store = NoticeStore(csv_settings.database_path)
    found, skipped, _ = csv_notices(csv_settings, CSV, principal=None)
    assert preview(found, skipped, store)["will_queue"] == 2 and store.all() == []
    assert queue_notices(store, found)["queued"] == 2
    found2, skipped2, _ = csv_notices(csv_settings, CSV, principal=None)
    shown = preview(found2, skipped2, store)
    assert shown["will_queue"] == 0 and shown["already_queued"] == 2 and shown["nothing_sent"]
    changed = CSV.replace(b"moic_pending", b"bam_pending")
    assert queue_notices(store, csv_notices(csv_settings, changed, principal=None)[0])["queued"] == 1


def test_csv_notice_with_an_unsupported_amount_in_the_head_is_blocked(csv_settings):
    forged = CSV.replace(b"home visit", b"home visit Rs \xe2\x82\xb9999")
    found, skipped, _ = csv_notices(csv_settings, forged, principal=None)
    assert [n.asha_id for n in found] == ["ASHA-1"]
    assert any(s.reason.startswith("validator:") for s in skipped)


def test_bad_csv_raises_the_same_error_as_the_upload(csv_settings):
    with pytest.raises(ValueError, match="CSV columns must be"):
        csv_notices(csv_settings, b"a,b\n1,2\n", principal=None)


@pytest.fixture
def routed(db, db_settings):
    """ASHA-1 and ASHA-2 in block B1, ASHA-3 (same file, other block) in B2, all bound."""
    for asha_id, block, phone in (("ASHA-1", "B1", "919800000021"), ("ASHA-2", "B1", "919800000022"),
                                  ("ASHA-3", "B2", "919800000023")):
        make_worker(db, asha_id=asha_id, district_code="D1", block_code=block)
    db.commit()
    for asha_id, phone in (("ASHA-1", "919800000021"), ("ASHA-2", "919800000022"), ("ASHA-3", "919800000023")):
        bind(db_settings, asha_id, phone)
    return db_settings


async def login(client, settings, username, **fields):
    with session_scope(settings) as db:
        AuthService(db, settings).create_user(username=username, password=TEST_PASSWORD, role=Role.BCPM, **fields)
    response = await client.post("/api/v1/auth/login", json={"username": username, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    return {"authorization": f"Bearer {response.json()['access_token']}"}


async def test_dashboard_routes_preview_then_confirmed_queue(routed):
    app.dependency_overrides[get_settings] = lambda: routed
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            officer = await login(client, routed, "bcpm-b1", state_code="UP", district_code="D1", block_code="B1")
            files = {"file": ("b.csv", CSV, "text/csv")}
            assert (await client.post("/dashboard/notices/csv/preview", files=files)).status_code in (401, 403)
            shown = await client.post("/dashboard/notices/csv/preview", headers=officer, files=files)
            assert shown.status_code == 200 and shown.json()["will_queue"] == 2
            assert NoticeStore(routed.database_path).all() == []
            refused = await client.post("/dashboard/notices/csv/queue", headers=officer, files=files)
            assert refused.status_code == 400 and NoticeStore(routed.database_path).all() == []
            done = await client.post("/dashboard/notices/csv/queue", headers=officer, files=files,
                                     data={"confirm": "yes"})
            assert done.json()["queued"] == 2 and done.json()["nothing_sent"] is True
            bad = await client.post("/dashboard/notices/csv/preview", headers=officer,
                                    files={"file": ("x.csv", b"a,b\n1,2", "text/csv")})
            assert bad.status_code == 400
    finally:
        app.dependency_overrides.clear()


# --- officer scope, phone check, retention (review of 2026-12-05) -----------------------------
def officer(block="B1", district="D1", state="UP"):
    return Principal(username=f"o-{block}", role=Role.BCPM, permissions=ROLE_PERMISSIONS[Role.BCPM],
                     auth_method="bearer", user_id=uuid.uuid4(), state_code=state,
                     district_code=district, block_code=block)


def test_delay_alerts_never_cross_blocks_or_states(world):
    settings = world["settings"]
    own, skipped = delay_alerts(settings, principal=officer("B1"), now=NOW)
    assert {n.asha_id for n in own} == {"ASHA-A"} and [s.reason for s in skipped] == ["outside_your_scope"]
    assert "BAM" not in "".join(n.text for n in own)  # ASHA-B's claim waits on BAM
    other_block, _ = delay_alerts(settings, principal=officer("B2"), now=NOW)
    assert {n.asha_id for n in other_block} == {"ASHA-B"}
    other_state, skipped = delay_alerts(settings, principal=officer("B1", state="BR"), now=NOW)
    assert other_state == [] and {s.reason for s in skipped} == {"outside_your_scope"}
    no_block = Principal(username="x", role=Role.BCPM, permissions=ROLE_PERMISSIONS[Role.BCPM],
                         auth_method="bearer", user_id=uuid.uuid4(), state_code="UP")
    assert delay_alerts(settings, principal=no_block, now=NOW)[0] == []  # no recorded block: nothing, not everything
    legacy = Principal(username="officer-token", role=Role.BCPM, permissions=ROLE_PERMISSIONS[Role.BCPM],
                       auth_method="legacy_officer_token")
    assert delay_alerts(settings, principal=legacy, now=NOW)[0] == []


def test_csv_notices_skip_rows_of_other_blocks_and_hide_their_text(world):
    settings = world["settings"]
    content = (b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
               b"ASHA-A,march,vaccination,250,111,paid,2026-03-28\n"
               b"ASHA-B,march,vaccination,250,999,paid,2026-03-28\n")
    found, skipped, rows = csv_notices(settings, content, principal=officer("B1"))
    assert rows == 2 and [n.asha_id for n in found] == ["ASHA-A"]
    assert [s.reason for s in skipped] == ["outside_your_scope"]
    shown = preview(found, skipped, None)
    assert "999" not in str(shown) and shown["skipped"] == {"outside_your_scope": 1}
    assert csv_notices(settings, content, principal=officer("B1", state="BR"))[0] == []


async def test_routes_apply_the_officers_block(routed):
    content = (b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
               b"ASHA-1,march,vaccination,250,111,moic_pending,2026-03-28\n"
               b"ASHA-3,march,vaccination,250,999,moic_pending,2026-03-28\n")
    app.dependency_overrides[get_settings] = lambda: routed
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            b1 = await login(client, routed, "bcpm-one", state_code="UP", district_code="D1", block_code="B1")
            shown = await client.post("/dashboard/notices/csv/preview", headers=b1,
                                      files={"file": ("b.csv", content, "text/csv")})
            assert shown.json()["will_queue"] == 1 and shown.json()["skipped"] == {"outside_your_scope": 1}
            assert [x["asha_id"] for x in shown.json()["sample"]] == ["ASHA-1"]
            await client.post("/dashboard/notices/csv/queue", headers=b1, data={"confirm": "yes"},
                              files={"file": ("b.csv", content, "text/csv")})
            assert {r["asha_id"] for r in NoticeStore(routed.database_path).all()} == {"ASHA-1"}
            alerts = await client.post("/dashboard/notices/delay-alerts", headers=b1)
            assert alerts.status_code == 200 and "ASHA-3" not in alerts.text
            with_token = routed.model_copy(update={"officer_token": "test-token", "legacy_officer_token_enabled": True})
            app.dependency_overrides[get_settings] = lambda: with_token
            legacy = await client.post("/dashboard/notices/csv/preview", headers={"x-officer-token": "test-token"},
                                       files={"file": ("b.csv", content, "text/csv")})
            assert legacy.json()["will_queue"] == 0  # the shared token names no block
    finally:
        app.dependency_overrides.clear()


class RecordingClient:
    def __init__(self):
        self.texts = []

    async def send_text(self, to, text):
        self.texts.append((to, text))


def test_send_refuses_a_phone_that_is_not_the_bound_one(world):
    import asyncio
    settings = world["settings"]
    store = NoticeStore(settings.database_path)
    queue_notices(store, delay_alerts(settings, principal=None, now=NOW)[0])
    client = RecordingClient()
    swapped = {"ASHA-A": PHONE_B, "ASHA-B": "919899999999"}  # B's number on A's row; unknown number on B's row
    result = asyncio.run(send_pending(settings, swapped, client=client, voice=False))
    assert result["sent"] == 0 and result["phone_mismatch"] == 3 and client.texts == []
    assert len(store.pending()) == 3  # still queued, attempts untouched
    good = asyncio.run(send_pending(settings, {"ASHA-A": PHONE_A}, client=client, voice=False))
    assert good["sent"] == 2 and {to for to, _ in client.texts} == {PHONE_A}


def test_purge_removes_only_old_sent_and_failed_notices(world):
    settings = world["settings"]
    store = NoticeStore(settings.database_path)
    old = NOW - timedelta(days=200)
    for key, status in (("k1", "sent"), ("k2", "failed"), ("k3", "queued")):
        store.queue(notices_module.Notice("ASHA-A", "delay_alert", key, f"t {key}"), now=old)
        with store._connect() as conn:
            conn.execute("UPDATE notice_outbox SET status = ? WHERE dedupe_key = ?", (status, key))
    store.queue(notices_module.Notice("ASHA-A", "delay_alert", "k4", "recent"), now=NOW)
    with store._connect() as conn:
        conn.execute("UPDATE notice_outbox SET status = 'sent' WHERE dedupe_key = 'k4'")
    assert store.purge(90, now=NOW) == 2
    assert sorted(r["dedupe_key"] for r in store.all()) == ["k3", "k4"]


def test_a_paid_csv_row_says_it_is_the_blocks_record_not_bank_evidence(csv_settings):
    found, _, _ = csv_notices(csv_settings, CSV, principal=None)
    paid = next(n for n in found if n.asha_id == "ASHA-1")
    assert "ब्लॉक रिकॉर्ड में भुगतान हो चुका है: ₹888" in paid.text
    assert "बैंक की पुष्टि नहीं" in paid.text and validate_reply(paid.text, paid.facts)[0]


def test_demo_claim_without_ledger_events_is_badged_in_alerts_stuck_view_and_statement(db, db_settings):
    from asha_shahayak.government_integration.demo_marker import BADGE_HI, demo_claim_ids
    demo = make_worker(db, asha_id="DEMO-ASHA-777", district_code="D1", block_code="B1")
    real = make_worker(db, asha_id="ASHA-REAL", district_code="D1", block_code="B1")
    demo_claim = claim_at(db, demo, "D-1", "moic_approval_pending", 40, 1)
    real_claim = claim_at(db, real, "R-1", "moic_approval_pending", 40, 1)
    db.commit()
    assert demo_claim_ids(db, [demo_claim.id, real_claim.id]) == {demo_claim.id}  # no events at all
    bind(db_settings, "DEMO-ASHA-777", "919800000777")
    bind(db_settings, "ASHA-REAL", "919800000778")
    found, _ = delay_alerts(db_settings, principal=officer("B1"), now=NOW)
    by = {n.asha_id: n.text for n in found}
    assert by["DEMO-ASHA-777"].startswith(BADGE_HI) and BADGE_HI not in by["ASHA-REAL"]
    from asha_shahayak.government_integration.dashboards.voice_status import statement_reply
    reply, _ = statement_reply(db, demo, QUERY, now=NOW)
    assert BADGE_HI in reply
    assert BADGE_HI not in statement_reply(db, real, QUERY, now=NOW)[0]


def test_stuck_view_badges_a_demo_claim_with_no_ledger_events(db):
    from asha_shahayak.government_integration.access import StateScope
    from asha_shahayak.government_integration.dashboards.stuck_payments import stuck_view
    demo = make_worker(db, asha_id="DEMO-ASHA-778", district_code="D1", block_code="B1")
    claim_at(db, demo, "D-2", "moic_approval_pending", 60, 1)
    db.commit()
    view = stuck_view(db, officer("B1"), StateScope.for_state("UP"))
    rows = view["stuck_claims"] + view["unknown_stage"]
    assert rows and all(row["is_demo"] and row["demo_badge"] for row in rows)


def test_months_from_text_matches_whole_words_only():
    assert months_from_text("दोबारा बताओ") == 3  # "again", not "two"
    assert months_from_text("मुझे दो महीने का हिसाब") == 2
    assert months_from_text("पिछले पाँच महीने") == 5
    assert months_from_text("last three months") == 3 and months_from_text("anthree") == 3
    assert months_from_text("चारों तरफ") == 3


def test_one_failing_line_is_dropped_and_the_other_months_still_go_out(world, monkeypatch):
    from asha_shahayak.government_integration.dashboards import voice_status
    real = voice_status._statement_line

    def forge(db, claim, now):
        text, facts = real(db, claim, now)
        return (text + " राशि ₹500 है।", facts) if claim.period_month == 2 else (text, facts)

    monkeypatch.setattr(voice_status, "_statement_line", forge)
    reply, facts = reply_context_for_text(QUERY, "R-9", world["settings"], PHONE_A)
    assert reply != safe_fallback("R-9") and validate_reply(reply, facts)[0]
    assert "मार्च 2026:" in reply and "जनवरी 2026:" in reply and "फ़रवरी 2026:" not in reply and "₹500" not in reply
    assert voice_status.DROPPED_NOTE in reply


def test_when_every_line_fails_the_generic_fallback_is_used(world, monkeypatch):
    from asha_shahayak.government_integration.dashboards import voice_status
    real = voice_status._statement_line
    monkeypatch.setattr(voice_status, "_statement_line", lambda db, c, now: (real(db, c, now)[0] + " राशि ₹5 है।", real(db, c, now)[1]))
    reply, _ = reply_context_for_text(QUERY, "R-10", world["settings"], PHONE_A)
    assert reply == safe_fallback("R-10")
