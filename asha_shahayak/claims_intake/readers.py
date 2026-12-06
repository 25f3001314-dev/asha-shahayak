"""Document readers: turn a photo or PDF of the monthly incentive form into form fields.

A reader only reads. It never decides an amount, a rate or whether a claim exists; the checks
in `validation.py` do that, in code. Whatever a reader returns is treated as untrusted text:
numbers are re-parsed here, never passed on as the reader formatted them.

Readers
* `MockDocumentReader`: scripted results for tests and offline demos.
* `SarvamDocumentReader`: Sarvam Document AI `extract` job (submit, poll, fetch) with a
  deadline, retry and backoff. Uses the `doc_ai` namespace of the `sarvamai` SDK (0.1.50 has
  it). Images (JPEG, PNG, TIFF) and PDF are accepted as they are, so nothing is converted.
  MOCK-TESTED, NOT LIVE-TESTED: no Sarvam key was available when this was written.
* `GeminiDocumentReader`: optional backup over plain REST (httpx), off unless
  ASHA_DOC_READER=gemini. Its confidence numbers are the model's own words, so a value it
  reports is capped (see `GEMINI_CONFIDENCE_CAP`). MOCK-TESTED, NOT LIVE-TESTED.

`ReaderError` is raised for a timeout, an empty or malformed answer, or a failed job. The
caller treats every one of them as "nothing was read": no claim is made.
"""

import base64
import hashlib
import io
import json
import logging
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Protocol

import httpx

from ..config import Settings

logger = logging.getLogger(__name__)

ACCEPTED_MEDIA_TYPES = {
    "image/jpeg": b"\xff\xd8\xff",
    "image/png": b"\x89PNG\r\n\x1a\n",
    "application/pdf": b"%PDF-",
    "image/tiff": None,  # two byte orders; checked in `sniff_media_type`
}
#: A Gemini self-reported confidence is not a measurement, so it never counts as more than this.
GEMINI_CONFIDENCE_CAP = 0.85
LANGUAGE = "hi-IN"


class ReaderError(Exception):
    """The reader could not give a usable answer. `code`: timeout, empty, failed, malformed, unavailable."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


# --- what a reader returns --------------------------------------------------------------------
@dataclass
class FormRow:
    """One line of the form as read. `units` and the amounts are exactly what was read:
    None means "not read". Amounts are integer paise."""

    serial: str | None  # "A12": the form's serial number with the letter A
    activity_text: str | None = None
    units: Any = None  # int, or something the checks will reject (float, text, negative)
    asha_amount_paise: int | None = None  # the "by ASHA" column
    bcpm_amount_paise: int | None = None  # the "by BCPM" column
    confidence: float | None = None  # lowest confidence over the values of this row
    unit_rate_paise: int | None = None  # the printed rate per unit; only the rate-card import uses it


@dataclass
class ExtractedForm:
    month: int | None = None
    year: int | None = None
    asha_id: str | None = None
    asha_name: str | None = None
    total_paise: int | None = None  # the form's own total of the ASHA column
    signature_present: bool | None = None
    rows: list[FormRow] = field(default_factory=list)
    partial: bool = False  # some pages could not be read
    reader: str = ""

    def to_json(self) -> dict:
        return {
            "month": self.month, "year": self.year, "asha_id": self.asha_id, "asha_name": self.asha_name,
            "total_paise": self.total_paise, "signature_present": self.signature_present,
            "partial": self.partial, "reader": self.reader,
            "rows": [vars(r).copy() for r in self.rows],
        }

    @classmethod
    def from_json(cls, data: dict) -> "ExtractedForm":
        rows = [FormRow(**r) for r in data.get("rows", [])]
        return cls(**{**{k: v for k, v in data.items() if k != "rows"}, "rows": rows})


class DocumentReader(Protocol):
    name: str

    def read(self, content: bytes, media_type: str) -> ExtractedForm: ...


# --- helpers shared by the readers ------------------------------------------------------------
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
MONTHS = {
    **{name: i for i, name in enumerate(
        ("january", "february", "march", "april", "may", "june", "july", "august", "september",
         "october", "november", "december"), 1)},
    **{name: i for i, name in enumerate(
        ("जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर",
         "नवंबर", "दिसंबर"), 1)},
    **{name: i for i, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)},
}


def sniff_media_type(content: bytes) -> str | None:
    """The real type of the bytes, from their first bytes. A claimed type is never trusted."""
    for media_type, magic in ACCEPTED_MEDIA_TYPES.items():
        if magic and content.startswith(magic):
            return media_type
    if content[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    return None


def rupees_to_paise(value: Any) -> int | None:
    """Rupees as read (number or text such as "1,200" or "₹ १२००") to integer paise, or None.
    A negative or unreadable value is None; a fraction of a paisa is refused."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).translate(_DEVANAGARI_DIGITS).replace(",", "").replace("₹", "").replace("/-", "").strip()
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0:
        return None
    paise = amount * 100
    if paise != paise.to_integral_value():
        return None
    return int(paise)


