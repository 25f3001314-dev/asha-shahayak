"""Engine 1 (checks) and engine 2 (messages) of photo claims. Pure code, no database."""

from datetime import date

import pytest

from asha_shahayak.claims_intake import messages
from asha_shahayak.claims_intake.readers import ExtractedForm, FormRow
from asha_shahayak.claims_intake.validation import (
    DEMO_RATES_RUPEES, RateCard, Verdict, active_rate_card, demo_rate_card, semantic_row_issues, validate_form,
)
from asha_shahayak.validator import validate_reply
from asha_shahayak.factset import FactSet
from tests.conftest import make_settings

TODAY = date(2026, 12, 5)


def row(serial="A5", units=3, amount=30000, confidence=0.95, text=None):
    return FormRow(serial, text, units, amount, None, confidence)


def form(rows=None, **kw):
    fields = dict(month=11, year=2026, asha_id="ASHA-A", total_paise=None, signature_present=True, reader="mock",
                  rows=rows if rows is not None else [row(), row("A12", 2, 40000)])
    fields.update(kw)
    return ExtractedForm(**fields)


def check(f=None, rates=None, **kw):
    kw.setdefault("bound_asha_id", "ASHA-A")
    return validate_form(f or form(), rates=rates or demo_rate_card(), today=TODAY, **kw)


def codes(result):
    return result.codes()


# --- the rate card ----------------------------------------------------------------------------
def test_demo_rates_exist_only_in_demo_mode(tmp_path):
    assert DEMO_RATES_RUPEES == {"A5": 100, "A12": 200, "A40": 50}
    assert active_rate_card(make_settings(tmp_path)).entries == {}
    card = active_rate_card(make_settings(tmp_path, demo_mode=True))
    assert {s: e.rate_paise for s, e in card.entries.items()} == {"A5": 10000, "A12": 20000, "A40": 5000}
    assert all(e.basis == "demo" and e.label_hi == "डेमो दर" for e in card.entries.values())


def test_without_demo_mode_no_form_can_be_priced():
    result = check(rates=RateCard())
    assert result.verdict is Verdict.INCOMPLETE and set(codes(result)) == {"rate_unverified"}
    assert result.rows == []


def test_a_serial_with_no_rate_is_never_priced_at_zero():
    result = check(form([row("A99", 2, 100)]))
    assert result.verdict is Verdict.INCOMPLETE and codes(result)[0] == "rate_unverified"


# --- the verdicts -----------------------------------------------------------------------------
def test_a_clean_form_is_ok_and_priced_by_us_in_paise():
    result = check(form(total_paise=70000))
    assert result.verdict is Verdict.OK and (result.year, result.month) == (2026, 11)
    assert [(r.serial, r.units, r.rate_paise, r.amount_paise) for r in result.rows] == [
        ("A5", 3, 10000, 30000), ("A12", 2, 20000, 40000)]
    assert result.total_paise == 70000 and result.rate_basis == "demo"
    assert codes(result) == ["demo_rate"]  # an info note, not a flag


def test_a_wrong_amount_is_flagged_and_our_figure_is_used():
    result = check(form([row("A5", 3, 35000)]))
    assert result.verdict is Verdict.REVIEW and "amount_mismatch" in codes(result)
    assert result.rows[0].amount_paise == 30000 and result.rows[0].read_amount_paise == 35000
    assert result.rows[0].flags == ("amount_mismatch",)


def test_a_wrong_total_is_flagged():
    result = check(form(total_paise=99900))
    assert result.verdict is Verdict.REVIEW and "total_mismatch" in codes(result) and result.total_paise == 70000


def test_low_or_unknown_confidence_is_flagged_for_the_asha_and_the_moic():
    low = check(form([row(confidence=0.5)]))
    assert low.verdict is Verdict.REVIEW and low.rows[0].flags == ("low_confidence",)
    unknown = check(form([row(confidence=None)]))
    assert unknown.verdict is Verdict.REVIEW and unknown.rows[0].flags == ("confidence_unknown",)
    assert check(form([row(confidence=0.8)])).verdict is Verdict.OK  # at the threshold is fine


def test_a_value_read_this_poorly_counts_as_not_read():
    result = check(form([row(confidence=0.1)]))
    assert result.verdict is Verdict.INCOMPLETE and "unreadable_value" in codes(result) and not result.rows


def test_the_same_activity_twice_is_incomplete():
    result = check(form([row(), row(units=1, amount=10000)]))
    assert result.verdict is Verdict.INCOMPLETE and "duplicate_activity" in codes(result)


@pytest.mark.parametrize("units, code", [
    (None, "units_missing"), ("", "units_missing"), (-1, "units_invalid"), (2.5, "units_invalid"),
    ("x", "units_invalid"), (True, "units_invalid"), (201, "units_out_of_range"),
])
def test_units_must_be_a_whole_number_in_range(units, code):
    result = check(form([row(units=units, amount=None)]))
    assert result.verdict is Verdict.INCOMPLETE and code in codes(result)


