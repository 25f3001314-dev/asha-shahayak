import argparse
import json

from asha_shahayak import cli
from asha_shahayak.db.enums import ClaimStatus, Role
from asha_shahayak.db.models import User
from tests.test_database_foundation import add, make_claim, make_worker


def test_demo_fast_forward_uses_only_demo_officers_and_real_transitions(
    db, settings, monkeypatch, capsys
):
    settings.asha_demo_mode = True
    anm = add(
        db,
        User,
        username="demo-anm-zz",
        display_name="Demo ANM",
        password_hash="!demo-account-no-login",
        role=Role.ANM.value,
        state_code="ZZ",
        district_code="D1",
        block_code="B1",
    )
    bcpm = add(
        db,
        User,
        username="demo-bcpm-zz",
        display_name="Demo BCPM",
        password_hash="!demo-account-no-login",
        role=Role.BCPM.value,
        state_code="ZZ",
        district_code="D1",
        block_code="B1",
    )
    worker = make_worker(
        db,
        asha_id="DEMO-ASHA-TEST",
        state_code="ZZ",
        district_code="D1",
        block_code="B1",
        assigned_anm_user_id=anm.id,
        assigned_bcpm_user_id=bcpm.id,
    )
    claim = make_claim(
        db,
        worker=worker,
        state_code="ZZ",
        status=ClaimStatus.ANM_VERIFICATION_PENDING.value,
        calculated_amount_paise=10_000,
        submitted_amount_paise=10_000,
    )
    db.commit()
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    assert cli._demo_fast_forward(argparse.Namespace(claim_id=str(claim.id))) == 0

    output = json.loads(capsys.readouterr().out)
    assert output["marker"] == "SYNTHETIC/डेमो"
    assert output["stages_advanced"] == ["anm", "bcpm"]
    assert output["claim_status"] == ClaimStatus.BCPM_VERIFIED.value
    assert output["payment_created"] is False
