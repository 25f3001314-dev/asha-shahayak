"""CSV rule v2: the form-shaped officer status file, and the draft rate card from form photos."""

import json
import sqlite3

import pytest

from asha_shahayak import cli
from asha_shahayak.claims_intake import rate_card
from asha_shahayak.claims_intake.readers import ExtractedForm, FormRow, MockDocumentReader, ReaderError
from asha_shahayak.claims_intake.validation import RateCard, demo_rate_card
from asha_shahayak.notices import csv_notices
from asha_shahayak.status import STAGE_LABELS, V2_HEADER, StatusStore, row_is_flagged
from asha_shahayak.validator import validate_reply
from asha_shahayak.whatsapp import reply_context_for_text

from .test_block_payment_records import PHONE, _bound_settings

SAMPLE = "docs/samples/status_v2_sample.csv"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 20


def _csv(*rows: str) -> bytes:
    return ("\n".join([V2_HEADER, *rows]) + "\n").encode()


_COUNT = iter(range(10_000))


def _store(tmp_path):
    return StatusStore(str(tmp_path / f"s{next(_COUNT)}.sqlite3"))


def _import(tmp_path, *rows, rates=None, **kwargs):
    store = _store(tmp_path)
    store.import_csv(_csv(*rows), rates=demo_rate_card() if rates is None else rates, **kwargs)
    return store.all()


# --- the sample from the requirement (Appendix B) ----------------------------------------------
def test_the_sample_imports_row_3_is_flagged_and_row_5_has_no_calculation_check(tmp_path):
    store = _store(tmp_path)
    assert store.import_csv(open(SAMPLE, "rb").read(), rates=demo_rate_card()) == 7
    rows = store.all()
    assert [r["stage"] for r in rows] == [
        "paid", "bam_pending", "moic_pending", "bcpm_pending", "paid", "returned", "rejected"]
    assert [r["flagged"] for r in rows] == [False, False, True, False, False, False, False]
    assert rows[2]["row_flags"] == "amount_mismatch"
    assert rows[4]["row_flags"] == "rate_not_verified_info" and rows[4]["units"] is None
    assert rows[5]["remark"].startswith("रजिस्टर") and rows[5]["approved_amount"] == 0


def test_without_demo_mode_no_rate_is_verified_so_nothing_is_calculated(tmp_path, monkeypatch):
    monkeypatch.delenv("ASHA_DEMO_MODE", raising=False)
    store = _store(tmp_path)
    store.import_csv(open(SAMPLE, "rb").read())
    assert not any(r["flagged"] for r in store.all())
    assert {r["row_flags"] for r in store.all() if r["head"].startswith("A")} == {"rate_not_verified_info"}
    monkeypatch.setenv("ASHA_DEMO_MODE", "1")
    other = StatusStore(str(tmp_path / "o.sqlite3"))
    other.import_csv(open(SAMPLE, "rb").read())
    assert [r["flagged"] for r in other.all()][2] is True


# --- stages -------------------------------------------------------------------------------------
@pytest.mark.parametrize("stage", ["anm_pending", "bcpm_pending", "moic_pending", "bam_pending", "paid"])
def test_every_non_remark_stage_is_accepted(tmp_path, stage):
    rows = _import(tmp_path, f"ASHA-1,march,A5,3,300,300,{stage},2026-03-28,")
    assert rows[0]["stage"] == stage and rows[0]["remark"] is None and not rows[0]["flagged"]


@pytest.mark.parametrize("stage", ["returned", "rejected"])
def test_returned_and_rejected_need_a_remark_and_zero_approved(tmp_path, stage):
    rows = _import(tmp_path, f"ASHA-1,march,A5,3,300,0,{stage},2026-03-28,फ़ोटो दोबारा भेजें")
    assert rows[0]["stage"] == stage and rows[0]["remark"] == "फ़ोटो दोबारा भेजें"
    with pytest.raises(ValueError, match=f"remark is required for stage {stage} on row 2"):
        _import(tmp_path, f"ASHA-1,march,A5,3,300,0,{stage},2026-03-28,")
    with pytest.raises(ValueError, match="approved_amount must be 0 .* on row 2"):
        _import(tmp_path, f"ASHA-1,march,A5,3,300,300,{stage},2026-03-28,कारण")