def test_zero_units_are_skipped_and_a_form_of_only_zeros_is_incomplete():
    result = check(form([row(), row("A12", 0, 0)]))
    assert result.verdict is Verdict.OK and [r.serial for r in result.rows] == ["A5"] and "zero_units" in codes(result)
    assert check(form([row(units=0, amount=0)])).verdict is Verdict.INCOMPLETE


def test_period_is_required_and_cannot_be_in_the_future():
    assert "period_missing" in codes(check(form(month=None)))
    assert "period_missing" in codes(check(form(year=None)))
    assert check(form(month=12, year=2026)).verdict is Verdict.OK  # the current month
    future = check(form(month=1, year=2027))
    assert future.verdict is Verdict.INCOMPLETE and "period_future" in codes(future)


def test_the_form_must_be_her_own():
    other = check(form(asha_id="ASHA-B"))
    assert other.verdict is Verdict.INCOMPLETE and "asha_mismatch" in codes(other)
    assert check(form(asha_id="asha-a")).verdict is Verdict.OK  # case does not matter
    unread = check(form(asha_id=None))
    assert unread.verdict is Verdict.REVIEW and "asha_unread" in codes(unread)


def test_an_existing_claim_for_the_month_blocks_unless_it_was_returned():
    for status in ("anm_verification_pending", "moic_approved", "rejected"):
        result = check(existing_claim_status=status)
        assert result.verdict is Verdict.INCOMPLETE and "claim_exists" in codes(result)
    assert check(existing_claim_status="returned_for_correction").verdict is Verdict.OK


def test_missing_signature_and_empty_or_partial_forms():
    assert "signature_missing" in codes(check(form(signature_present=False)))
    assert check(form(signature_present=None)).verdict is Verdict.OK
    empty = check(form(rows=[]))
    assert empty.verdict is Verdict.INCOMPLETE and "no_rows" in codes(empty)
    assert "document_unreadable" in codes(check(form(partial=True)))


def test_an_unnumbered_line_is_found_only_through_the_approved_alias_table():
    line = row(None, text="Home Visit")
    assert "serial_missing" in codes(check(form([line])))
    rates = demo_rate_card()
    rates.aliases = {"home visit": {"A12"}}
    result = check(form([line]), rates=rates)
    assert result.verdict is Verdict.REVIEW or result.verdict is Verdict.OK
    assert [r.serial for r in result.rows] == ["A12"]
    rates.aliases = {"home visit": {"A12", "A5"}}
    assert "ambiguous_activity" in codes(check(form([line]), rates=rates))


def test_every_issue_has_hindi_text_a_row_and_a_fix_for_the_blocking_ones():
    result = check(form([row("A5", 3, 35000, 0.5), row("A99", 1, 100), row("A12", None)]))
    for issue in result.issues:
        assert issue.reason_hi and any("\u0900" <= c <= "\u097f" for c in issue.reason_hi)
        if issue.severity != "info":
            assert issue.fix_hi and issue.row is not None or issue.code == "demo_rate"
    assert {i.row for i in result.issues if i.code in ("rate_unverified", "units_missing")} == {2, 3}


def test_a_result_survives_storage():
    result = check(form([row(confidence=0.5)]))
    from asha_shahayak.claims_intake.validation import ValidationResult
    assert ValidationResult.from_dict(result.as_dict()) == result


# --- the arithmetic shared with the officer CSV ------------------------------------------------
def test_semantic_row_issues_cover_the_csv_rules():
    assert semantic_row_issues(units=3, rate_paise=10000, claimed_paise=30000, approved_paise=30000) == []
    assert [i.code for i in semantic_row_issues(units=3, rate_paise=10000, claimed_paise=35000)] == ["amount_mismatch"]
    assert [i.code for i in semantic_row_issues(units=3, rate_paise=10000, claimed_paise=30000, approved_paise=31000)] == [
        "approved_above_claimed", "approved_above_computed"]
    assert [i.code for i in semantic_row_issues(units=3, rate_paise=10000, claimed_paise=None, approved_paise=31000)] == [
        "approved_above_computed"]
    unverified = semantic_row_issues(units=3, rate_paise=None, claimed_paise=1, approved_paise=999)
    assert [i.code for i in unverified] == ["rate_not_verified_info"] and unverified[0].severity == "info"


# --- messages (engine 2) ----------------------------------------------------------------------
@pytest.mark.parametrize("n, words", [
    (0, "शून्य"), (3, "तीन"), (21, "इक्कीस"), (99, "निन्यानवे"), (100, "एक सौ"), (300, "तीन सौ"),
    (2026, "दो हज़ार छब्बीस"), (100000, "एक लाख"), (123456, "एक लाख तेईस हज़ार चार सौ छप्पन"),
])
def test_numbers_are_spoken_in_words(n, words):
    assert messages.hindi_number(n) == words