def parse_units(value: Any) -> Any:
    """Units as read. A whole number becomes int; anything else stays as it is so the checks
    can refuse it (a fraction, text, a negative number)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    text = str(value).translate(_DEVANAGARI_DIGITS).strip()
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    try:
        number = float(text)
    except ValueError:
        return text or None
    return int(number) if number.is_integer() else number


def normalise_serial(value: Any) -> str | None:
    """'a12', '12', 'A-12', '१२' all become 'A12'. Anything else is None (not guessed)."""
    if value is None:
        return None
    text = str(value).translate(_DEVANAGARI_DIGITS).strip().upper().replace(" ", "")
    match = re.fullmatch(r"A?-?\.?(\d{1,3})\.?", text)
    return f"A{int(match.group(1))}" if match else None


def parse_month(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).translate(_DEVANAGARI_DIGITS).strip().casefold()
    if text.isdigit():
        number = int(text)
        return number if 1 <= number <= 12 else None
    return MONTHS.get(text)


def parse_year(value: Any) -> int | None:
    text = str(value if value is not None else "").translate(_DEVANAGARI_DIGITS).strip()
    return int(text) if re.fullmatch(r"\d{4}", text) else None


def leaf_confidence(node: Any) -> float | None:
    """The lowest `confidence` anywhere under `node`; None if the reader gave none."""
    found: list[float] = []

    def walk(item: Any) -> None:
        if isinstance(item, dict):
            value = item.get("confidence")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                found.append(float(value))
            for key, child in item.items():
                if key not in ("sources", "confidence"):
                    walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)

    walk(node)
    return min(found) if found else None


def form_from_result(result: Any, annotations: Any, *, reader: str, partial: bool = False,
                     confidence_cap: float | None = None) -> ExtractedForm:
    """Build an ExtractedForm from `{"result": ..., "annotations": ...}` of the schema below."""
    if not isinstance(result, dict) or not result:
        raise ReaderError("empty", "the reader returned no fields")
    annotations = annotations if isinstance(annotations, dict) else {}
    raw_rows = result.get("rows")
    if raw_rows is not None and not isinstance(raw_rows, list):
        raise ReaderError("malformed", "rows is not a list")
    row_notes = annotations.get("rows")
    overall = leaf_confidence(row_notes)

    def capped(value: float | None) -> float | None:
        return value if value is None or confidence_cap is None else min(value, confidence_cap)

    rows: list[FormRow] = []
    for index, raw in enumerate(raw_rows or []):
        if not isinstance(raw, dict):
            raise ReaderError("malformed", "a row is not an object")
        note = row_notes[index] if isinstance(row_notes, list) and index < len(row_notes) else None
        confidence = leaf_confidence(note) if note is not None else overall
        rows.append(FormRow(
            serial=normalise_serial(raw.get("serial")),
            activity_text=(str(raw["activity"]).strip()[:120] if raw.get("activity") else None),
            units=parse_units(raw.get("units")),
            asha_amount_paise=rupees_to_paise(raw.get("asha_amount")),
            bcpm_amount_paise=rupees_to_paise(raw.get("bcpm_amount")),
            unit_rate_paise=rupees_to_paise(raw.get("rate")),
            confidence=capped(confidence),
        ))
    signature = result.get("signature_present")
    return ExtractedForm(
        month=parse_month(result.get("month")), year=parse_year(result.get("year")),
        asha_id=(str(result["asha_id"]).strip().upper()[:64] if result.get("asha_id") else None),
        asha_name=(str(result["asha_name"]).strip()[:120] if result.get("asha_name") else None),
        total_paise=rupees_to_paise(result.get("total_amount")),
        signature_present=signature if isinstance(signature, bool) else None,
        rows=rows, partial=partial, reader=reader,
    )


# The form's columns (Appendix A of the requirement). "Matching the real form" is still to do:
# the column names below are taken from the requirement text, not from a checked form.
FORM_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "month": {"type": "string", "description": "Month the form is for (माह), as written: a name or a number"},
        "year": {"type": "integer", "description": "Four digit year of the form"},
        "asha_id": {"type": "string", "description": "ASHA ID or code written at the top of the form"},
        "asha_name": {"type": "string", "description": "Name of the ASHA at the top of the form"},
        "total_amount": {"type": "number", "description": "Total of the ASHA column (कुल अनुमन्य राशि, आशा द्वारा), rupees, digits only"},
        "signature_present": {"type": "boolean", "description": "True if the signature or verification box at the bottom is filled"},
        "rows": {
            "type": "array",
            "description": "One entry per filled line of the table",
            "items": {
                "type": "object",
                "properties": {
                    "serial": {"type": "string", "description": "Serial number (क्रम संख्या) of the line, digits only"},
                    "activity": {"type": "string", "description": "Activity name (गतिविधि)"},
                    "units": {"type": "number", "description": "Work done in the month (माह में किया गया कार्य), a whole number"},
                    "rate": {"type": "number", "description": "Printed incentive per unit (प्रोत्साहन राशि, प्रति इकाई), rupees, digits only; null if not printed"},
                    "asha_amount": {"type": "number", "description": "Amount in the column 'by ASHA' (आशा द्वारा), rupees, digits only"},
                    "bcpm_amount": {"type": "number", "description": "Amount in the column 'by BCPM' (BCPM द्वारा), rupees, digits only"},
                },
            },
        },
    },
}


# --- mock -------------------------------------------------------------------------------------
class MockDocumentReader:
    """Returns scripted forms (or raises scripted errors) in order; the last one repeats.
    `calls` counts reads so a test can prove a duplicate message did not reach the reader."""

    name = "mock"

    def __init__(self, *outcomes: ExtractedForm | Exception):
        self.outcomes = list(outcomes)
        self.calls = 0

    def read(self, content: bytes, media_type: str) -> ExtractedForm:
        if not self.outcomes:
            raise ReaderError("empty", "mock reader has nothing scripted")
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


# --- Sarvam Document AI -----------------------------------------------------------------------
_TERMINAL = {"completed", "partially_completed", "failed", "rejected"}
_RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504}


class SarvamDocumentReader:
    """Sarvam Document AI `extract`. One job per photo; the whole call is bounded by `timeout_s`.

    Submit and status/result calls are retried with exponential backoff on a timeout, a 429 or a
    5xx answer. The submit carries an idempotency key made from the photo bytes, so a retried
    submit does not start a second job. Any other API error ends the read."""

    name = "sarvam"

    def __init__(self, api_key: str, *, client: Any = None, timeout_s: float = 90.0, poll_s: float = 3.0,
                 attempts: int = 3, backoff_s: float = 2.0, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        if client is None and not api_key:
            raise ReaderError("unavailable", "ASHA_SARVAM_API_KEY is not configured")
        self._api_key = api_key
        self._client = client
        self.timeout_s, self.poll_s, self.attempts, self.backoff_s = timeout_s, poll_s, attempts, backoff_s
        self._sleep, self._clock = sleep, clock

    def _sdk(self) -> Any:
        if self._client is None:
            from sarvamai import SarvamAI

            self._client = SarvamAI(api_subscription_key=self._api_key, timeout=30.0)
        return self._client

    @staticmethod
    def _retryable(error: Exception) -> bool:
        status = getattr(error, "status_code", None)
        if status is not None:
            return status in _RETRYABLE_HTTP
        return isinstance(error, (httpx.TimeoutException, httpx.TransportError, TimeoutError, ConnectionError))

    def _call(self, deadline: float, what: str, call: Callable[[], Any]) -> Any:
        delay = self.backoff_s
        for attempt in range(1, self.attempts + 1):
            try:
                return call()
            except ReaderError:
                raise
            except Exception as error:  # SDK ApiError, httpx errors
                if not self._retryable(error):
                    logger.warning("sarvam doc_ai %s refused: %s", what, getattr(error, "status_code", type(error).__name__))
                    raise ReaderError("failed", f"{what} was refused") from error
                if attempt == self.attempts or self._clock() + delay >= deadline:
                    raise ReaderError("timeout", f"{what} did not succeed in time") from error
                self._sleep(delay)
                delay *= 2
        raise ReaderError("timeout", what)  # pragma: no cover

    def read(self, content: bytes, media_type: str) -> ExtractedForm:
        deadline = self._clock() + self.timeout_s
        key = hashlib.sha256(content + json.dumps(FORM_SCHEMA, sort_keys=True).encode()).hexdigest()[:48]
        extension = {"application/pdf": "pdf", "image/png": "png", "image/tiff": "tiff"}.get(media_type, "jpg")
        sdk = self._sdk().doc_ai

        def submit():
            return sdk.extract(
                idempotency_key=key,
                file=[(f"form.{extension}", io.BytesIO(content), media_type)],
                schema=json.dumps(FORM_SCHEMA), language=LANGUAGE, output_format="json", mode="basic")

        job = self._call(deadline, "submit", submit)
        job_id = getattr(job, "job_id", None)
        if not job_id:
            raise ReaderError("malformed", "no job id")
        status = getattr(job, "status", None)
        while status not in _TERMINAL:
            if self._clock() >= deadline:
                raise ReaderError("timeout", "the reader did not finish in time")
            self._sleep(self.poll_s)
            status = getattr(self._call(deadline, "status", lambda: sdk.get_status(job_id=job_id)), "status", None)
        if status not in ("completed", "partially_completed"):
            raise ReaderError("failed", f"job ended as {status}")
        results = self._call(deadline, "results", lambda: sdk.get_results(job_id=job_id))
        return form_from_result(
            getattr(results, "result", None),
            _plain(getattr(results, "annotations", None)),
            reader=self.name, partial=status == "partially_completed")


def _plain(value: Any) -> Any:
    """SDK models and plain dicts alike, as plain Python data."""
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "dict") and not isinstance(value, dict):
        return value.dict()
    return value


# --- Gemini (optional) ------------------------------------------------------------------------
class GeminiDocumentReader:
    """Optional backup over the Gemini REST API. Off unless ASHA_DOC_READER=gemini.

    The model is asked for the same fields with a 0 to 1 confidence for each row. That number
    is the model's own guess, so it is capped at GEMINI_CONFIDENCE_CAP, and a row with no
    number counts as unknown (which the checks flag)."""

    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, model: str, *, http: httpx.Client | None = None, timeout_s: float = 60.0):
        if not api_key:
            raise ReaderError("unavailable", "ASHA_GEMINI_API_KEY is not configured")
        self._api_key, self._model = api_key, model
        self._http = http or httpx.Client(timeout=timeout_s)

    def read(self, content: bytes, media_type: str) -> ExtractedForm:
        prompt = (
            "Read this Hindi monthly ASHA incentive form. Return only JSON with the keys month, year, "
            "asha_id, asha_name, total_amount, signature_present and rows (a list of objects with serial, "
            "activity, rate, units, asha_amount, bcpm_amount and confidence between 0 and 1). Use null for "
            "anything you cannot read. Do not guess or calculate."
        )
        body = {
            "contents": [{"parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": media_type, "data": base64.b64encode(content).decode()}},
            ]}],
            "generationConfig": {"response_mime_type": "application/json", "temperature": 0},
        }
        try:
            response = self._http.post(
                self.URL.format(model=self._model), json=body, headers={"x-goog-api-key": self._api_key})
        except httpx.TimeoutException as error:
            raise ReaderError("timeout", "gemini did not answer in time") from error
        except httpx.HTTPError as error:
            raise ReaderError("failed", "gemini could not be reached") from error
        if response.status_code != 200:
            raise ReaderError("failed", f"gemini answered {response.status_code}")
        try:
            text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
            result = json.loads(text)
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ReaderError("malformed", "gemini answer is not the expected JSON") from error
        if not isinstance(result, dict):
            raise ReaderError("malformed", "gemini answer is not an object")
        rows = result.get("rows")
        notes = {"rows": [{"confidence": r.get("confidence")} if isinstance(r, dict) else None for r in rows]} \
            if isinstance(rows, list) else {}
        return form_from_result(result, notes, reader=self.name, confidence_cap=GEMINI_CONFIDENCE_CAP)


def build_reader(settings: Settings) -> DocumentReader:
    """The reader named by ASHA_DOC_READER. An unknown name or a missing key raises, so a
    misconfigured deployment fails closed instead of falling back to another reader."""
    name = settings.doc_reader.strip().lower()
    if name == "sarvam":
        return SarvamDocumentReader(
            settings.sarvam_api_key, timeout_s=settings.doc_ai_timeout_seconds, poll_s=settings.doc_ai_poll_seconds)
    if name == "gemini":
        return GeminiDocumentReader(settings.gemini_api_key.get_secret_value(), settings.gemini_model)
    if name == "mock" and settings.demo_mode:
        from .demo_reader import shared_demo_reader

        return shared_demo_reader()
    if name == "mock":
        raise ReaderError("unavailable", "the mock reader must be passed in by the caller")
    raise ReaderError("unavailable", f"unknown reader {name!r}")
