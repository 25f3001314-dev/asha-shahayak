"""Schema-bound readers for monthly ASHA incentive forms."""

import asyncio
import json
import time
from decimal import Decimal
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from ..config import Settings

SUPPORTED_MIME_TYPES = frozenset({"application/pdf", "image/jpeg", "image/png"})
_TERMINAL_STATES = frozenset({"completed", "partially_completed", "failed", "rejected"})
_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "asha_id": {"type": ["string", "null"], "description": "ASHA worker ID on the form"},
        "asha_name": {"type": ["string", "null"], "description": "ASHA worker name"},
        "period_month": {"type": ["integer", "null"], "description": "Reporting month, 1 to 12"},
        "period_year": {"type": ["integer", "null"], "description": "Reporting year"},
        "rows": {
            "type": "array",
            "description": "One row per incentive activity",
            "items": {
                "type": "object",
                "properties": {
                    "sequence": {"type": ["integer", "null"], "description": "क्रम संख्या"},
                    "program": {"type": ["string", "null"], "description": "कार्यक्रम"},
                    "activity": {"type": ["string", "null"], "description": "गतिविधि"},
                    "incentive_per_unit_rupees": {
                        "type": ["number", "null"],
                        "description": "प्रति इकाई प्रोत्साहन राशि, रुपये में",
                    },
                    "monthly_quantity": {
                        "type": ["integer", "null"],
                        "description": "माह में किया गया कार्य, संख्या",
                    },
                    "asha_total_rupees": {
                        "type": ["number", "null"],
                        "description": "कुल राशि, आशा द्वारा, रुपये में",
                    },
                    "bcpm_total_rupees": {
                        "type": ["number", "null"],
                        "description": "कुल राशि, BCPM द्वारा, रुपये में",
                    },
                },
                "required": [
                    "sequence",
                    "program",
                    "activity",
                    "incentive_per_unit_rupees",
                    "monthly_quantity",
                    "asha_total_rupees",
                    "bcpm_total_rupees",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["asha_id", "asha_name", "period_month", "period_year", "rows"],
    "additionalProperties": False,
}


class ActivityRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence: int | None = None
    program: str | None = None
    activity: str | None = None
    incentive_per_unit_rupees: Decimal | None = None
    monthly_quantity: int | None = None
    asha_total_rupees: Decimal | None = None
    bcpm_total_rupees: Decimal | None = None


class DocumentExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asha_id: str | None = None
    asha_name: str | None = None
    period_month: int | None = None
    period_year: int | None = None
    rows: list[ActivityRow] = Field(default_factory=list, max_length=200)
    field_confidences: dict[str, float] = Field(default_factory=dict)


class DocumentReaderError(Exception):
    """A safe provider/configuration failure while reading a document."""


class DocumentReader(Protocol):
    async def read(self, content: bytes, mime_type: str) -> DocumentExtraction:
        """Return normalized fields without making a claim or changing a record."""


class MockDocumentReader:
    """A deterministic reader for offline tests and explicitly selected demos."""

    def __init__(self, extraction: DocumentExtraction) -> None:
        self.extraction = extraction

    async def read(self, content: bytes, mime_type: str) -> DocumentExtraction:
        if not content or mime_type not in SUPPORTED_MIME_TYPES:
            raise DocumentReaderError("unsupported or empty document")
        return self.extraction


class SarvamDocumentReader:
    def __init__(self, settings: Settings) -> None:
        if not settings.sarvam_api_key:
            raise DocumentReaderError("Sarvam document reader is not configured")
        self.settings = settings

    async def read(self, content: bytes, mime_type: str) -> DocumentExtraction:
        """Read the form; if the month, year, name or rows came back empty, read the same photo once
        more and keep whatever the second read found (each read of a photo can differ a little)."""
        extraction = await self._read_once(content, mime_type)
        if _needs_second_read(extraction):
            try:
                second = await self._read_once(content, mime_type)
            except DocumentReaderError:
                second = None
            if second is not None:
                extraction = _merge_reads(extraction, second)
        return extraction

    async def _read_once(self, content: bytes, mime_type: str) -> DocumentExtraction:
        if not content or mime_type not in SUPPORTED_MIME_TYPES:
            raise DocumentReaderError("unsupported or empty document")
        try:
            raw = await asyncio.wait_for(
                asyncio.to_thread(self._extract_sync, content, mime_type),
                timeout=self.settings.document_reader_timeout_seconds,
            )
        except TimeoutError as error:
            raise DocumentReaderError("document reader timed out") from error
        except DocumentReaderError:
            raise
        except Exception as error:
            raise DocumentReaderError("document reader failed") from error
        try:
            return _normalize_result(raw)
        except (TypeError, ValueError) as error:
            raise DocumentReaderError("document reader returned invalid fields") from error

    def _extract_sync(self, content: bytes, mime_type: str) -> dict[str, Any]:
        from sarvamai import SarvamAI

        extension = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}[mime_type]
        client = SarvamAI(api_subscription_key=self.settings.sarvam_api_key)
        job = client.doc_ai.extract(
            file=[(f"asha-form.{extension}", content, mime_type)],
            schema=json.dumps(_SCHEMA, ensure_ascii=False),
            language="hi-IN",
            output_format="json",
            mode="basic",
        )
        deadline = time.monotonic() + self.settings.document_reader_timeout_seconds
        status = job
        while str(status.status).casefold() not in _TERMINAL_STATES:
            if time.monotonic() >= deadline:
                raise DocumentReaderError("document reader timed out")
            time.sleep(max(0.1, min(self.settings.document_reader_poll_interval_seconds, 5)))
            status = client.doc_ai.get_status(job_id=job.job_id)
        if str(status.status).casefold() not in {"completed", "partially_completed"}:
            raise DocumentReaderError("document reader could not process the form")
        result = client.doc_ai.get_results(job_id=job.job_id)
        return {
            "result": result.result,
            "annotations": getattr(result, "annotations", None),
        }


def _filled_rows(extraction: DocumentExtraction) -> int:
    return sum(
        1
        for row in extraction.rows
        if any(v not in (None, 0) for v in (row.monthly_quantity, row.asha_total_rupees, row.bcpm_total_rupees))
    )


def _needs_second_read(extraction: DocumentExtraction) -> bool:
    month_ok = extraction.period_month is not None and 1 <= extraction.period_month <= 12
    year_ok = extraction.period_year is not None and 2000 <= extraction.period_year <= 2100
    return not (month_ok and year_ok and extraction.asha_name and _filled_rows(extraction) > 0)


def _merge_reads(first: DocumentExtraction, second: DocumentExtraction) -> DocumentExtraction:
    """Header fields the first read missed come from the second; the read with more filled rows wins."""
    for name in ("asha_id", "asha_name", "period_month", "period_year"):
        if getattr(first, name) in (None, "") and getattr(second, name) not in (None, ""):
            setattr(first, name, getattr(second, name))
    if _filled_rows(second) > _filled_rows(first):
        first.rows = second.rows
        first.field_confidences = second.field_confidences
    return first


def _normalize_result(raw: dict[str, Any]) -> DocumentExtraction:
    values = raw.get("result", raw)
    if not isinstance(values, dict):
        raise ValueError("result must be an object")
    extraction = DocumentExtraction.model_validate(values)
    annotations = raw.get("annotations")
    if isinstance(annotations, dict):
        confidences: dict[str, float] = {}
        for field_name, annotation in annotations.items():
            if not isinstance(annotation, dict):
                continue
            score = annotation.get("confidence")
            if isinstance(score, (int, float)) and 0 <= score <= 1:
                confidences[field_name] = float(score)
        extraction.field_confidences = confidences
    return extraction


def get_document_reader(settings: Settings) -> DocumentReader:
    provider = settings.document_reader.strip().casefold()
    if provider == "sarvam":
        return SarvamDocumentReader(settings)
    raise DocumentReaderError("document reader provider is not configured")
