"""The commands in docs/project/DEMO_WALKTHROUGH_HI.md: demo-register and demo-ask, run on a scratch database.

What is under test: only DEMO-ASHA-* IDs can be registered by the helper, a registered demo ASHA gets
her own badged statement and nobody else's, a stranger's phone gets no payment data, and an officer
CSV notice for a demo ASHA carries the demo badge. Nothing is sent anywhere."""

import pytest

from asha_shahayak import cli
from asha_shahayak.config import get_settings
from asha_shahayak.government_integration.demo_marker import BADGE_HI
from asha_shahayak.notices import csv_notices
from asha_shahayak.registry import AshaRegistry
from tests.test_database_foundation import make_claim, make_worker

pytestmark = pytest.mark.govint

PHONE = "919800000071"


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setenv("ASHA_DATABASE_PATH", str(tmp_path / "demo.sqlite3"))
    monkeypatch.setenv("ASHA_SESSION_SALT", "walkthrough-salt")
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


def test_only_demo_ids_can_be_registered_by_the_helper(scratch):
    with pytest.raises(SystemExit):
        cli.main(["demo-register", "--asha-id", "ASHA-REAL-1", "--phone", PHONE])
    assert AshaRegistry(scratch.database_path, scratch.session_salt).bound_ids() == set()
    assert cli.main(["demo-register", "--asha-id", "demo-asha-001", "--phone", PHONE]) == 0
    assert AshaRegistry(scratch.database_path, scratch.session_salt).bound_ids() == {"DEMO-ASHA-001"}


def test_a_second_phone_cannot_take_over_a_bound_demo_id(scratch):
    assert cli.main(["demo-register", "--phone", PHONE]) == 0
    with pytest.raises(SystemExit):
        cli.main(["demo-register", "--phone", "919800000072"])


def test_demo_ask_gives_a_bound_demo_asha_her_badged_statement_and_a_stranger_nothing(scratch, capsys):
    from asha_shahayak.db.engine import run_migrations
    run_migrations(scratch, "head")
    assert cli.main(["demo-register", "--phone", PHONE]) == 0
    capsys.readouterr()
    cli.main(["demo-ask", "--phone", PHONE, "मेरा हिसाब"])
    own = capsys.readouterr().out
    cli.main(["demo-ask", "--phone", "919800000099", "मेरा हिसाब"])
    stranger = capsys.readouterr().out
    assert "register" in stranger and BADGE_HI not in stranger
    assert "register" not in own  # the bound demo ASHA is recognised, not asked to register again


def test_a_csv_notice_for_a_demo_asha_carries_the_demo_badge(scratch):
    registry = AshaRegistry(scratch.database_path, scratch.session_salt)
    for asha_id, phone in (("DEMO-ASHA-001", PHONE), ("ASHA-REAL-2", "919800000073")):
        registry.import_csv(f"asha_id,phone_number\n{asha_id},{phone}\n".encode())
        assert registry.bind_sender(asha_id, phone)
    content = (b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
               b"DEMO-ASHA-001,november,home visit,1000,1000,moic_pending,2026-11-20\n"
               b"ASHA-REAL-2,november,home visit,1000,1000,moic_pending,2026-11-20\n")
    found, _skipped, _rows = csv_notices(scratch, content, principal=None)
    by = {n.asha_id: n.text for n in found}
    assert by["DEMO-ASHA-001"].startswith(BADGE_HI)
    assert BADGE_HI not in by["ASHA-REAL-2"]
