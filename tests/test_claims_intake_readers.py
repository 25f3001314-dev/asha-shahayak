"""Document readers. The Sarvam and Gemini readers are MOCK-TESTED, NOT LIVE-TESTED: these tests
use a scripted SDK object and a scripted HTTP transport, no network and no key."""

import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr
from sarvamai.core.api_error import ApiError

from asha_shahayak.claims_intake import readers
from asha_shahayak.claims_intake.readers import (
    ExtractedForm, FormRow, GeminiDocumentReader, MockDocumentReader, ReaderError, SarvamDocumentReader,
    build_reader, form_from_result, normalise_serial, parse_month, parse_units, rupees_to_paise, sniff_media_type,
)
from tests.conftest import make_settings

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
RESULT = {
    "month": "नवंबर", "year": 2026, "asha_id": "asha-a", "asha_name": "Test", "total_amount": 700,
    "signature_present": True,
    "rows": [
        {"serial": "5", "activity": "टीकाकरण", "units": 3, "asha_amount": 300, "bcpm_amount": None},
        {"serial": "A12", "activity": "भ्रमण", "units": "२", "asha_amount": "₹ 400", "bcpm_amount": None},
    ],
}
NOTES = {"rows": [{"serial": {"confidence": 0.99}, "units": {"confidence": 0.95}},
                  {"units": {"confidence": 0.55}, "asha_amount": {"confidence": 0.9}}]}


class Clock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class FakeDocAi:
    def __init__(self, statuses=("completed",), result=RESULT, annotations=NOTES, extract_errors=(), status_errors=()):
        self.statuses = list(statuses)
        self.result, self.annotations = result, annotations
        self.extract_errors, self.status_errors = list(extract_errors), list(status_errors)
        self.extract_calls, self.status_calls = [], 0

    def extract(self, **kwargs):
        self.extract_calls.append(kwargs)
        if self.extract_errors:
            raise self.extract_errors.pop(0)
        return SimpleNamespace(job_id="J1", status="pending")

    def get_status(self, job_id):
        self.status_calls += 1
        if self.status_errors:
            raise self.status_errors.pop(0)
        return SimpleNamespace(status=self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0])

    def get_results(self, job_id):
        return SimpleNamespace(result=self.result, annotations=self.annotations)


def reader(fake, clock=None, **kw):
    clock = clock or Clock()
    return SarvamDocumentReader("key", client=SimpleNamespace(doc_ai=fake), clock=clock, sleep=clock.sleep, **kw), clock


# --- value parsing ----------------------------------------------------------------------------
def test_values_are_re_parsed_not_trusted():
    assert rupees_to_paise("1,200") == 120000 and rupees_to_paise("₹ १२००") == 120000
    assert rupees_to_paise(300) == 30000 and rupees_to_paise(0.5) == 50
    assert rupees_to_paise("-5") is None and rupees_to_paise("abc") is None and rupees_to_paise(True) is None
    assert rupees_to_paise(0.001) is None and rupees_to_paise("NaN") is None
    assert parse_units("३") == 3 and parse_units(4.0) == 4 and parse_units("2.5") == 2.5 and parse_units("x") == "x"
    assert parse_units(None) is None and parse_units("-2") == -2
    assert [normalise_serial(v) for v in ("a12", "12", "A-12", "१२", "A", "", None, "B5", 5)] == [
        "A12", "A12", "A12", "A12", None, None, None, None, "A5"]
    assert parse_month("नवंबर") == 11 and parse_month("Nov") == 11 and parse_month("११") == 11
    assert parse_month("13") is None and parse_month("x") is None


def test_sniffing_uses_the_bytes_not_a_claimed_type():
    assert sniff_media_type(JPEG) == "image/jpeg" and sniff_media_type(b"%PDF-1.4 x") == "application/pdf"
    assert sniff_media_type(b"\x89PNG\r\n\x1a\nxx") == "image/png" and sniff_media_type(b"II*\x00xx") == "image/tiff"
    assert sniff_media_type(b"GIF89a") is None and sniff_media_type(b"") is None


def test_form_from_result_reads_rows_and_the_lowest_confidence_per_row():
    form = form_from_result(RESULT, NOTES, reader="x")
    assert (form.month, form.year, form.asha_id, form.total_paise) == (11, 2026, "ASHA-A", 70000)
    assert [r.serial for r in form.rows] == ["A5", "A12"]
    assert [r.units for r in form.rows] == [3, 2]
    assert form.rows[1].asha_amount_paise == 40000 and form.rows[0].bcpm_amount_paise is None
    assert [r.confidence for r in form.rows] == [0.95, 0.55]


