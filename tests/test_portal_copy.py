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


async def test_the_portal_is_short_and_keeps_its_controls(client, make_user):
    await sign_in(client, make_user(Role.MOIC))
    text = (await client.get("/dashboard")).text
    for gone in ("Block Officer", "Updates automatically", "How this works", "ASHA records, officer status updates"):
        assert gone not in text
    assert "<h1>MOIC Portal</h1>" in text and "चिकित्सा अधिकारी प्रभारी (MOIC) पोर्टल" in text
    assert "updated <span" in text and "Sign out" in text and CSRF_FIELD.search(text)
    assert 'action="/dashboard/data"' in text and 'action="/dashboard/registry/reset"' in text
    assert text.count("<summary>CSV format</summary>") == 1
    assert text.count("No entries yet") == 4
    visible = re.sub(r"<(script|style)\b.*?</\1>", "", text, flags=re.S)
    visible = re.sub(r"<[^>]+>", " ", visible)
    assert len(visible.split()) < 450, "the portal copy has grown again"


async def test_warnings_show_only_when_actionable(client, make_user):
    await sign_in(client, make_user(Role.MOIC))
    assert 'class="warning"' not in (await client.get("/dashboard")).text  # salt is set in tests


def test_the_voucher_samples_are_linked_and_match_the_files():
    html = (TEMPLATES / "dashboard.html").read_text(encoding="utf-8")
    for name in ("voucher_example", "voucher_template"):
        link = re.search(r'download="%s.csv" href="data:text/csv;charset=utf-8,([^"]*)"' % name, html)
        assert link, name
        assert urllib.parse.unquote(link.group(1)) == (ROOT / "docs/samples" / f"{name}.csv").read_text(encoding="utf-8")
    assert "fictional" in html and "not an approved or paid amount" in html
    assert "does not verify rates" in html


async def test_a_voucher_upload_goes_through_the_portal_and_is_labelled_a_claim(client, make_user):
    await sign_in(client, make_user(Role.MOIC))
    token = CSRF_FIELD.search((await client.get("/dashboard")).text).group(1)
    sample = (ROOT / "docs/samples/voucher_example.csv").read_bytes()
    response = await client.post(
        "/dashboard/status", data={"csrf_token": token}, files={"file": ("v.csv", sample, "text/csv")}
    )
    assert response.status_code == 200 and "3 status rows stored" in response.text
    assert "voucher claim, rate 11 x 4, not verified" in response.text and "rate 33 x 1" in response.text
    assert "paid" not in re.sub(r"<script.*?</script>|<style.*?</style>|<details.*?</details>", "", response.text, flags=re.S).lower().replace("unpaid", "")
    bad = sample.replace(b",44,anm", b",45,anm")
    rejected = await client.post(
        "/dashboard/status", data={"csrf_token": token}, files={"file": ("v.csv", bad, "text/csv")}
    )
    assert "CSV error:" in rejected.text and "row 2" in rejected.text
    assert "3 ASHAs" not in rejected.text and "voucher claim, rate 11 x 4" in rejected.text  # data unchanged
