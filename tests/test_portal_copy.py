"""The portal copy is short, says MOIC, and keeps its controls and honesty labels."""

import re
import urllib.parse
from pathlib import Path

from asha_shahayak.db.enums import Role
from .conftest import TEST_PASSWORD
from .test_dashboard_security import CSRF_FIELD, sign_in

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "asha_shahayak" / "templates"


def test_no_block_officer_wording_in_templates_or_python_strings():
    pattern = re.compile(r"block\s+officer", re.I)
    for path in [*TEMPLATES.glob("*.html"), *(ROOT / "asha_shahayak").glob("*.py")]:
        assert not pattern.search(path.read_text(encoding="utf-8")), path.name


async def test_the_old_portal_page_is_gone_and_officers_land_on_approvals(client, make_user):
    await sign_in(client, make_user(Role.MOIC))
    gone = await client.get("/dashboard")
    assert gone.status_code == 303 and gone.headers["location"] == "/dashboard/approvals"
    assert not (TEMPLATES / "dashboard.html").exists()
    text = (await client.get("/dashboard/approvals")).text
    assert "चिकित्सा अधिकारी प्रभारी (MOIC) पोर्टल" in text and "Sign out" in text and CSRF_FIELD.search(text)
    assert "Block Officer" not in text and "No entries yet" not in text


async def test_a_voucher_upload_stays_a_claim_never_an_approval(client, make_user, settings):
    from urllib.parse import unquote_plus

    from asha_shahayak.status import StatusStore

    await sign_in(client, make_user(Role.MOIC))
    token = CSRF_FIELD.search((await client.get("/dashboard/approvals")).text).group(1)
    sample = (ROOT / "docs/samples/voucher_example.csv").read_bytes()
    response = await client.post(
        "/dashboard/status", data={"csrf_token": token}, files={"file": ("v.csv", sample, "text/csv")}
    )
    assert response.status_code == 303 and "3 status rows stored" in unquote_plus(response.headers["location"])
    rows = StatusStore(settings.database_path).all()
    assert len(rows) == 3 and all(r["approved_amount"] is None and r["stage"] != "paid" for r in rows)
    bad = sample.replace(b",44,anm", b",45,anm")
    rejected = await client.post(
        "/dashboard/status", data={"csrf_token": token}, files={"file": ("v.csv", bad, "text/csv")}
    )
    message = unquote_plus(rejected.headers["location"])
    assert "CSV error:" in message and "row 2" in message
    assert len(StatusStore(settings.database_path).all()) == 3  # data unchanged
