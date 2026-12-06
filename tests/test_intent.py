import pytest

from asha_shahayak.intent import classify_intent, intent_reply


@pytest.mark.parametrize(
    "text",
    ["पिछला स्टेटस बताओ", "uska status batao", "woh payment ka kya hua"],
)
def test_followup_status_intent(text):
    assert classify_intent(text) == "followup_status"


@pytest.mark.parametrize(
    "text",
    ["पैसा कब आएगा", "payment kab aayega", "भुगतान कब मिलेगा"],
)
def test_payment_status_intent(text):
    assert classify_intent(text) == "payment_status"


@pytest.mark.parametrize(
    "text",
    ["शिकायत करनी है", "shikayat darj karo", "complaint karni hai"],
)
def test_grievance_request_intent(text):
    assert classify_intent(text) == "grievance_request"


@pytest.mark.parametrize("text", ["नमस्ते", "hii namaste", "hello"])
def test_greeting_intent_is_not_treated_as_claim(text):
    assert classify_intent(text) == "greeting"
    assert "ASHA Shahayak" in intent_reply("greeting")


def test_unknown_intent_is_safe():
    assert classify_intent("मुझे मदद चाहिए") == "unknown"
    assert "दावा" not in intent_reply("unknown")


def test_payment_status_does_not_promise_payment_date():
    reply = intent_reply(classify_intent("paisa kab aayega"))

    assert "रिकॉर्ड से तारीख पक्की नहीं" in reply
    assert "आएगा" not in reply


@pytest.mark.parametrize(
    "text",
    ["मेरा हिसाब", "पिछले 3 महीने का हिसाब", "statement", "पिछले 3 महीने का भुगतान"],
)
def test_payment_statement_intent(text):
    assert classify_intent(text) == "payment_statement"


def test_payment_statement_does_not_capture_stage_or_status_questions():
    assert classify_intent("पिछले महीने का पैसा किस स्टेज पर है") == "payment_stage"
    assert classify_intent("पैसा कब आएगा") == "payment_status"
    assert "सत्यापित" in intent_reply("payment_statement")


def test_claim_questions_are_a_separate_classifier_and_leave_the_old_one_alone():
    from asha_shahayak.intent import classify_claim_intent, classify_intent
    assert classify_claim_intent("मेरा दावा कहाँ है?") == "claim_where"
    assert classify_claim_intent("mera claim kahan hai") == "claim_where"
    assert classify_claim_intent("क्यों reject हुआ?") == "claim_why"
    assert classify_claim_intent("क्या छूटा") == "claim_missing"
    assert classify_claim_intent("पैसा कब आएगा") is None
    assert classify_claim_intent("नमस्ते") is None
    assert classify_intent("क्यों reject हुआ?") == "unknown"  # unchanged
