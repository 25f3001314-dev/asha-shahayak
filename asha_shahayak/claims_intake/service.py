"""WhatsApp document intake, ASHA confirmation, and claim creation."""

import logging
import re
from collections import defaultdict
from typing import Any

import httpx
import sqlalchemy as sa

from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..config import Settings
from ..db.engine import session_scope
from ..db.enums import Role
from ..db.models import Claim, ClaimItem, IncentiveHead, PhotoIntake, Worker
from ..government_integration.dashboards.worker_access import worker_for_registered_asha_id
from ..registry import AshaRegistry
from .rates import resolve_activity_rates
from .readers import DocumentReaderError, get_document_reader
from .store import DuplicateDocumentError, PhotoIntakeError, PhotoIntakeStore
from .validation import IntakeValidation, validate_extraction

logger = logging.getLogger(__name__)


def _worker_for_sender(settings: Settings, sender: str) -> Worker | None:
    if not settings.session_salt:
        return None
    asha_id = AshaRegistry(settings.database_path, settings.session_salt).resolve_sender(sender)
    if not asha_id:
        return None
    with session_scope(settings) as db:
        return worker_for_registered_asha_id(db, asha_id)


_FLAG_TEXT = {
    "verified_rate_or_mapping_unavailable": "दर/मैपिंग उपलब्ध नहीं",
    "quantity_missing_or_invalid": "संख्या साफ़ नहीं",
    "unit_rate_mismatch": "दर मेल नहीं खाती",
    "asha_total_mismatch": "जोड़ गलत",
    "activity_missing": "गतिविधि साफ़ नहीं",
    "invalid_amount": "राशि साफ़ नहीं",
}


def _read_summary(validation: IntakeValidation, *, only_problems: bool = False, limit: int = 8) -> str:
    """What the form reader saw, one short line per filled row, so the ASHA can check it."""
    rows: list[str] = []
    if "asha_id_mismatch" in validation.flags:
        rows.append("⚠ फ़ॉर्म की ASHA ID आपकी ID से मेल नहीं खाती")
    if "asha_name_mismatch" in validation.flags:
        rows.append("⚠ फ़ॉर्म का नाम आपके नाम से मेल नहीं खाता")
    for line in validation.lines:
        if only_problems and not line.flags:
            continue
        rate = f"₹{line.unit_rate_paise // 100}" if line.unit_rate_paise is not None else "दर ?"
        text = f"क्रम {line.sequence}: {line.quantity or '?'} × {rate}"
        if line.asha_total_paise is not None:
            text += f" = ₹{line.asha_total_paise // 100}"
        reasons = list(dict.fromkeys(_FLAG_TEXT[f] for f in line.flags if f in _FLAG_TEXT))
        if reasons:
            text += " ⚠ " + ", ".join(reasons)
        rows.append(text)
    extra = len(rows) - limit
    rows = rows[:limit]
    if extra > 0:
        rows.append(f"... और {extra} पंक्तियाँ")
    return "\n".join(rows)


_MISSING_TEXT = {
    "asha_id": "ASHA ID", "asha_name": "नाम", "period_month": "माह", "period_year": "वर्ष",
    "rows": "भरी हुई पंक्तियाँ",
}
_FIELD_TEXT = {
    "monthly_quantity": "संख्या", "activity": "गतिविधि", "program": "कार्यक्रम",
    "incentive_per_unit_rupees": "दर", "asha_total_rupees": "कुल राशि", "bcpm_total_rupees": "BCPM राशि",
}


def _diagnosis(extraction: Any, validation: IntakeValidation) -> str:
    """Say what the reader saw in the header and exactly which fields were missing."""
    seen = (
        f"ID: {extraction.asha_id or '—'}, नाम: {extraction.asha_name or '—'}, "
        f"माह: {extraction.period_month or '—'}/{extraction.period_year or '—'}, "
        f"भरी पंक्तियाँ: {len(validation.lines)}"
    )
    gaps: list[str] = []
    for name in validation.missing_fields:
        found = re.fullmatch(r"rows\[(\d+)\]\.(\w+)", name)
        if found:
            index = int(found.group(1)) - 1
            serial = validation.lines[index].sequence if 0 <= index < len(validation.lines) else found.group(1)
            gaps.append(f"क्रम {serial}: {_FIELD_TEXT.get(found.group(2), found.group(2))}")
        else:
            gaps.append(_MISSING_TEXT.get(name, name))
    text = f"पढ़ा गया → {seen}"
    if gaps:
        text += "\nकमी: " + ", ".join(gaps[:6]) + (f" ... (+{len(gaps) - 6})" if len(gaps) > 6 else "")
    return text


