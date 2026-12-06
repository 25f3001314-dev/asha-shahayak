"""Engine 1: the checks on a read form. Plain code, no model, money in integer paise.

`validate_form` returns one of three verdicts:
* OK: nothing to flag.
* REVIEW: a claim can be made after the ASHA says yes, and the flags travel with it to the MOIC.
* INCOMPLETE: no claim. The ASHA is told exactly what to fix and to send the photo again.

Every flag has a stable `code`, a Hindi reason, the row it is about, the reader's confidence and
a plain "how to fix it" hint. The amount of a claim is always `units x rate` worked out here,
never the amount the ASHA wrote or the reader printed; a difference is flagged.

`semantic_row_issues` is the one place the row arithmetic rules live. The officer status CSV
(rule v2) is meant to call it, so the photo flow and the CSV flow cannot drift apart.

Rates: there are no verified rates in this system yet, so none are invented. The only rates that
exist are the three demo rates, and only while ASHA_DEMO_MODE is on. A line whose serial has no
rate stops the claim (`rate_unverified`); it is never priced at zero.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from ..config import Settings
from .readers import ExtractedForm, FormRow


class Verdict(StrEnum):
    OK = "ok"
    REVIEW = "review"
    INCOMPLETE = "incomplete"


INCOMPLETE, REVIEW, INFO = "incomplete", "review", "info"
MAX_UNITS = 200  # a month of work above this on one line is a misread, not a record
UNREADABLE_BELOW = 0.3  # a value read this poorly is treated as not read at all

#: Demo rates in rupees per unit. NOT real entitlements. Used only while ASHA_DEMO_MODE is on.
DEMO_RATES_RUPEES = {"A5": 100, "A12": 200, "A40": 50}


# --- rate card --------------------------------------------------------------------------------
@dataclass(frozen=True)
class RateEntry:
    serial: str
    rate_paise: int
    basis: str  # "demo" or "verified"

    @property
    def label_hi(self) -> str:
        return "डेमो दर" if self.basis == "demo" else "दर"


@dataclass
class RateCard:
    entries: dict[str, RateEntry] = field(default_factory=dict)
    # alias text (lower case) -> serials it may mean, from the admin-approved alias table.
    aliases: dict[str, set[str]] = field(default_factory=dict)

    def get(self, serial: str | None) -> RateEntry | None:
        return self.entries.get(serial) if serial else None

    def resolve(self, text: str | None) -> tuple[str | None, bool]:
        """(serial, ambiguous) for an activity name. A name that matches no alias, or two serials,
        gives no serial."""
        found = self.aliases.get(" ".join((text or "").casefold().split()), set())
        if len(found) == 1:
            return next(iter(found)), False
        return None, len(found) > 1


def demo_rate_card() -> RateCard:
    return RateCard({s: RateEntry(s, r * 100, "demo") for s, r in DEMO_RATES_RUPEES.items()})


def active_rate_card(settings: Settings, aliases: dict[str, set[str]] | None = None) -> RateCard:
    """The rates that may price a claim right now. Empty unless demo mode is on."""
    card = demo_rate_card() if settings.demo_mode else RateCard()
    card.aliases = aliases or {}
    return card


# --- flags ------------------------------------------------------------------------------------
# code: (severity, reason in Hindi, how to fix in Hindi). `{row}` is the line of the form.
_TEXT: dict[str, tuple[str, str, str]] = {
    "document_unreadable": (INCOMPLETE, "फ़ॉर्म पूरा पढ़ा नहीं जा सका।",
                            "पूरा पेज सीधा रखकर, अच्छी रोशनी में, बिना परछाईं के दोबारा फ़ोटो भेजें। हो सके तो 'Document' के रूप में भेजें।"),
    "period_missing": (INCOMPLETE, "फ़ॉर्म पर महीना या साल पढ़ा नहीं गया।",
                       "फ़ॉर्म के ऊपर का महीना और साल साफ़ दिखे, इस तरह फ़ोटो दोबारा भेजें।"),
    "period_future": (INCOMPLETE, "फ़ॉर्म का महीना अभी आया ही नहीं है।",
                      "महीना जाँचें। महीना पूरा होने के बाद ही फ़ॉर्म भेजें।"),
    "asha_mismatch": (INCOMPLETE, "फ़ॉर्म पर लिखी ASHA ID आपकी ID से मेल नहीं खाती।",
                      "अपना ही फ़ॉर्म भेजें। ID साफ़ दिखनी चाहिए।"),
    "asha_unread": (REVIEW, "फ़ॉर्म पर ASHA ID पढ़ी नहीं गई।", "ID साफ़ दिखे तो अगली बार फ़ोटो में पूरा ऊपरी हिस्सा रखें।"),
    "no_rows": (INCOMPLETE, "फ़ॉर्म में कोई भरी हुई पंक्ति नहीं मिली।",
                "भरी हुई तालिका पूरी दिखे, इस तरह दोबारा फ़ोटो भेजें।"),
    "serial_missing": (INCOMPLETE, "पंक्ति {row} का क्रम नंबर पढ़ा नहीं गया।",
                       "क्रम नंबर का कॉलम साफ़ दिखे, इस तरह दोबारा फ़ोटो भेजें।"),
    "rate_unverified": (INCOMPLETE, "पंक्ति {row} ({serial}) की जाँची हुई दर अभी उपलब्ध नहीं है।",
                        "इस पंक्ति का दावा अभी इस रास्ते से नहीं बन सकता। अपने ANM या BCPM से पूछें।"),
    "ambiguous_activity": (INCOMPLETE, "पंक्ति {row} की गतिविधि एक से ज़्यादा मदों से मिलती है।",
                           "क्रम नंबर साफ़ लिखा हो, तब फ़ोटो दोबारा भेजें।"),
    "units_missing": (INCOMPLETE, "पंक्ति {row} में काम की संख्या नहीं मिली।",
                      "संख्या साफ़ अंकों में लिखें और दोबारा फ़ोटो भेजें।"),
    "units_invalid": (INCOMPLETE, "पंक्ति {row} में काम की संख्या सही नहीं है।",
                      "संख्या पूरी गिनती (0, 1, 2...) में होनी चाहिए। ठीक करके दोबारा फ़ोटो भेजें।"),
    "units_out_of_range": (INCOMPLETE, "पंक्ति {row} की संख्या बहुत बड़ी है।",
                           "संख्या जाँचें। गलत पढ़ी गई हो तो साफ़ लिखकर दोबारा फ़ोटो भेजें।"),
    "unreadable_value": (INCOMPLETE, "पंक्ति {row} की लिखावट पढ़ी नहीं जा सकी।",
                         "उस पंक्ति को साफ़ अक्षरों में लिखें, पास से और रोशनी में फ़ोटो लें।"),
    "low_confidence": (REVIEW, "पंक्ति {row} की लिखावट साफ़ नहीं है, इसलिए पढ़ा हुआ ग़लत हो सकता है।",
                       "हर संख्या को ध्यान से देखें। गलत हो तो 'नहीं' कहें और साफ़ फ़ोटो दोबारा भेजें।"),
    "confidence_unknown": (REVIEW, "पंक्ति {row} कितनी साफ़ पढ़ी गई, यह पता नहीं चला।",
                           "हर संख्या को ध्यान से देखें।"),
    "amount_mismatch": (REVIEW, "पंक्ति {row} की लिखी राशि संख्या और दर के हिसाब से नहीं बैठती। गणना की राशि मानी गई है।",
                        "फ़ॉर्म की राशि जाँचें और ज़रूरत हो तो ठीक करवाएँ।"),
    "total_mismatch": (REVIEW, "फ़ॉर्म का कुल योग पंक्तियों के हिसाब से नहीं बैठता। गणना का योग माना गया है।",
                       "फ़ॉर्म का कुल योग जाँचें।"),
    "duplicate_activity": (INCOMPLETE, "पंक्ति {row} की गतिविधि फ़ॉर्म में दो बार है।",
                           "एक गतिविधि एक ही बार लिखें और दोबारा फ़ोटो भेजें।"),
    "signature_missing": (REVIEW, "फ़ॉर्म पर हस्ताक्षर या सत्यापन की जगह खाली दिखी।",
                          "हस्ताक्षर की जगह भरी हो, इस तरह फ़ोटो दोबारा भेजें।"),
    "claim_exists": (INCOMPLETE, "इस महीने का दावा पहले ही बन चुका है।",
                     "एक महीने का एक ही दावा बनता है। उसकी स्थिति पूछें।"),
    "approved_above_claimed": (REVIEW, "पंक्ति {row}: मंज़ूर राशि दावा की गई राशि से ज़्यादा है।", "राशि जाँचें।"),
    "approved_above_computed": (REVIEW, "पंक्ति {row}: मंज़ूर राशि संख्या और दर के हिसाब से ज़्यादा है।", "राशि जाँचें।"),
    "duplicate_row": (REVIEW, "पंक्ति {row}: यही ASHA, महीना और गतिविधि फ़ाइल में पहले भी आई है।",
                      "दोहराई पंक्ति हटाएँ या सही करें।"),
    "asha_not_registered": (REVIEW, "पंक्ति {row}: यह ASHA ID रजिस्ट्री में नहीं है।",
                            "ASHA ID जाँचें या रजिस्ट्री में जोड़ें।"),
    "zero_units": (INFO, "पंक्ति {row} में संख्या शून्य है, इसे छोड़ा गया।", ""),
    "demo_rate": (INFO, "इस दावे में डेमो दरें लगी हैं, ये असली दरें नहीं हैं।", ""),
    "rate_not_verified_info": (INFO, "पंक्ति {row} ({serial}): दर सत्यापित नहीं है, गणना की जाँच नहीं हुई।", ""),
}


@dataclass(frozen=True)
class Issue:
    code: str
    severity: str  # "incomplete", "review" or "info"
    reason_hi: str
    fix_hi: str
    row: int | None = None  # 1-based line of the form as read
    serial: str | None = None
    confidence: float | None = None

    def as_dict(self) -> dict:
        return dict(vars(self))

    @classmethod
    def from_dict(cls, data: dict) -> "Issue":
        return cls(**data)


def make_issue(code: str, *, row: int | None = None, serial: str | None = None,
               confidence: float | None = None) -> Issue:
    severity, reason, fix = _TEXT[code]
    return Issue(code, severity, reason.format(row=row, serial=serial or ""), fix, row, serial, confidence)


def semantic_row_issues(*, units: int, rate_paise: int | None, claimed_paise: int | None,
                        approved_paise: int | None = None, row: int | None = None,
                        serial: str | None = None) -> list[Issue]:
    """The arithmetic rules for one row, shared with the officer CSV (rule v2).

    * no verified rate: an info note and no arithmetic check;
    * claimed amount differs from units x rate: `amount_mismatch`;
    * approved amount above claimed or above units x rate: a flag.
    """
    if rate_paise is None:
        return [make_issue("rate_not_verified_info", row=row, serial=serial)]
    expected = units * rate_paise
    issues: list[Issue] = []
    if claimed_paise is not None and claimed_paise != expected:
        issues.append(make_issue("amount_mismatch", row=row, serial=serial))
    if approved_paise is not None:
        if claimed_paise is not None and approved_paise > claimed_paise:
            issues.append(make_issue("approved_above_claimed", row=row, serial=serial))
        if approved_paise > expected:
            issues.append(make_issue("approved_above_computed", row=row, serial=serial))
    return issues


# --- the result -------------------------------------------------------------------------------
@dataclass(frozen=True)
class ValidatedRow:
    row: int  # 1-based line of the form
    serial: str
    units: int
    rate_paise: int
    amount_paise: int  # units x rate, ours
    read_amount_paise: int | None  # what the form said
    rate_basis: str
    confidence: float | None
    flags: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        data = dict(vars(self))
        data["flags"] = list(self.flags)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "ValidatedRow":
        return cls(**{**data, "flags": tuple(data.get("flags", ()))})


@dataclass
class ValidationResult:
    verdict: Verdict
    issues: list[Issue] = field(default_factory=list)
    rows: list[ValidatedRow] = field(default_factory=list)
    year: int | None = None
    month: int | None = None

    @property
    def total_paise(self) -> int:
        return sum(r.amount_paise for r in self.rows)

    @property
    def rate_basis(self) -> str | None:
        bases = {r.rate_basis for r in self.rows}
        return None if not bases else "demo" if "demo" in bases else "verified"

    def codes(self) -> list[str]:
        return [i.code for i in self.issues]

    def as_dict(self) -> dict:
        return {"verdict": self.verdict.value, "issues": [i.as_dict() for i in self.issues],
                "rows": [r.as_dict() for r in self.rows], "year": self.year, "month": self.month}

    @classmethod
    def from_dict(cls, data: dict) -> "ValidationResult":
        return cls(Verdict(data["verdict"]), [Issue.from_dict(i) for i in data["issues"]],
                   [ValidatedRow.from_dict(r) for r in data["rows"]], data.get("year"), data.get("month"))


def _is_whole(units) -> bool:
    return isinstance(units, int) and not isinstance(units, bool)


def validate_form(
    form: ExtractedForm, *, rates: RateCard, bound_asha_id: str, today: date,
    min_confidence: float = 0.8, existing_claim_status: str | None = None,
) -> ValidationResult:
    """Check one read form. `bound_asha_id` is the ASHA ID the registry bound to the sender;
    `existing_claim_status` is the status of her claim for the form's month, if there is one."""
    issues: list[Issue] = []
    add = issues.append

    if form.partial:
        add(make_issue("document_unreadable"))
    if form.month is None or form.year is None or not 2000 <= form.year <= 2100:
        add(make_issue("period_missing"))
    elif (form.year, form.month) > (today.year, today.month):
        add(make_issue("period_future"))
    elif existing_claim_status is not None and existing_claim_status != "returned_for_correction":
        add(make_issue("claim_exists"))

    if not form.asha_id:
        add(make_issue("asha_unread"))
    elif form.asha_id.strip().upper() != bound_asha_id.strip().upper():
        add(make_issue("asha_mismatch"))

    if not form.rows:
        add(make_issue("no_rows"))

    rows: list[ValidatedRow] = []
    serials: list[str] = []
    for number, line in enumerate(form.rows, 1):
        validated = _check_row(number, line, rates, min_confidence, issues)
        if validated is not None:
            serials.append(validated.serial)
            rows.append(validated)

    for serial, count in Counter(serials).items():
        if count > 1:
            first_dup = [r.row for r in rows if r.serial == serial][1]
            add(make_issue("duplicate_activity", row=first_dup, serial=serial))

    if form.rows and not rows and not any(i.severity == INCOMPLETE for i in issues):
        add(make_issue("no_rows"))  # every line had zero units

    if form.total_paise is not None and rows and form.total_paise != sum(r.amount_paise for r in rows):
        add(make_issue("total_mismatch"))
    if form.signature_present is False:
        add(make_issue("signature_missing"))
    if any(r.rate_basis == "demo" for r in rows):
        add(make_issue("demo_rate"))

    if any(i.severity == INCOMPLETE for i in issues):
        verdict = Verdict.INCOMPLETE
    elif any(i.severity == REVIEW for i in issues):
        verdict = Verdict.REVIEW
    else:
        verdict = Verdict.OK
    return ValidationResult(verdict, issues, rows,
                            form.year, form.month)


