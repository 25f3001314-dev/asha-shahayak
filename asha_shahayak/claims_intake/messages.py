"""Engine 2: what the ASHA is told, in short Hindi templates (no model writes any of it).

Every message goes through `finalize`, which runs the platform's reply validator and one more
check of its own. A message that fails either is replaced by a fixed safe sentence, so a template
mistake or a strange officer remark can never reach the ASHA as it stands.

Rules the templates keep:
* numbers a person will hear (amounts, units, the year) are written in words ("तीन सौ रुपये");
* no payment wording at all: this flow ends at the MOIC's decision. An approval is described as an
  approval of the claim and nothing is said about money arriving;
* the officer is named by role only, never by name;
* an officer's reason is shown in their own words, cleaned, and only if it passes the checks.
"""

import re
import unicodedata

from ..factset import FactSet
from ..validator import validate_reply
from .validation import Issue, ValidationResult, Verdict

_ONES = (
    "शून्य एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस "
    "इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस "
    "छत्तीस सैंतीस अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चौवालीस पैंतालीस छियालीस सैंतालीस "
    "अड़तालीस उनचास पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ इकसठ बासठ "
    "तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर "
    "छिहत्तर सतहत्तर अठहत्तर उनासी अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी "
    "नवासी नब्बे इक्यानवे बानवे तिरानवे चौरानवे पंचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे"
).split()
assert len(_ONES) == 100

MONTHS_HI = ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर",
             "नवंबर", "दिसंबर")


def hindi_number(n: int) -> str:
    """A whole number below one hundred crore in words: 2026 gives 'दो हज़ार छब्बीस'."""
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n < 1_000_000_000:
        raise ValueError("number out of range for words")
    if n < 100:
        return _ONES[n]
    parts: list[str] = []
    for size, name in ((10_000_000, "करोड़"), (100_000, "लाख"), (1000, "हज़ार"), (100, "सौ")):
        if n >= size:
            parts.append(f"{hindi_number(n // size)} {name}")
            n %= size
    if n:
        parts.append(_ONES[n])
    return " ".join(parts)


def rupees_in_words(paise: int) -> str:
    rupees, rest = divmod(paise, 100)
    text = f"{hindi_number(rupees)} रुपये"
    return f"{text} {hindi_number(rest)} पैसे" if rest else text


def month_in_words(year: int | None, month: int | None) -> str:
    if not month or not year:
        return "इस महीने"
    return f"{MONTHS_HI[month - 1]} {hindi_number(year)}"


# --- the safety net ---------------------------------------------------------------------------
_PAYMENT_WORDS = ("भुगतान", "पेमेंट", "payment", "paid", "खाते", "बैंक", "bank", "voucher", "वाउचर",
                  "pfms", "fams", "रसीद")
GENERIC = "अभी यह जानकारी नहीं दिखाई जा सकती। कृपया अपने BCPM से पूछें।"


def check_message(text: str) -> list[str]:
    """Why a message may not be sent; empty means it may."""
    reasons = list(validate_reply(text, FactSet())[1])
    lowered = text.casefold()
    reasons += [f"payment_word:{w}" for w in _PAYMENT_WORDS if w in lowered]
    return reasons


def finalize(text: str) -> str:
    return text if not check_message(text) else GENERIC


def clean_reason(value: str | None, limit: int = 200) -> str | None:
    """An officer's remark made safe to repeat: control characters out, spaces collapsed, cut short."""
    text = "".join(c for c in (value or "") if unicodedata.category(c)[0] != "C" or c in " \n\t")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].rstrip() or None


# --- templates --------------------------------------------------------------------------------
DISABLED = "फ़ोटो से दावा अभी चालू नहीं है। कृपया अपने ANM या BCPM से संपर्क करें।"
RECEIVED = "फ़ोटो मिल गई है। पढ़ रहे हैं, कृपया थोड़ा रुकें।"
UNSUPPORTED = "यह फ़ाइल नहीं पढ़ी जा सकती। कृपया फ़ॉर्म की साफ़ फ़ोटो या PDF भेजें।"
TOO_LARGE = "यह फ़ाइल बहुत बड़ी है। कृपया छोटी फ़ोटो भेजें।"
UNKNOWN_WORKER = "आपकी पहचान इस फ़ोटो के लिए जाँची नहीं जा सकी। कुछ दर्ज नहीं हुआ। कृपया अपनी ASHA ID से जुड़ें।"
STORAGE_DOWN = "अभी फ़ोटो सुरक्षित नहीं रखी जा सकती, इसलिए कुछ दर्ज नहीं हुआ। थोड़ी देर बाद फिर भेजें।"
READ_FAILED = "फ़ॉर्म अभी पढ़ा नहीं जा सका। कुछ दर्ज नहीं हुआ। थोड़ी देर बाद साफ़ फ़ोटो दोबारा भेजें।"
DECLINED = "ठीक है, कुछ दर्ज नहीं किया गया। जो गलत है उसे ठीक करके फ़ोटो दोबारा भेजें।"
NOTHING_PENDING = "अभी कोई फ़ॉर्म आपकी हाँ या नहीं का इंतज़ार नहीं कर रहा। नया फ़ॉर्म भेजना हो तो फ़ोटो भेजें।"
ASK_AGAIN = "कृपया सिर्फ़ 'हाँ' या 'नहीं' लिखें।"
CLAIM_FAILED = "दावा नहीं बन सका और कुछ दर्ज नहीं हुआ। कृपया थोड़ी देर बाद फ़ोटो दोबारा भेजें।"
ALREADY_SEEN = "यह संदेश पहले मिल चुका है।"
ALREADY_DONE = "इस फ़ॉर्म का दावा पहले ही जमा हो चुका है।"