def test_missing_annotations_mean_unknown_confidence_never_certain():
    form = form_from_result(RESULT, None, reader="x")
    assert all(r.confidence is None for r in form.rows)


@pytest.mark.parametrize("result", [None, {}, [], "text"])
def test_an_empty_or_wrong_shaped_result_is_an_error(result):
    with pytest.raises(ReaderError) as raised:
        form_from_result(result, None, reader="x")
    assert raised.value.code == "empty"


def test_malformed_rows_are_an_error():
    for bad in ({"rows": "x"}, {"rows": ["x"]}):
        with pytest.raises(ReaderError) as raised:
            form_from_result(bad, None, reader="x")
        assert raised.value.code == "malformed"


def test_extracted_form_survives_a_json_round_trip():
    form = form_from_result(RESULT, NOTES, reader="x")
    assert ExtractedForm.from_json(json.loads(json.dumps(form.to_json()))) == form


# --- mock -------------------------------------------------------------------------------------
def test_mock_reader_scripts_results_and_errors():
    form = ExtractedForm(month=1, year=2026, rows=[FormRow("A5", units=1)])
    mock = MockDocumentReader(ReaderError("timeout"), form)
    with pytest.raises(ReaderError):
        mock.read(b"x", "image/jpeg")
    assert mock.read(b"x", "image/jpeg") is form and mock.read(b"x", "image/jpeg") is form
    assert mock.calls == 3
    with pytest.raises(ReaderError):
        MockDocumentReader().read(b"x", "image/jpeg")


# --- Sarvam -----------------------------------------------------------------------------------
def test_sarvam_submits_polls_and_fetches_with_the_documented_arguments():
    fake = FakeDocAi(statuses=("pending", "running", "completed"))
    sarvam, clock = reader(fake)
    form = sarvam.read(JPEG, "image/jpeg")
    call = fake.extract_calls[0]
    assert call["language"] == "hi-IN" and call["output_format"] == "json" and call["mode"] == "basic"
    assert json.loads(call["schema"])["properties"]["rows"]["type"] == "array"
    name, handle, mime = call["file"][0]
    assert name.endswith(".jpg") and mime == "image/jpeg" and handle.read() == JPEG
    assert call["idempotency_key"] and fake.status_calls == 3
    assert clock.slept == [3.0, 3.0, 3.0]
    assert form.reader == "sarvam" and not form.partial and [r.serial for r in form.rows] == ["A5", "A12"]


def test_sarvam_pdf_goes_in_as_a_pdf_and_the_key_follows_the_bytes():
    fake = FakeDocAi()
    reader(fake)[0].read(b"%PDF-1.4 a", "application/pdf")
    reader(fake)[0].read(b"%PDF-1.4 b", "application/pdf")
    assert fake.extract_calls[0]["file"][0][0].endswith(".pdf")
    assert fake.extract_calls[0]["idempotency_key"] != fake.extract_calls[1]["idempotency_key"]


def test_sarvam_partial_completion_is_marked_partial():
    sarvam, _ = reader(FakeDocAi(statuses=("partially_completed",)))
    assert sarvam.read(JPEG, "image/jpeg").partial is True


def test_sarvam_submit_is_retried_with_backoff_on_429_and_5xx():
    fake = FakeDocAi(extract_errors=[ApiError(status_code=429), ApiError(status_code=503)])
    sarvam, clock = reader(fake)
    assert sarvam.read(JPEG, "image/jpeg").rows
    assert len(fake.extract_calls) == 3 and clock.slept[:2] == [2.0, 4.0]


def test_sarvam_gives_up_after_the_attempts_and_reports_a_timeout():
    fake = FakeDocAi(extract_errors=[ApiError(status_code=503)] * 5)
    sarvam, _ = reader(fake, attempts=3)
    with pytest.raises(ReaderError) as raised:
        sarvam.read(JPEG, "image/jpeg")
    assert raised.value.code == "timeout" and len(fake.extract_calls) == 3