def test_new_stages_have_labels():
    for stage in ("bcpm_pending", "returned", "rejected"):
        assert STAGE_LABELS[stage]


def test_the_voucher_format_still_refuses_paid_and_the_old_formats_are_unchanged(tmp_path):
    store = _store(tmp_path)
    voucher = b"asha_id,month,voucher_line,activity,count,rate_rupees,amount_rupees,stage,stage_date\nA-1,march,1,x,1,10,,paid,\n"
    with pytest.raises(ValueError, match="unknown stage on row 2: paid"):
        store.import_csv(voucher)
    with pytest.raises(ValueError, match="unknown stage"):
        store.import_csv(b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\nA-1,march,x,1,1,returned,\n")
    store.import_csv(b"activity,month,status,amount\nhome_visit,april,paid,100\n")
    assert store.all()[0]["stage"] == "paid" and "units" not in store.all()[0]


# --- format errors reject the whole file with the row number ---------------------------------
@pytest.mark.parametrize("row, message", [
    ("ASHA-1,marchh,A5,3,300,300,moic_pending,,", "invalid month on row 3"),
    ("ASHA-1,march,A5,3,300,300,done,,", "unknown stage on row 3"),
    ("ASHA-1,march,A5,2.5,300,300,moic_pending,,", "units must be a whole number on row 3"),
    ("ASHA-1,march,A5,-1,300,300,moic_pending,,", "units must be a whole number on row 3"),
    ("ASHA-1,march,A5,3,30.5,300,moic_pending,,", "claimed_amount must be a whole number on row 3"),
    ("ASHA-1,march,A5,3,300,-1,moic_pending,,", "approved_amount must be a whole number on row 3"),
    ("ASHA-1,march,A5,3,,300,moic_pending,,", "claimed_amount must be a whole number on row 3"),
    ("ASHA-1,march,A5,,300,300,moic_pending,,", "units is required for form activity A5 on row 3"),
    ("ASHA-1,march,A99,3,300,300,moic_pending,,", "A1 to A74"),
    ("ASHA-1,march,A0,3,300,300,moic_pending,,", "A1 to A74"),
    ("ASHA-1,march,,3,300,300,moic_pending,,", "head is required"),
    ("ASHA-1,march,A5,3,300,300,moic_pending,28-03-2026,", "stage_date must be YYYY-MM-DD on row 3"),
    (",march,A5,3,300,300,moic_pending,,", "asha_id is required on row 3"),
    ("ASHA-1,march,A5,3,300,300,moic_pending,,,extra", "wrong number of columns on row 3"),
    ("ASHA-1,march,A5,3,300,300", "wrong number of columns on row 3"),
])
def test_format_errors_reject_the_whole_file_with_the_row_number(tmp_path, row, message):
    store = _store(tmp_path)
    good = "ASHA-1,march,A5,3,300,300,anm_pending,,"
    with pytest.raises(ValueError, match=message):
        store.import_csv(_csv(good, row), rates=demo_rate_card())
    assert store.all() == []


def test_decimal_or_negative_units_on_an_old_style_head_also_reject_the_file(tmp_path):
    for bad in ("1.5", "-2", "x"):
        with pytest.raises(ValueError, match="units must be a whole number on row 2"):
            _import(tmp_path, f"ASHA-1,march,vaccination,{bad},300,300,moic_pending,,")


def test_a_bad_header_names_all_four_formats(tmp_path):
    with pytest.raises(ValueError, match="rule v2"):
        _store(tmp_path).import_csv(b"a,b\n1,2\n")


# --- semantic flags: the file is stored, the row is marked -----------------------------------
def _flags(tmp_path, row, **kwargs):
    return _import(tmp_path, row, **kwargs)[0]["row_flags"]


def test_claimed_not_units_times_rate_is_flagged(tmp_path):
    assert _flags(tmp_path, "ASHA-1,march,A12,5,900,900,moic_pending,,") == "amount_mismatch"


def test_approved_above_claimed_and_above_computed_are_flagged(tmp_path):
    assert _flags(tmp_path, "ASHA-1,march,A5,3,300,400,moic_pending,,") == "approved_above_claimed,approved_above_computed"
    assert _flags(tmp_path, "ASHA-1,march,A5,3,350,310,moic_pending,,") == "amount_mismatch,approved_above_computed"


def test_a_repeated_row_is_flagged_not_rejected(tmp_path):
    rows = _import(tmp_path, "ASHA-1,march,A5,3,300,300,anm_pending,,", "asha-1,MARCH,a5,3,300,300,anm_pending,,")
    assert [r["flagged"] for r in rows] == [False, True] and rows[1]["head"] == "A5"
    assert "duplicate_row" in rows[1]["row_flags"]


def test_an_asha_missing_from_the_registry_is_flagged_only_when_a_registry_is_given(tmp_path):
    row = "ASHA-9,march,A5,3,300,300,anm_pending,,"
    assert _import(tmp_path, row)[0]["flagged"] is False
    assert _import(tmp_path, row, registered_ids={"ASHA-1"})[0]["row_flags"] == "asha_not_registered"
    assert _import(tmp_path, row, registered_ids={"ASHA-9"})[0]["flagged"] is False


def test_a_head_without_a_verified_rate_gets_only_an_info_note(tmp_path):
    row = _import(tmp_path, "ASHA-1,march,A20,4,999,1,moic_pending,,")[0]  # A20 has no rate
    assert row["row_flags"] == "rate_not_verified_info" and row["flagged"] is False
    assert _import(tmp_path, "ASHA-1,march,A20,4,999,1,moic_pending,,", rates=RateCard())[0]["flagged"] is False


def test_an_unknown_old_style_head_is_stored_with_no_calculation_check(tmp_path):
    row = _import(tmp_path, "ASHA-1,march,some new activity,,500,500,anm_pending,,")[0]
    assert row["head"] == "some new activity" and row["units"] is None and row["row_flags"] == "rate_not_verified_info"


def test_zero_units_and_a_blank_stage_date_are_accepted(tmp_path):
    row = _import(tmp_path, "ASHA-1,march,A5,0,0,0,anm_pending,,")[0]
    assert row["units"] == 0 and row["stage_date"] is None and not row["flagged"]


# --- storage ------------------------------------------------------------------------------------
def test_units_use_the_unit_count_column_and_remark_is_added_by_alter(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE officer_status (id INTEGER PRIMARY KEY AUTOINCREMENT, asha_id TEXT, "
                   "month TEXT NOT NULL, head TEXT NOT NULL, claimed_amount INTEGER, "
                   "approved_amount INTEGER NOT NULL, stage TEXT NOT NULL, stage_date TEXT)")
    store = StatusStore(path)
    store.import_csv(_csv("ASHA-1,march,A5,3,300,300,anm_pending,,"), rates=demo_rate_card())
    with sqlite3.connect(path) as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(officer_status)")}
        assert {"unit_count", "remark", "row_flags"} <= columns and "units" not in columns
        assert db.execute("SELECT unit_count FROM officer_status").fetchone() == (3,)


def test_old_format_rows_are_returned_exactly_as_before(tmp_path):
    store = _store(tmp_path)
    store.import_csv(b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\nASHA-1,march,vaccination,250,300,paid,2026-03-28\n")
    assert store.all() == [{"asha_id": "ASHA-1", "month": "march", "head": "vaccination",
                            "claimed_amount": 250, "approved_amount": 300, "stage": "paid", "stage_date": "2026-03-28"}]


# --- replies: a flagged row is 'जाँच में', never settled ------------------------------------
def _settings(tmp_path, *rows):
    database = str(tmp_path / "v.sqlite3")
    StatusStore(database).import_csv(_csv(*rows), rates=demo_rate_card())
    return _bound_settings(database)


def _ask(settings, text="vaccination march count 3 amount 300"):
    reply, facts = reply_context_for_text(text, "R-1", settings, PHONE)
    assert validate_reply(reply, facts)[0], reply
    return reply


def test_a_flagged_paid_row_is_said_to_be_under_check_not_paid(tmp_path):
    settings = _settings(tmp_path, "ASHA-1,march,vaccination,,300,300,paid,2026-03-28,",
                         "ASHA-1,march,vaccination,,300,300,paid,2026-03-28,")
    reply = _ask(settings)
    assert "जाँच में" in reply and "भुगतान हो चुका" not in reply


def test_an_unflagged_paid_row_keeps_the_existing_wording(tmp_path):
    settings = _settings(tmp_path, "ASHA-1,march,vaccination,,300,300,paid,2026-03-28,")
    assert "भुगतान हो चुका है: ₹300" in _ask(settings)


def test_a_flagged_row_in_another_stage_is_also_under_check(tmp_path):
    settings = _settings(tmp_path, "ASHA-1,march,vaccination,,300,300,moic_pending,,",
                         "ASHA-1,march,vaccination,,300,300,moic_pending,,")
    reply = _ask(settings)
    assert "जाँच में" in reply and "MOIC approval pending" not in reply


@pytest.mark.parametrize("stage, word", [("returned", "लौटाया"), ("rejected", "अस्वीकृत")])
def test_returned_and_rejected_replies_give_the_reason_from_the_remark(tmp_path, stage, word):
    settings = _settings(tmp_path, f"ASHA-1,march,vaccination,,300,0,{stage},2026-03-28,फ़ोटो साफ़ नहीं है")
    reply = _ask(settings)
    assert word in reply and "कारण: फ़ोटो साफ़ नहीं है" in reply and "सामान्य चक्र" not in reply


def test_bcpm_pending_is_said_in_the_reply(tmp_path):
    settings = _settings(tmp_path, "ASHA-1,march,vaccination,,300,300,bcpm_pending,,")
    assert "BCPM verification pending" in _ask(settings)


def test_the_notice_for_a_flagged_row_says_under_check(tmp_path):
    settings = _settings(tmp_path, "ASHA-1,march,vaccination,,300,300,paid,2026-03-28,")
    content = _csv("ASHA-1,march,vaccination,,300,300,paid,2026-03-28,", "ASHA-1,march,vaccination,,300,300,paid,2026-03-28,")
    notices, _, _ = csv_notices(settings, content, principal=None)
    first, second = notices[0].text.split("\n")[:2]  # the repeated (second) row is the flagged one
    assert "भुगतान हो चुका" in first and "जाँच में" in second and "भुगतान हो चुका" not in second
    notices, _, _ = csv_notices(
        settings, _csv("ASHA-1,march,vaccination,,300,0,rejected,,सही नहीं"), principal=None)
    assert "अस्वीकृत" in notices[0].text and "कारण: सही नहीं" in notices[0].text


def test_the_pending_calculation_counts_bcpm_pending(tmp_path):
    import inspect
    from asha_shahayak import data_handler
    assert "bcpm_pending" in inspect.getsource(data_handler)


def test_row_is_flagged_is_false_for_rows_of_other_formats():
    assert not row_is_flagged({"source": "voucher", "row_flags": "amount_mismatch"})


# --- the rate card draft (P2) -----------------------------------------------------------------
def _page(*rows):
    return ExtractedForm(rows=[FormRow(serial=s, activity_text=a, unit_rate_paise=r, confidence=0.9) for s, a, r in rows],
                         reader="mock")


def _photo(tmp_path, name="p1.jpg"):
    path = tmp_path / name
    path.write_bytes(JPEG)
    return str(path)


def test_the_draft_has_every_row_unverified_and_invents_nothing(tmp_path):
    reader = MockDocumentReader(_page(("A5", "टीकाकरण", 10000), ("A2", "x", None)), _page(("A9", "y", 5050)))
    rows = rate_card.draft_from_images([_photo(tmp_path), _photo(tmp_path, "p2.jpg")], reader)
    assert [r["serial"] for r in rows] == ["A2", "A5", "A9"]
    assert {r["verified"] for r in rows} == {"false"} and {r["source_ref"] for r in rows} == {""}
    assert [r["rate_rupees"] for r in rows] == ["", "100", "50.50"]


def test_a_serial_read_with_two_rates_keeps_none(tmp_path):
    reader = MockDocumentReader(_page(("A5", "x", 10000)), _page(("A5", "x", 12000)))
    rows = rate_card.draft_from_images([_photo(tmp_path), _photo(tmp_path, "p2.jpg")], reader)
    assert rows[0]["rate_rupees"] == "" and "differently" in rows[0]["note"]


def test_bad_inputs_stop_the_draft(tmp_path):
    bad = tmp_path / "x.txt"
    bad.write_bytes(b"hello")
    with pytest.raises(rate_card.RateCardError, match="not a JPEG"):
        rate_card.draft_from_images([str(bad)], MockDocumentReader(_page()))
    with pytest.raises(rate_card.RateCardError, match="could not be read"):
        rate_card.draft_from_images([_photo(tmp_path)], MockDocumentReader(ReaderError("timeout")))
    with pytest.raises(rate_card.RateCardError):
        rate_card.draft_from_images([], MockDocumentReader(_page()))


def test_cli_writes_the_draft_and_verify_needs_a_source(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("asha_shahayak.claims_intake.readers.build_reader",
                        lambda settings: MockDocumentReader(_page(("A5", "x", 10000), ("A6", "y", None))))
    out = str(tmp_path / "draft.csv")
    assert cli.main(["rate-card-draft", _photo(tmp_path), "--output", out]) == 0
    assert json.loads(capsys.readouterr().out) == {"rows": 2, "output": out, "all_verified": False}
    assert {r["verified"] for r in rate_card.read_rows(out)} == {"false"}

    with pytest.raises(SystemExit, match="source reference is required"):
        cli.main(["rate-card-verify", "--file", out, "--serial", "A5", "--source", "  "])
    with pytest.raises(SystemExit, match="has no rate"):
        cli.main(["rate-card-verify", "--file", out, "--serial", "A6", "--source", "Order 1"])
    with pytest.raises(SystemExit, match="not in the draft"):
        cli.main(["rate-card-verify", "--file", out, "--serial", "A7", "--source", "Order 1"])
    assert {r["verified"] for r in rate_card.read_rows(out)} == {"false"}

    assert cli.main(["rate-card-verify", "--file", out, "--serial", "a5", "--source", "Order 1"]) == 0
    rows = {r["serial"]: r for r in rate_card.read_rows(out)}
    assert rows["A5"]["verified"] == "true" and rows["A5"]["source_ref"] == "Order 1" and rows["A6"]["verified"] == "false"
    # a draft holding verified rows is not overwritten without --force
    with pytest.raises(SystemExit, match="--force"):
        cli.main(["rate-card-draft", _photo(tmp_path), "--output", out])


def test_the_default_draft_path_is_the_one_in_the_requirement():
    assert rate_card.DEFAULT_DRAFT == "data/incentive_rate_card_form_draft.csv"


def test_no_payment_columns_are_written_by_the_new_code():
    import pathlib
    for name in ("asha_shahayak/claims_intake/rate_card.py",):
        assert "paid_amount_paise" not in pathlib.Path(name).read_text()