def test_number_words_reject_what_they_cannot_say():
    for bad in (-1, 10**9, True, 1.5):
        with pytest.raises(ValueError):
            messages.hindi_number(bad)
    assert messages.rupees_in_words(30000) == "तीन सौ रुपये"
    assert messages.rupees_in_words(30050) == "तीन सौ रुपये पचास पैसे"


def test_the_read_summary_speaks_numbers_asks_yes_no_and_labels_demo_rates():
    text = messages.read_summary(check(form([row("A5", 3, 35000)])))
    assert "तीन सौ रुपये" in text and "संख्या तीन" in text and "नवंबर दो हज़ार छब्बीस" in text
    assert "हाँ या नहीं" in text and "डेमो दर" in text and "असली दरें नहीं" in text
    assert "लिखी राशि" in text  # the mismatch is mentioned, as a note
    assert "₹" not in text and "30000" not in text and "300" not in text  # amounts are words, not digits


def test_the_incomplete_message_says_what_to_fix_and_that_nothing_was_recorded():
    text = messages.incomplete_message(check(form([row("A5", None, None), row("A99", 1, 5)])))
    assert "कुछ दर्ज नहीं हुआ" in text and "पंक्ति 1" in text and "पंक्ति 2" in text and "दोबारा फ़ोटो" in text


def test_no_message_carries_payment_wording_and_every_one_passes_the_reply_validator():
    every = [
        messages.DISABLED, messages.RECEIVED, messages.UNSUPPORTED, messages.TOO_LARGE, messages.UNKNOWN_WORKER,
        messages.STORAGE_DOWN, messages.READ_FAILED, messages.DECLINED, messages.NOTHING_PENDING, messages.ASK_AGAIN,
        messages.CLAIM_FAILED, messages.ALREADY_SEEN, messages.ALREADY_DONE, messages.GENERIC,
        messages.read_summary(check(form(total_paise=70000))), messages.incomplete_message(check(form(rows=[]))),
        messages.confirmed_message(check()),
    ]
    for status in ("anm_verification_pending", "anm_verified", "bcpm_verified", "moic_approved", "rejected",
                   "returned_for_correction"):
        every.append(messages.stage_message({"status": status, "history": []}))
    for text in every:
        assert messages.check_message(text) == [], text
        assert validate_reply(text, FactSet())[0], text
        assert text != messages.GENERIC or text is messages.GENERIC


def test_a_template_with_payment_wording_or_a_bare_amount_is_replaced_by_the_safe_sentence():
    assert messages.finalize("आपका भुगतान हो गया") == messages.GENERIC
    assert messages.finalize("बैंक में राशि") == messages.GENERIC
    assert messages.finalize("राशि ₹300 है") == messages.GENERIC  # an amount no fact backs
    assert messages.finalize("आपका दावा अभी ANM के पास है।") == "आपका दावा अभी ANM के पास है।"


def test_stage_messages_follow_the_claim_and_say_the_role_only():
    stage = lambda s, h=(): messages.stage_message({"status": s, "history": list(h)})
    assert "ANM के पास" in stage("anm_verification_pending") and "BCPM के पास" in stage("anm_verified")
    assert "MOIC के पास" in stage("bcpm_verified") and "मंज़ूर" in stage("moic_approved")
    rejected = stage("rejected", [{"decision": "reject", "role": "moic", "reason": "रजिस्टर से मेल नहीं"}])
    assert "MOIC ने अस्वीकार" in rejected and "रजिस्टर से मेल नहीं" in rejected
    returned = stage("returned_for_correction", [{"decision": "return_for_correction", "role": "moic", "reason": "फ़ोटो धुंधली"}])
    assert "सुधार के लिए लौटाया" in returned and "फ़ोटो धुंधली" in returned and "दोबारा भेजें" in returned
    assert "कारण दर्ज नहीं है" in stage("rejected", [{"decision": "reject", "role": "moic", "reason": None}])
    assert stage("something_else") == messages.GENERIC


def test_an_officer_reason_that_fails_the_checks_is_not_repeated():
    history = [{"decision": "reject", "role": "moic", "reason": "भुगतान रोका गया, ₹500"}]
    text = messages.stage_message({"status": "rejected", "history": history})
    assert "भुगतान" not in text and "500" not in text and "MOIC ने अस्वीकार" in text and "कारण दर्ज है" in text


def test_reasons_are_cleaned_before_they_are_repeated():
    assert messages.clean_reason("  दो   शब्द\x00\n  और ") == "दो शब्द और"
    assert messages.clean_reason("x" * 500) == "x" * 200 and messages.clean_reason("  ") is None