def _check_row(number: int, line: FormRow, rates: RateCard, min_confidence: float,
               issues: list[Issue]) -> ValidatedRow | None:
    """Add this line's flags to `issues`; return the priced row, or None if it cannot be priced."""
    add = issues.append
    serial = line.serial
    if serial is None:
        serial, ambiguous = rates.resolve(line.activity_text)
        if ambiguous:
            add(make_issue("ambiguous_activity", row=number, confidence=line.confidence))
            return None
    if serial is None:
        add(make_issue("serial_missing", row=number, confidence=line.confidence))
        return None

    if line.confidence is not None and line.confidence < UNREADABLE_BELOW:
        add(make_issue("unreadable_value", row=number, serial=serial, confidence=line.confidence))
        return None

    units = line.units
    if units is None or units == "":
        add(make_issue("units_missing", row=number, serial=serial, confidence=line.confidence))
        return None
    if not _is_whole(units) or units < 0:
        add(make_issue("units_invalid", row=number, serial=serial, confidence=line.confidence))
        return None
    if units > MAX_UNITS:
        add(make_issue("units_out_of_range", row=number, serial=serial, confidence=line.confidence))
        return None

    rate = rates.get(serial)
    if rate is None:
        add(make_issue("rate_unverified", row=number, serial=serial, confidence=line.confidence))
        return None
    if units == 0:
        add(make_issue("zero_units", row=number, serial=serial))
        return None

    flags: list[str] = []
    if line.confidence is None:
        flags.append("confidence_unknown")
    elif line.confidence < min_confidence:
        flags.append("low_confidence")
    for issue in semantic_row_issues(
            units=units, rate_paise=rate.rate_paise, claimed_paise=line.asha_amount_paise,
            approved_paise=None, row=number, serial=serial):
        flags.append(issue.code)
    for code in flags:
        add(make_issue(code, row=number, serial=serial, confidence=line.confidence))
    return ValidatedRow(
        row=number, serial=serial, units=units, rate_paise=rate.rate_paise,
        amount_paise=units * rate.rate_paise, read_amount_paise=line.asha_amount_paise,
        rate_basis=rate.basis, confidence=line.confidence, flags=tuple(flags))