def _guidance(validation: IntakeValidation) -> str:
    if validation.status == "incomplete":
        if "verified_rate_or_mapping_unavailable" in validation.flags:
            return (
                "इस गतिविधि की सत्यापित दर या स्वीकृत मैपिंग उपलब्ध नहीं है। "
                "अभी दावा नहीं बनाया गया। कृपया अपने ANM/BCPM से जाँच करवाएँ।"
            )
        return (
            "फ़ॉर्म में कुछ जानकारी साफ़ नहीं पढ़ी गई। ASHA ID, महीना, गतिविधि और संख्या "
            "जाँचकर साफ़ फ़ोटो दोबारा भेजें। अभी दावा नहीं बनाया गया।"
        )
    if validation.status == "review":
        return (
            "पढ़ी गई जानकारी में मिलान नहीं है। कृपया ASHA ID, दर और कुल राशि जाँचें; "
            "सही फ़ॉर्म की साफ़ फ़ोटो भेजें। अभी दावा नहीं बनाया गया।"
        )
    return ""


async def process_photo_document(
    message: dict[str, Any],
    settings: Settings,
    media_client: Any,
    receipt_id: str,
    reply: Any = None,
) -> bool:
    """`reply` (async callable taking text) replaces the WhatsApp send, e.g. for the web chat."""
    sender = str(message.get("from", ""))
    media_type = str(message.get("type", ""))
    media = message.get(media_type, {})
    media_id = media.get("id") if isinstance(media, dict) else None
    if not sender or not media_id:
        return False

    async def say(text: str) -> None:
        if reply is not None:
            await reply(text)
        else:
            await _send_reply(settings, sender, text, receipt_id=receipt_id)

    await say("फ़ोटो मिल गई है, पढ़ रही हूँ।")
    if reply is None:
        await _deliver_notices(settings, sender)

    worker = _worker_for_sender(settings, sender)
    if worker is None:
        await say("यह नंबर ASHA खाते से सत्यापित नहीं है। अपने ANM से पंजीकरण जाँचें।")
        return False
    try:
        content, mime_type = await media_client.download_document(str(media_id))
    except (ValueError, OSError, httpx.HTTPError) as error:
        logger.info("WhatsApp document rejected: %s", type(error).__name__)
        await say("फ़ाइल पढ़ने योग्य नहीं है। कृपया PDF, JPG या PNG की साफ़ फ़ोटो भेजें।")
        return False

    store = PhotoIntakeStore(settings)
    message_id = str(message.get("id", ""))
    worker_missing = False
    duplicate_status: str | None = None
    try:
        with session_scope(settings) as db:
            current_worker = db.get(Worker, worker.id)
            if current_worker is None:
                worker_missing = True
            else:
                stored = store.create_or_get(
                    db,
                    external_message_id=message_id,
                    worker=current_worker,
                    mime_type=mime_type,
                    content=content,
                )
                intake = stored.intake
                if stored.duplicate:
                    duplicate_status = intake.status
                else:
                    intake.status = "processing"
                    intake_id = intake.id
    except DuplicateDocumentError:
        await say("यह फ़ॉर्म पहले ही भेजा जा चुका है और इस पर दावा बन चुका है। नए महीने के लिए नया भरा हुआ फ़ॉर्म भेजें।")
        return False
    except PhotoIntakeError as error:
        logger.warning("photo intake persistence refused: %s", str(error))
        await say("सुरक्षित भंडारण उपलब्ध नहीं है। फ़ोटो दर्ज नहीं हुई; बाद में फिर कोशिश करें।")
        return False
    if worker_missing:
        await say("ASHA रिकॉर्ड नहीं मिला। अपने ANM से संपर्क करें。")
        return False
    if duplicate_status is not None:
        if duplicate_status == "confirmation_pending":
            await say("पढ़ी गई जानकारी सही है? केवल हाँ या नहीं लिखें।")
        return duplicate_status in {"confirmation_pending", "claim_created"}

    try:
        extraction = await get_document_reader(settings).read(content, mime_type)
    except DocumentReaderError as error:
        logger.warning("photo OCR unavailable: %s", str(error))
        with session_scope(settings) as db:
            intake = db.get(PhotoIntake, intake_id)
            if intake:
                intake.status = "failed"
        await say("फ़ोटो पढ़ी नहीं जा सकी। कृपया साफ़ फ़ोटो दोबारा भेजें।")
        return False

    with session_scope(settings) as db:
        intake = db.get(PhotoIntake, intake_id)
        current_worker = db.get(Worker, worker.id)
        if intake is None or current_worker is None or intake.status != "processing":
            return False
        rates: dict[str, tuple[str, int]] = {}
        demo_labels: set[str] = set()
        if (
            settings.demo_open_chat
            and current_worker.full_name == "(चैट से जोड़ी गई ASHA)"
            and extraction.asha_name
        ):
            current_worker.full_name = extraction.asha_name.strip()[:200]  # demo chat: first form names her
        if extraction.period_year and extraction.period_month and 1 <= extraction.period_month <= 12:
            rates, demo_labels = resolve_activity_rates(
                db,
                current_worker,
                year=extraction.period_year,
                month=extraction.period_month,
                settings=settings,
            )
        validation = validate_extraction(
            extraction,
            expected_asha_id=current_worker.asha_id,
            expected_asha_name=current_worker.full_name,
            activity_rates=rates,
            demo_labels=demo_labels,
            confidence_threshold=settings.confidence_medium_threshold,
        )
        existing_claim = None
        if extraction.period_year and extraction.period_month:
            existing_claim = db.scalar(
                sa.select(Claim.id).where(
                    Claim.worker_id == current_worker.id,
                    Claim.period_year == extraction.period_year,
                    Claim.period_month == extraction.period_month,
                    Claim.status != "returned_for_correction",
                )
            )
        if existing_claim is not None:
            data = validation.as_dict()
            data["status"] = "review"
            data["flags"] = list(dict.fromkeys([*data["flags"], "claim_already_exists"]))
            status = "review"
            message_text = (
                "इस महीने का दावा पहले से दर्ज है। दोबारा दावा नहीं बनाया गया; "
                "कृपया ANM/BCPM से जाँच करवाएँ।"
            )
        else:
            status = validation.status
            message_text = _guidance(validation)
            if validation.status == "ok":
                status = "confirmation_pending"
                data = validation.as_dict()
                demo_notice = any(line.demo_rate for line in validation.lines)
                message_text = (
                    "फ़ोटो से गतिविधि और संख्या पढ़ी गई:\n"
                    f"{_read_summary(validation)}\n"
                    "जानकारी सही है? केवल हाँ या नहीं लिखें।"
                )
            else:
                data = validation.as_dict()
                problems = _read_summary(validation, only_problems=True)
                if message_text:
                    message_text += f"\n{_diagnosis(extraction, validation)}"
                    if problems:
                        message_text += f"\n{problems}"
        store.save_extraction(
            db, intake, extraction, status=status, validation=data
        )
    if message_text:
        await say(message_text)
    return True


