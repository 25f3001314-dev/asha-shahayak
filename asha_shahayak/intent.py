"""Small rule-based intent classifier for ASHA messages."""

LEXICON = {
    "greeting": (
        "नमस्ते",
        "नमस्कार",
        "प्रणाम",
        "hello",
        "hi",
        "hii",
        "hey",
        "namaste",
        "namaskar",
    ),
    "followup_status": (
        "उसका",
        "उसका स्टेटस",
        "वह",
        "पिछला",
        "uska",
        "woh",
        "pichhla",
        "status batao",
    ),
    "grievance_request": (
        "शिकायत",
        "शिकायत करना",
        "शिकायत दर्ज",
        "शिकayat",
        "shikayat",
        "complaint",
        "gila",
    ),
    "payment_status": (
        "पैसा कब",
        "पैसे कब",
        "भुगतान कब",
        "payment kab",
        "paisa kab",
        "paise kab",
        "payment status",
        "भुगतान का स्टेटस",
    ),
    # Where is my money: a stage word AND a money word, so "पैसा कब" (payment_status) is unchanged.
    "payment_stage_stage_words": ("स्टेज", "stage", "चरण", "किस पड़ाव", "kis stage"),
    "payment_stage_money_words": ("पैसा", "पैसे", "भुगतान", "payment", "paisa", "paise", "रकम", "पेमेंट"),
    # A multi-month statement: "मेरा हिसाब", "statement", or a month count with a money word.
    "payment_statement": ("हिसाब", "hisab", "hisaab", "statement"),
    "payment_statement_period_words": ("महीने", "महीनों", "months", "mahine"),
}


def classify_intent(text: str) -> str:
    normalized = " ".join(text.casefold().split())
    words = set(normalized.split())
    if any(w in normalized for w in LEXICON["payment_stage_stage_words"]) and any(
        w in normalized for w in LEXICON["payment_stage_money_words"]
    ):
        return "payment_stage"
    if any(w in normalized for w in LEXICON["payment_statement"]) or (
        any(w in normalized for w in LEXICON["payment_statement_period_words"])
        and any(w in normalized for w in LEXICON["payment_stage_money_words"])
        and any(ch.isdigit() for ch in normalized)
    ):
        return "payment_statement"
    if any(
        keyword == normalized or keyword in words
        for keyword in LEXICON["greeting"]
    ):
        return "greeting"
    if any(keyword in normalized for keyword in LEXICON["followup_status"]):
        return "followup_status"
    if any(keyword in normalized for keyword in LEXICON["grievance_request"]):
        return "grievance_request"
    if any(keyword in normalized for keyword in LEXICON["payment_status"]):
        return "payment_status"
    return "unknown"


def intent_reply(intent: str) -> str:
    if intent == "greeting":
        return "नमस्ते। मैं ASHA Shahayak हूँ। भुगतान से जुड़ी जानकारी के लिए काम, महीना, गिनती और मिली हुई राशि बताएं।"
    if intent == "payment_stage":
        return "भुगतान का चरण देखने के लिए आपकी पहचान सत्यापित होनी चाहिए।"
    if intent == "payment_statement":
        return "हिसाब देखने के लिए आपकी पहचान सत्यापित होनी चाहिए।"
    if intent == "payment_status":
        return "रिकॉर्ड से तारीख पक्की नहीं है।"
    if intent == "followup_status":
        return "आप किस भुगतान की बात कर रही हैं?"
    if intent == "grievance_request":
        return "कृपया भुगतान का काम, महीना और गिनती बताएं।"
    return "कृपया भुगतान का काम, महीना और गिनती बताएं।"


# Questions about a photo claim. Kept apart from `classify_intent` and used only when
# ASHA_PHOTO_CLAIMS_ENABLED is on, so the older text flow answers exactly as before.
CLAIM_LEXICON = {
    "claim_why": (
        "क्यों reject", "क्यों रिजेक्ट", "क्यों अस्वीकार", "क्यों लौटा", "क्यों वापस",
        "kyon reject", "kyu reject", "kyun reject", "reject kyon", "reject kyu", "reject kyun",
        "why reject", "why rejected", "रिजेक्ट क्यों", "अस्वीकार क्यों", "reject क्यों",
    ),
    "claim_missing": (
        "क्या छूटा", "क्या कमी", "क्या बाकी", "क्या गलत", "क्या ग़लत", "kya chhuta", "kya chhoota",
        "kya kami", "what is missing", "what's missing",
    ),
    "claim_where": (
        "मेरा दावा", "मेरे दावे", "दावा कहाँ", "दावा कहां", "दावे की स्थिति", "दावा कब",
        "mera dava", "mera claim", "meri claim", "claim kahan", "claim kahaan", "dava kahan",
        "my claim", "claim status", "where is my claim",
    ),
}


def classify_claim_intent(text: str) -> str | None:
    """claim_why, claim_missing or claim_where when the text asks about her photo claim, else None."""
    normalized = " ".join(text.casefold().split())
    for intent in ("claim_why", "claim_missing", "claim_where"):
        if any(phrase.casefold() in normalized for phrase in CLAIM_LEXICON[intent]):
            return intent
    return None
