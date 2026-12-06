"""The voucher-shaped CSV: one row = one printed voucher line, amount = what the voucher claims."""

import pytest

from asha_shahayak.config import Settings
from asha_shahayak.notices import csv_notices
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.status import VOUCHER_HEADER, StatusStore
from asha_shahayak.validator import validate_reply
from asha_shahayak.whatsapp import reply_context_for_text

from .test_block_payment_records import PHONE, _bound_settings

HEADER = VOUCHER_HEADER


def _csv(*rows: str) -> bytes:
    return ("\n".join([HEADER, *rows]) + "\n").encode()


def _store(tmp_path):
    return StatusStore(str(tmp_path / "s.sqlite3"))


def test_a_valid_voucher_file_is_stored_with_a_computed_claim(tmp_path):
    store = _store(tmp_path)
    count = store.import_csv(_csv(
        "asha-1,March,1,EXAMPLE टीकाकरण सत्र,3,22,,moic_pending,2026-03-28",
        "ASHA-1,march,2,EXAMPLE meeting,1,33,33,anm_pending,",
    ))
    rows = store.all()
    assert count == 2
    assert rows[0]["asha_id"] == "ASHA-1" and rows[0]["claimed_amount"] == 66
    assert rows[0]["unit_count"] == 3 and rows[0]["rate_rupees"] == 22 and rows[0]["voucher_line"] == "1"
    assert rows[0]["head"] == "EXAMPLE टीकाकरण सत्र" and rows[0]["source"] == "voucher"
    assert rows[0]["approved_amount"] is None and rows[1]["claimed_amount"] == 33
    assert rows[1]["stage_date"] is None


def test_the_sample_files_upload_and_the_template_is_only_a_header(tmp_path):
    store = _store(tmp_path)
    example = open("docs/samples/voucher_example.csv", "rb").read()
    assert store.import_csv(example) == 3
    assert "fictional" in example.decode()
    template = open("docs/samples/voucher_template.csv", "rb").read()
    assert template.decode().strip() == HEADER
    assert store.import_csv(template, replace=True) == 0


@pytest.mark.parametrize(
    "row, message",
    [
        ("ASHA-1,march,1,x,3,22,67,anm_pending,", "does not equal count x rate_rupees (3 x 22 = 66) on row 2"),
        ("ASHA-1,march,1,x,3,22,,paid,", "unknown stage on row 2: paid"),
        ("ASHA-1,march,1,x,2.5,22,,anm_pending,", "count must be a whole number on row 2"),
        ("ASHA-1,march,1,x,0,22,,anm_pending,", "count must be at least 1 on row 2"),
        ("ASHA-1,march,1,x,3,-5,,anm_pending,", "rate_rupees must be a whole number on row 2"),
        ("ASHA-1,march,1,x,3,,,anm_pending,", "rate_rupees must be a whole number on row 2"),
        ("ASHA-1,marchh,1,x,3,22,,anm_pending,", "invalid month on row 2"),
        (",march,1,x,3,22,,anm_pending,", "asha_id is required on row 2"),
        ("ASHA-1,march,,x,3,22,,anm_pending,", "voucher_line is required"),
        ("ASHA-1,march,1,,3,22,,anm_pending,", "activity is required"),
        ("ASHA-1,march,1,x,3,22,,anm_pending,28-03-2026", "stage_date must be YYYY-MM-DD on row 2"),
        ("ASHA-1,march,1,x,3,22,,anm_pending,,extra", "too many columns on row 2"),
    ],
)
def test_invalid_voucher_rows_are_rejected_with_the_row_number(tmp_path, row, message):
    store = _store(tmp_path)
    with pytest.raises(ValueError, match=message.replace("(", r"\(").replace(")", r"\)")):
        store.import_csv(_csv(row))
    assert store.all() == []


def test_the_second_bad_row_is_numbered_and_the_whole_file_is_refused(tmp_path):
    store = _store(tmp_path)
    store.import_csv(_csv("ASHA-1,march,1,keep me,1,10,,anm_pending,"))
    with pytest.raises(ValueError, match="row 3"):
        store.import_csv(_csv("ASHA-2,march,1,ok,1,10,,anm_pending,", "ASHA-2,march,2,bad,1,10,99,anm_pending,"), replace=True)
    assert [row["head"] for row in store.all()] == ["keep me"]  # existing data untouched