def test_sarvam_a_refused_request_is_not_retried():
    fake = FakeDocAi(extract_errors=[ApiError(status_code=401)])
    sarvam, _ = reader(fake)
    with pytest.raises(ReaderError) as raised:
        sarvam.read(JPEG, "image/jpeg")
    assert raised.value.code == "failed" and len(fake.extract_calls) == 1


def test_sarvam_a_job_that_never_finishes_times_out():
    fake = FakeDocAi(statuses=("running",))
    sarvam, clock = reader(fake, timeout_s=20.0)
    with pytest.raises(ReaderError) as raised:
        sarvam.read(JPEG, "image/jpeg")
    assert raised.value.code == "timeout" and clock.now >= 20.0


@pytest.mark.parametrize("status", ["failed", "rejected"])
def test_sarvam_a_failed_job_is_an_error(status):
    sarvam, _ = reader(FakeDocAi(statuses=(status,)))
    with pytest.raises(ReaderError) as raised:
        sarvam.read(JPEG, "image/jpeg")
    assert raised.value.code == "failed"


def test_sarvam_empty_result_is_an_error():
    sarvam, _ = reader(FakeDocAi(result={}))
    with pytest.raises(ReaderError) as raised:
        sarvam.read(JPEG, "image/jpeg")
    assert raised.value.code == "empty"


def test_sarvam_status_errors_are_retried_then_succeed():
    fake = FakeDocAi(statuses=("running", "completed"), status_errors=[httpx.ReadTimeout("slow")])
    sarvam, _ = reader(fake)
    assert sarvam.read(JPEG, "image/jpeg").rows


def test_sarvam_without_a_key_is_unavailable():
    with pytest.raises(ReaderError) as raised:
        SarvamDocumentReader("")
    assert raised.value.code == "unavailable"


# --- Gemini -----------------------------------------------------------------------------------
def gemini(handler):
    return GeminiDocumentReader("g-key", "gemini-test", http=httpx.Client(transport=httpx.MockTransport(handler)))


def answer(payload):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]}


def test_gemini_reads_rows_and_caps_its_own_confidence():
    seen = {}

    def handler(request):
        seen["url"], seen["key"], seen["body"] = str(request.url), request.headers["x-goog-api-key"], json.loads(request.content)
        rows = [dict(r, confidence=0.99) for r in RESULT["rows"]]
        return httpx.Response(200, json=answer(dict(RESULT, rows=rows)))

    form = gemini(handler).read(JPEG, "image/jpeg")
    assert "gemini-test:generateContent" in seen["url"] and seen["key"] == "g-key"
    assert seen["body"]["contents"][0]["parts"][1]["inline_data"]["mime_type"] == "image/jpeg"
    assert [r.confidence for r in form.rows] == [readers.GEMINI_CONFIDENCE_CAP] * 2 and form.reader == "gemini"


def test_gemini_row_without_confidence_is_unknown():
    form = gemini(lambda r: httpx.Response(200, json=answer(RESULT))).read(JPEG, "image/jpeg")
    assert all(r.confidence is None for r in form.rows)


@pytest.mark.parametrize("response, code", [
    (httpx.Response(500, text="x"), "failed"),
    (httpx.Response(200, json={"candidates": []}), "malformed"),
    (httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}), "malformed"),
    (httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "[1]"}]}}]}), "malformed"),
    (httpx.Response(200, json=answer({})), "empty"),
])
def test_gemini_bad_answers_are_errors(response, code):
    with pytest.raises(ReaderError) as raised:
        gemini(lambda r: response).read(JPEG, "image/jpeg")
    assert raised.value.code == code


def test_gemini_timeout_is_an_error():
    def handler(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ReaderError) as raised:
        gemini(handler).read(JPEG, "image/jpeg")
    assert raised.value.code == "timeout"


# --- choosing a reader ------------------------------------------------------------------------
def test_reader_choice_follows_the_setting_and_fails_closed(tmp_path):
    assert build_reader(make_settings(tmp_path, sarvam_api_key="k")).name == "sarvam"
    assert build_reader(make_settings(tmp_path, doc_reader="gemini", gemini_api_key=SecretStr("g"))).name == "gemini"
    for bad in ({"doc_reader": "gemini"}, {"doc_reader": "nope"}, {"doc_reader": "mock"}, {"doc_reader": "sarvam"}):
        with pytest.raises(ReaderError):
            build_reader(make_settings(tmp_path, **bad))