def confirm_latest_photo(
    text: str,
    sender: str,
    settings: Settings,
    confirmation: bool | None,
) -> str | None:
    """Confirm exactly one sender-bound intake and create its monthly claim atomically."""
    worker = _worker_for_sender(settings, sender)
    if worker is None:
        return None
    with session_scope(settings) as db:
        intake = db.scalar(
            sa.select(PhotoIntake)
            .where(
                PhotoIntake.worker_id == worker.id,
                PhotoIntake.status == "confirmation_pending",
            )
            .order_by(PhotoIntake.created_at.desc())
            .limit(1)
        )
        if intake is None:
            return None
        if confirmation is None:
            return "कृपया पढ़ी गई जानकारी की पुष्टि के लिए केवल हाँ या नहीं लिखें।"
        if not confirmation:
            intake.status = "cancelled"
            return "ठीक है। इस फ़ॉर्म से दावा नहीं बनाया गया।"
        intake_id = intake.id

    from ..claims_service.service import ClaimError, build_claim, record_activity

    try:
        with session_scope(settings) as db:
            intake = db.get(PhotoIntake, intake_id)
            if intake is None or intake.status != "confirmation_pending":
                return "यह पुष्टि पहले ही दर्ज हो चुकी है।"
            current_worker = db.get(Worker, worker.id)
            if current_worker is None:
                return "ASHA रिकॉर्ड नहीं मिला। अपने ANM से संपर्क करें।"
            store = PhotoIntakeStore(settings)
            extraction = store.decrypt_extraction(intake)
            if not extraction.period_year or not extraction.period_month:
                intake.status = "incomplete"
                return "महीना या वर्ष साफ़ नहीं पढ़ा गया। कृपया सही फ़ॉर्म भेजें।"
            rates, demo_labels = resolve_activity_rates(
                db,
                current_worker,
                year=extraction.period_year,
                month=extraction.period_month,
                settings=settings,
            )
            validation = validate_extraction(
                extraction,
                expected_asha_id=current_worker.asha_id,
                expected_asha_name=current_worker.full_name,
                activity_rates=rates,
                demo_labels=demo_labels,
                confidence_threshold=settings.confidence_medium_threshold,
            )
            if validation.status != "ok":
                store.save_extraction(
                    db,
                    intake,
                    extraction,
                    status=validation.status,
                    validation=validation.as_dict(),
                )
                return _guidance(validation) or "जानकारी की फिर से जाँच ज़रूरी है।"
            existing_claim = db.scalar(
                sa.select(Claim.id).where(
                    Claim.worker_id == current_worker.id,
                    Claim.period_year == extraction.period_year,
                    Claim.period_month == extraction.period_month,
                    Claim.status != "returned_for_correction",
                )
            )
            if existing_claim:
                intake.status = "review"
                return "इस महीने का दावा पहले से दर्ज है। नया दावा नहीं बनाया गया।"

            grouped: dict[str, int] = defaultdict(int)
            for line in validation.lines:
                if line.activity_type is None or line.quantity <= 0:
                    intake.status = "incomplete"
                    return "गतिविधि की स्वीकृत मैपिंग नहीं मिली। दावा नहीं बनाया गया।"
                grouped[line.activity_type] += line.quantity
            principal = Principal(
                username="whatsapp-intake",
                role=Role.ASHA,
                permissions=frozenset({Permission.CLAIMS_RECORD}),
                auth_method="whatsapp-intake",
                asha_id=current_worker.asha_id,
            )
            intake_ref = f"photo-intake:{intake.id}"
            for index, (activity_type, quantity) in enumerate(sorted(grouped.items()), 1):
                record_activity(
                    db,
                    principal,
                    current_worker,
                    activity_type=activity_type,
                    activity_date=None,
                    quantity=quantity,
                    period_year=extraction.period_year,
                    period_month=extraction.period_month,
                    external_ref=f"{intake_ref}:activity:{index}",
                    evidence_ref=intake_ref,
                )
            result = build_claim(
                db,
                principal,
                current_worker,
                extraction.period_year,
                extraction.period_month,
            )
            if result.claim is None or result.claim.calculated_amount_paise <= 0:
                raise ClaimError("claim_not_buildable", "no eligible claim items", 422)
            store.link_claim(db, intake, result.claim.id)
            demo_notice = any(line.demo_rate for line in validation.lines)
            status_lines = [
                (head.code.lower(), (item.calculated_amount_paise or 0) // 100, item.quantity)
                for item, head in db.execute(
                    sa.select(ClaimItem, IncentiveHead)
                    .join(IncentiveHead, ClaimItem.incentive_head_id == IncentiveHead.id)
                    .where(ClaimItem.claim_id == result.claim.id, ClaimItem.status == "active")
                )
            ]
            status_ref = (
                current_worker.asha_id, extraction.period_month, str(intake.id), result.claim.claim_number
            )
    except (ClaimError, PhotoIntakeError) as error:
        logger.warning("photo claim creation refused: %s", type(error).__name__)
        with session_scope(settings) as db:
            intake = db.get(PhotoIntake, intake_id)
            if intake and intake.status == "confirmation_pending":
                intake.status = "failed"
        return "दावा सुरक्षित रूप से नहीं बन पाया। कृपया ANM से संपर्क करें।"

    _show_to_moic(settings, status_ref, status_lines)
    return "आपकी पुष्टि दर्ज हुई और फ़ॉर्म ANM की समीक्षा के लिए भेजा गया।"


def _show_to_moic(settings: Settings, ref: tuple, lines: list[tuple[str, int, int]]) -> None:
    """Put the confirmed form on the MOIC approvals page (and so in the ASHA's record, which the
    chatbot answers from). Failure here never undoes the claim: it is logged and the ASHA is
    still told her form was received."""
    import calendar
    from datetime import date

    from ..status import StatusStore

    asha_id, month_number, intake_id, claim_number = ref
    month = calendar.month_name[month_number].lower()
    try:
        StatusStore(settings.database_path).add_photo_rows(
            asha_id, month, lines, intake_id=intake_id,
            claim_number=claim_number, stage_date=date.today().isoformat(),
        )
    except Exception:
        logger.exception("could not show the photo claim on the MOIC page")


async def _send_reply(settings: Settings, to: str, text: str, *, receipt_id: str) -> None:
    from ..whatsapp import send_reply

    await send_reply(settings, to, text, receipt_id=receipt_id)


async def _deliver_notices(settings: Settings, sender: str) -> None:
    from .notifications import deliver_pending_photo_notices

    await deliver_pending_photo_notices(settings, sender)