def test_a_repeated_voucher_line_for_one_asha_and_month_is_refused(tmp_path):
    with pytest.raises(ValueError, match="repeated"):
        _store(tmp_path).import_csv(_csv(
            "ASHA-1,march,1,a,1,10,,anm_pending,", "ASHA-1,march,1,b,1,10,,anm_pending,"))


def test_the_two_existing_formats_still_upload_unchanged(tmp_path):
    store = _store(tmp_path)
    store.import_csv(b"asha_id,month,head,claimed_amount,approved_amount,stage,stage_date\n"
                     b"ASHA-1,march,vaccination,250,300,paid,2026-03-28\n")
    store.import_csv(b"activity,month,status,amount\nhome_visit,april,moic_pending,100\n")
    assert store.all() == [
        {"asha_id": "ASHA-1", "month": "march", "head": "vaccination", "claimed_amount": 250,
         "approved_amount": 300, "stage": "paid", "stage_date": "2026-03-28"},
        {"asha_id": None, "month": "april", "head": "home_visit", "claimed_amount": None,
         "approved_amount": 100, "stage": "moic_pending", "stage_date": None},
    ]


def test_an_old_database_without_the_voucher_columns_is_upgraded_in_place(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.sqlite3")
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE officer_status (id INTEGER PRIMARY KEY AUTOINCREMENT, asha_id TEXT, "
                   "month TEXT NOT NULL, head TEXT NOT NULL, claimed_amount INTEGER, "
                   "approved_amount INTEGER NOT NULL, stage TEXT NOT NULL, stage_date TEXT)")
        db.execute("INSERT INTO officer_status (asha_id, month, head, claimed_amount, approved_amount, stage, stage_date)"
                   " VALUES ('ASHA-1','march','old',5,5,'paid','2026-01-01')")
    store = StatusStore(path)
    assert store.all()[0]["head"] == "old" and "source" not in store.all()[0]
    store.import_csv(_csv("ASHA-1,april,1,new,2,5,,anm_pending,"))
    assert len(store.all()) == 2


def _voucher_settings(tmp_path, stage="moic_pending"):
    database = str(tmp_path / "v.sqlite3")
    store = StatusStore(database)
    store.import_csv(_csv(f"ASHA-1,march,1,vaccination,3,22,,{stage},2026-04-05"))
    return _bound_settings(database)


@pytest.mark.parametrize("stage", ["anm_pending", "moic_pending", "bam_pending"])
def test_the_reply_calls_a_voucher_amount_a_claim_and_never_approved_or_paid(tmp_path, stage):
    settings = _voucher_settings(tmp_path, stage)
    reply, facts = reply_context_for_text("vaccination march count 3 amount 66", "R-1", settings, PHONE)
    assert "वाउचर पर दावा: ₹66" in reply
    assert "मंज़ूर या भुगतान की गई नहीं" in reply and "जाँचा नहीं" in reply
    assert "भुगतान हो चुका" not in reply and "paid" not in reply.lower()
    assert facts.get("approved_amount") is None
    assert validate_reply(reply, facts)[0]


def test_an_unsupported_voucher_amount_is_still_caught_by_the_validator(tmp_path):
    settings = _voucher_settings(tmp_path)
    reply, facts = reply_context_for_text("vaccination march count 3 amount 66", "R-1", settings, PHONE)
    assert not validate_reply(reply.replace("₹66", "₹660"), facts)[0]


def test_the_queued_notice_says_claim_not_approved_or_paid(tmp_path):
    settings = _voucher_settings(tmp_path, "bam_pending")
    notices, skipped, rows = csv_notices(settings, _csv("ASHA-1,march,1,vaccination,3,22,,bam_pending,2026-04-05"), principal=None)
    assert rows == 1 and len(notices) == 1 and not skipped
    text = notices[0].text
    assert "वाउचर पर दावा: ₹66" in text and "मंज़ूर या भुगतान की गई नहीं" in text
    assert "भुगतान हो चुका" not in text