def _issue_lines(issues: list[Issue], severities: tuple[str, ...]) -> list[str]:
    seen: set[tuple] = set()
    lines = []
    for issue in issues:
        if issue.severity in severities and (issue.code, issue.row) not in seen:
            seen.add((issue.code, issue.row))
            lines.append(issue.reason_hi if not issue.fix_hi else f"{issue.reason_hi} {issue.fix_hi}")
    return lines


def read_summary(result: ValidationResult) -> str:
    """What was read, what is flagged, and the question. Only for OK and REVIEW verdicts."""
    lines = [f"फ़ॉर्म में ये पढ़ा गया ({month_in_words(result.year, result.month)}):"]
    for row in result.rows:
        label = "डेमो दर" if row.rate_basis == "demo" else "दर"
        lines.append(f"मद {row.serial}: संख्या {hindi_number(row.units)}, {label} से राशि {rupees_in_words(row.amount_paise)}।")
    lines.append(f"कुल राशि {rupees_in_words(result.total_paise)}।")
    notes = _issue_lines(result.issues, ("review",))
    if notes:
        lines.append("ध्यान दें:")
        lines += notes
    if any(i.code == "demo_rate" for i in result.issues):
        lines.append("ये डेमो दरें हैं, असली दरें नहीं।")
    lines.append("क्या यह सही है? हाँ या नहीं लिखें।")
    return finalize("\n".join(lines))


def incomplete_message(result: ValidationResult) -> str:
    lines = ["इस फ़ॉर्म से दावा नहीं बन सका। कुछ दर्ज नहीं हुआ।"]
    lines += _issue_lines(result.issues, ("incomplete",))
    lines.append("कृपया ठीक करके फ़ोटो दोबारा भेजें।")
    return finalize("\n".join(lines))


def confirmed_message(result: ValidationResult) -> str:
    return finalize(
        f"आपका दावा जमा हो गया ({month_in_words(result.year, result.month)}, "
        f"कुल राशि {rupees_in_words(result.total_paise)})। अभी यह ANM के पास है।")


def reply_for_validation(result: ValidationResult) -> str:
    return incomplete_message(result) if result.verdict is Verdict.INCOMPLETE else read_summary(result)


_ROLE_HI = {"anm": "ANM", "bcpm": "BCPM", "moic": "MOIC", "asha": "ASHA", "bam": "BAM"}


def stage_message(view: dict) -> str:
    """The ASHA-facing sentence for a claim, from `claims_service.claim_view`. It states the
    internal stage only; it never says anything about money."""
    status = view.get("status")
    waiting = {"anm_verification_pending": "ANM", "anm_verified": "BCPM", "bcpm_verified": "MOIC"}.get(status)
    if waiting:
        return finalize(f"आपका दावा अभी {waiting} के पास है।")
    if status in ("moic_approved", "bam_processing_pending"):
        return finalize("आपका दावा MOIC ने मंज़ूर कर दिया है।")
    if status in ("returned_for_correction", "rejected"):
        decided = [h for h in view.get("history", []) if h.get("decision") in ("return_for_correction", "reject", "return")]
        last = decided[-1] if decided else {}
        who = _ROLE_HI.get(last.get("role", ""), "अधिकारी")
        reason = clean_reason(last.get("reason"))
        why = f"कारण: {reason}।" if reason else "कारण दर्ज नहीं है।"
        if status == "rejected":
            text = f"आपका दावा {who} ने अस्वीकार कर दिया है। {why}"
        else:
            text = f"आपका दावा सुधार के लिए लौटाया गया है। {why} कृपया ठीक करके फ़ोटो दोबारा भेजें।"
        checked = finalize(text)
        if checked is GENERIC:  # the reason itself failed a check: say so without repeating it
            plain = "अस्वीकार कर दिया है" if status == "rejected" else "सुधार के लिए लौटाया गया है"
            return finalize(f"आपका दावा {who} ने {plain}। कारण दर्ज है, अपने BCPM से पूछें।"
                            if status == "rejected" else f"आपका दावा {plain}। कारण दर्ज है, अपने BCPM से पूछें।")
        return checked
    return GENERIC
