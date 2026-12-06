import asyncio
import base64
import json
import logging
import re
import shutil
import time
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from asha_shahayak.auth.dependencies import authenticate_request, require_permission
from asha_shahayak.auth.permissions import Permission
from asha_shahayak.auth.principal import Principal
from asha_shahayak.auth.routes import router as auth_router
from asha_shahayak.config import Settings, get_settings
from asha_shahayak.db.enums import Role
from asha_shahayak.audio import to_wav_16k
from asha_shahayak.factset import FactSet
from asha_shahayak.middleware import RequestContextMiddleware
from asha_shahayak.privacy import scrub_numbers
from asha_shahayak.registry import AshaRegistry
from asha_shahayak.status import StatusStore
from asha_shahayak.storage import IntakeStore
from asha_shahayak.tts import synthesize_hindi
from asha_shahayak.whatsapp import (
    ASHA_ID_PATTERN,
    reply_context_for_text,
)


ROOT = Path(__file__).resolve().parent
settings = Settings()
# The demo routes live on a router so the production app and this standalone app mount
# exactly the same, equally protected, handlers.
router = APIRouter()
app = FastAPI(title="ASHA Shahayak Local Demo Bot")
logger = logging.getLogger(__name__)

OWN_ID_ONLY_REPLY = "आप सिर्फ़ अपनी ASHA ID की जानकारी देख सकती हैं।"
SIGNED_IN_REPLY = "आप अपनी ID से जुड़ी हैं। भुगतान के बारे में पूछ सकती हैं।"


def require_demo_enabled(settings: Settings = Depends(get_settings)) -> None:
    """The chat demo is off unless the operator turns it on. 404, not 403: when it is
    off the routes should look like they do not exist."""
    if not settings.demo_enabled:
        raise HTTPException(status_code=404, detail="Not Found")

STT_URL = "https://api.sarvam.ai/speech-to-text"
# saaras:v3 is Sarvam's current model; saarika:v2.5 is legacy and kept as a fallback.
STT_MODELS = (("saaras:v3", {"mode": "transcribe"}), ("saarika:v2.5", {}))
MAX_AUDIO_BYTES = 5 * 1024 * 1024
MIN_AUDIO_BYTES = 1500

VOICE_ERROR = "आवाज़ समझ नहीं आई, दोबारा बोलें या text भेजें।"
VOICE_MESSAGES = {
    "empty": "आवाज़ साफ़ नहीं आई, थोड़ा पास से और धीरे बोलकर दोबारा भेजें।",
    "too_short": "आवाज़ बहुत छोटी थी, कम से कम 2 सेकंड बोलें।",
    "too_long": "आवाज़ बहुत लंबी है, 30 सेकंड से छोटा message भेजें।",
    "no_key": "Voice अभी चालू नहीं है, कृपया text भेजें।",
    "auth": "Voice service की key सही नहीं है, कृपया text भेजें।",
    "quota": "Voice service अभी व्यस्त है, थोड़ी देर बाद कोशिश करें या text भेजें।",
    "service": "Voice service अभी जवाब नहीं दे रही, थोड़ी देर बाद कोशिश करें या text भेजें।",
}

# --- Conversation state -------------------------------------------------------
# The browser sends an `x-session-id` header so every visitor has their own selected
# ASHA ID. The module-level `selected_asha_id` is only the fallback for callers that
# send no session id (older clients and tests).
selected_asha_id: str | None = None
SESSION_TTL_SECONDS = 6 * 60 * 60
MAX_SESSIONS = 2000
_sessions: dict[str, tuple[str, float]] = {}
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

PAYMENT_QUERY_MARKERS = (
    "payment",
    "paisa",
    "paise",
    "eske payment",
    "iske payment",
    "bhugtan",
    "kab milega",
    "kab aayega",
    "kab ayega",
    "status",
    "भुगतान",
    "पैसा",
    "पैसे",
    "पेमेंट",
    "पेमेन्ट",
    "पेमेण्ट",
    "स्टेटस",
    "स्थिति",
    "कब मिलेगा",
    "कब आएगा",
    "कब आयेगा",
    "इसका भुगतान",
    "इसके भुगतान",
)
STAGE_LABELS = {
    "anm_pending": "ANM वाउचर लंबित",
    "moic_pending": "MOIC स्वीकृति लंबित",
    "bam_pending": "BAM भुगतान लंबित",
    "paid": "भुगतान पूरा हो चुका है",
}

# Plain spoken-Hindi names used only to make the payment reply sound human.
HEAD_HI = {
    "institutional_delivery": "संस्थागत प्रसव",
    "home_visit": "घर-घर विज़िट",
    "vaccination": "टीकाकरण",
    "family_planning": "परिवार नियोजन",
    "asha_incentive": "आशा प्रोत्साहन राशि",
}
MONTH_HI = {
    "January": "जनवरी",
    "February": "फ़रवरी",
    "March": "मार्च",
    "April": "अप्रैल",
    "May": "मई",
    "June": "जून",
    "July": "जुलाई",
    "August": "अगस्त",
    "September": "सितंबर",
    "October": "अक्टूबर",
    "November": "नवंबर",
    "December": "दिसंबर",
}
MONTH_NAMES_HI = list(MONTH_HI.values())

# Voice transcripts say "ASHA 106" or "आशा १०६" instead of "ASHA-106".
SPOKEN_ID_PATTERN = re.compile(
    r"(?:asha|आशा)[\s\-_]*([A-Za-z]{0,3}[0-9०-९][A-Za-z0-9०-९_-]*)",
    re.IGNORECASE,
)
DIGIT_MAP = str.maketrans("०१२३४५६७८९", "0123456789")


class TextMessage(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    speak: bool = False


class VoiceError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def session_id_from(request: Request | None) -> str | None:
    if request is None:
        return None
    value = (request.headers.get("x-session-id") or "").strip()
    return value if SESSION_ID_PATTERN.match(value) else None


def _purge_sessions() -> None:
    now = time.time()
    for key in [k for k, (_, seen) in _sessions.items() if now - seen > SESSION_TTL_SECONDS]:
        _sessions.pop(key, None)
    while len(_sessions) > MAX_SESSIONS:
        _sessions.pop(next(iter(_sessions)))


def get_selected_asha_id(session_id: str | None) -> str | None:
    if not session_id:
        return selected_asha_id
    _purge_sessions()
    entry = _sessions.get(session_id)
    return entry[0] if entry else None


def set_selected_asha_id(session_id: str | None, asha_id: str) -> None:
    global selected_asha_id
    if not session_id:
        selected_asha_id = asha_id
        return
    _sessions.pop(session_id, None)
    _sessions[session_id] = (asha_id, time.time())
    _purge_sessions()


def save_demo_message(payload: dict[str, Any]) -> tuple[str, bool]:
    if isinstance(payload.get("text"), str):
        payload = {**payload, "text": scrub_numbers(payload["text"])}
    return IntakeStore(settings.database_path, settings.receipt_prefix).save_or_get(
        source="ivr",
        external_message_id=f"demo-{uuid4().hex}",
        payload_json=json.dumps(payload, ensure_ascii=False, sort_keys=True),
    )[:2]


def is_payment_query(text: str) -> bool:
    normalized = " ".join(text.casefold().split())
    return any(marker in normalized for marker in PAYMENT_QUERY_MARKERS)


def _spoken_date(iso: Any) -> str:
    """'2026-03-28' -> '28 मार्च'; empty string if the date cannot be read."""
    try:
        parsed = date.fromisoformat(str(iso))
        return f"{parsed.day} {MONTH_NAMES_HI[parsed.month - 1]}"
    except (TypeError, ValueError):
        return ""


def _whole_rupees(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def payment_status_reply(asha_id: str) -> tuple[str, FactSet]:
    rows = StatusStore(settings.database_path).for_asha(asha_id)
    if not rows:
        return f"{asha_id} के लिए भुगतान की स्थिति अपलोड नहीं हुई है।", FactSet()
    lines = [f"नमस्ते दीदी, {asha_id} के भुगतान की स्थिति ये है:"]
    paid_total = 0
    pending_total = 0
    for row in rows:
        stage = str(row["stage"] or "")
        head = HEAD_HI.get(row["head"], str(row["head"]).replace("_", " "))
        month_raw = str(row["month"]).title()
        month = MONTH_HI.get(month_raw, month_raw)
        amount = _whole_rupees(row["approved_amount"])
        when = _spoken_date(row["stage_date"])

        if stage == "paid":
            paid_total += amount
            on_date = f" {when} को" if when else ""
            lines.append(
                f"{month} में {head} के {amount} रुपये{on_date} आपको मिल चुके हैं।"
            )
        elif stage == "rejected":
            reason = str(row.get("remark") or "").strip()
            lines.append(
                f"{month} में {head} का दावा MOIC ने अस्वीकृत कर दिया है"
                + (f" (कारण: {reason})।" if reason else "।")
            )
        elif stage == "bam_pending":
            pending_total += amount
            lines.append(
                f"{month} में {head} के {amount} रुपये पास हो गए हैं, "
                "बस ब्लॉक से भुगतान आना बाकी है।"
            )
        elif stage == "moic_pending":
            pending_total += amount
            lines.append(
                f"{month} में {head} की स्वीकृति अभी MOIC के पास बाकी है।"
            )
        elif stage == "anm_pending":
            pending_total += amount
            lines.append(
                f"{month} में {head} का वाउचर अभी ANM के पास अटका है, "
                "इसलिए अभी भुगतान आगे नहीं बढ़ा है।"
            )
        else:
            pending_total += amount
            label = STAGE_LABELS.get(stage, stage)
            lines.append(f"{month} में {head} का काम अभी इस चरण में है: {label}।")
    if paid_total or pending_total:
        lines.append(
            f"कुल मिलाकर {paid_total} रुपये मिल चुके हैं "
            f"और {pending_total} रुपये आने बाकी हैं।"
        )
    return "\n".join(lines), FactSet()


def safe_reply_context(
    text: str,
    receipt_id: str,
    asha_id: str | None = None,
    sender: str = "local-demo",
) -> tuple[str, FactSet]:
    try:
        return reply_context_for_text(text, receipt_id, settings, sender, asha_id)
    except ValueError as error:
        if "extraction_errors" not in str(error):
            raise
        if text.strip().isdigit():
            return (
                "कृपया पूरी ASHA ID भेजें, जैसे ASHA-106। "
                "भुगतान पूछने के लिए लिखें: इसके payment के बारे में बताओ।",
                FactSet(),
            )
        return (
            "मैं इस संदेश से भुगतान की जानकारी नहीं समझ पाई। "
            "पहले ASHA ID भेजें, जैसे ASHA-106। फिर लिखें: "
            "इसके payment के बारे में बताओ। "
            "किसी खास काम की जानकारी चाहिए तो काम, महीना, गिनती और मिली राशि भी लिखें।",
            FactSet(),
        )


def extract_asha_id(text: str, known_ids: set[str]) -> tuple[str | None, str]:
    """Find an ASHA ID in typed or spoken text; return (id, text without the id)."""
    strict = ASHA_ID_PATTERN.search(text)
    if strict:
        return strict.group(1).upper(), ASHA_ID_PATTERN.sub("", text).strip()
    for match in SPOKEN_ID_PATTERN.finditer(text):
        candidate = "ASHA-" + match.group(1).translate(DIGIT_MAP).upper()
        if candidate in known_ids:  # only trust spoken IDs that really exist
            return candidate, f"{text[:match.start()]} {text[match.end():]}".strip()
    return None, text


DEMO_PLACEHOLDER_NAME = "(चैट से जोड़ी गई ASHA)"


def _auto_register_demo_asha(asha_id: str) -> bool:
    import zlib

    from asha_shahayak.db.engine import session_scope
    from asha_shahayak.db.models import Worker

    if not settings.session_salt or not re.fullmatch(r"ASHA-[A-Z0-9_-]{1,24}", asha_id):
        return False
    phone = f"99{zlib.crc32(asha_id.encode()) % 10**10:010d}"
    try:
        AshaRegistry(settings.database_path, settings.session_salt).import_csv(
            f"asha_id,phone_number\n{asha_id},{phone}\n".encode()
        )
        with session_scope(settings) as db:
            if db.query(Worker).filter(Worker.asha_id == asha_id).first() is None:
                db.add(Worker(asha_id=asha_id, full_name=DEMO_PLACEHOLDER_NAME, state_code="ZZ",
                              registration_status="registered"))
    except Exception:
        logger.exception("demo auto-registration failed")
        return False
    return True


def bot_response(
    text: str,
    receipt_id: str,
    session_id: str | None = None,
    *,
    locked_asha_id: str | None = None,
) -> dict[str, Any]:
    """`locked_asha_id` is set for a signed-in ASHA: she is identified by her account, so
    she can only ever see her own record and cannot pick another ID."""
    original_text = text
    sender = f"demo-{session_id}" if session_id else "local-demo"
    known_ids = AshaRegistry(settings.database_path, settings.session_salt).ids()
    requested_id, remaining = extract_asha_id(text, known_ids)
    if requested_id and requested_id not in known_ids and not locked_asha_id and settings.demo_open_chat:
        # Open demo only: naming a new ASHA ID in the chat adds her, so nobody has to pre-register.
        if _auto_register_demo_asha(requested_id):
            known_ids = AshaRegistry(settings.database_path, settings.session_salt).ids()

    if locked_asha_id:
        selected = locked_asha_id
        if requested_id is not None and requested_id != locked_asha_id:
            # Same words whether or not that other ID exists, so IDs can't be probed.
            return _plain_reply(original_text, receipt_id, selected, OWN_ID_ONLY_REPLY)
        if requested_id is not None:
            text, requested_id = remaining, None  # her own ID is redundant
        if not text.strip():
            return _plain_reply(original_text, receipt_id, selected, SIGNED_IN_REPLY)
    else:
        selected = get_selected_asha_id(session_id)

    if requested_id is None:
        if selected and is_payment_query(text):
            reply, facts = payment_status_reply(selected)
        else:
            reply, facts = safe_reply_context(text, receipt_id, selected, sender)
    elif requested_id not in known_ids:
        reply = (
            f"{requested_id} अपलोड की गई registry में नहीं मिली। "
            "ID जाँचकर दोबारा भेजें।"
        )
        facts = FactSet()
    else:
        selected = requested_id
        set_selected_asha_id(session_id, requested_id)
        if settings.demo_open_chat:
            # The open demo chat has no phone: link this chat to the ASHA so a photo or "हाँ" works.
            AshaRegistry(settings.database_path, settings.session_salt).bind_open_demo_chat(requested_id, sender)
        if not remaining:
            reply = (
                f"ASHA ID {selected} चुन ली गई है। "
                "अब भुगतान के बारे में पूछ सकते हैं।"
            )
            facts = FactSet()
        elif is_payment_query(remaining):
            reply, facts = payment_status_reply(selected)
        else:
            reply, facts = safe_reply_context(remaining, receipt_id, selected, sender)

    return _response_body(original_text, reply, receipt_id, selected, facts)


def _response_body(
    transcript: str, reply: str, receipt_id: str, asha_id: str | None, facts: FactSet
) -> dict[str, Any]:
    return {
        "ok": True,
        "kind": "text",
        "transcript": transcript,
        "reply": reply,
        "receipt_id": receipt_id,
        "asha_id": asha_id,
        "facts": [
            {
                "name": fact.name,
                "value": fact.value,
                "state": fact.state.value,
                "source": fact.source,
            }
            for fact in facts.all()
        ],
    }


def _plain_reply(
    transcript: str, receipt_id: str, asha_id: str | None, reply: str
) -> dict[str, Any]:
    return _response_body(transcript, reply, receipt_id, asha_id, FactSet())


# --- Voice in (speech to text) ---------------------------------------------------
def sniff_audio(audio: bytes, content_type: str = "") -> tuple[str, str]:
    """Return (filename, mime) for the audio, trusting the bytes over the header."""
    head = audio[:16]
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "voice.wav", "audio/wav"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "voice.webm", "audio/webm"
    if head[:4] == b"OggS":
        return "voice.ogg", "audio/ogg"
    if head[4:8] == b"ftyp":
        return "voice.m4a", "audio/mp4"
    if head[:4] == b"fLaC":
        return "voice.flac", "audio/flac"
    if head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "voice.mp3", "audio/mpeg"
    declared = content_type.split(";")[0].strip().lower()
    known = {
        "audio/mpeg": ("voice.mp3", "audio/mpeg"),
        "audio/aac": ("voice.aac", "audio/aac"),
        "audio/x-m4a": ("voice.m4a", "audio/mp4"),
        "audio/mp4": ("voice.m4a", "audio/mp4"),
    }
    return known.get(declared, ("voice.webm", "audio/webm"))


def prepare_audio(audio: bytes, content_type: str = "") -> tuple[str, bytes, str]:
    """Convert to 16 kHz WAV when ffmpeg exists; otherwise send the original with its
    real type (Sarvam accepts webm/ogg/mp4). Sending webm labelled as .wav is what
    used to make voice fail on hosts without ffmpeg."""
    if shutil.which("ffmpeg"):
        converted = to_wav_16k(audio)
        if converted is not audio:
            return "voice.wav", converted, "audio/wav"
    name, mime = sniff_audio(audio, content_type)
    return name, audio, mime


async def transcribe_voice(audio: bytes, content_type: str = "") -> tuple[str, str]:
    """Transcribe browser audio with Sarvam's HTTP API."""
    if not settings.sarvam_api_key:
        raise VoiceError("no_key")
    filename, payload, mime = await asyncio.to_thread(prepare_audio, audio, content_type)
    headers = {"api-subscription-key": settings.sarvam_api_key}
    url = getattr(settings, "sarvam_api_url", "") or STT_URL
    failure = VoiceError("service")
    async with httpx.AsyncClient(timeout=45) as client:
        for model, extra in STT_MODELS:
            data = {"model": model, "language_code": "hi-IN", **extra}
            try:
                response = await client.post(
                    url,
                    headers=headers,
                    files={"file": (filename, payload, mime)},
                    data=data,
                )
            except httpx.HTTPError as error:
                logger.warning("Sarvam STT network error (%s): %s", model, type(error).__name__)
                failure = VoiceError("service", type(error).__name__)
                continue
            if response.status_code in (401, 403):
                raise VoiceError("auth", str(response.status_code))
            if response.status_code == 429:
                raise VoiceError("quota")
            if response.status_code >= 400:
                logger.warning(
                    "Sarvam STT HTTP %s (%s, %s): %s",
                    response.status_code, model, mime, response.text[:200],
                )
                failure = VoiceError("service", f"http_{response.status_code}")
                continue
            body = response.json()
            transcript = str(body.get("transcript") or "").strip()
            if transcript:
                logger.info("Voice transcribed (%s, %d chars)", model, len(transcript))
                return transcript, str(body.get("language_code") or "hi-IN")
            failure = VoiceError("empty")
    raise failure


# --- Voice out (text to speech) ---------------------------------------------------
def speech_text(reply: str) -> str:
    """Make a reply easier to read aloud."""
    text = re.sub(r"₹\s*([0-9][0-9,]*)", r"\1 रुपये", reply)
    text = re.sub(r"\s*\n\s*", "। ", text)
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) > 2400:
        text = text[:2400].rsplit("।", 1)[0] + "।"
    return text


async def attach_audio(result: dict[str, Any]) -> None:
    """Add a spoken version of the reply; text reply is always kept as the fallback."""
    try:
        audio = await synthesize_hindi(speech_text(result.get("reply", "")))
    except Exception as error:
        logger.warning("voice reply failed: %s", type(error).__name__)
        audio = None
    if audio:
        result["audio_base64"] = base64.b64encode(audio).decode("ascii")
        result["audio_mime"] = "audio/wav"
    else:
        result["audio_error"] = "voice reply अभी उपलब्ध नहीं है, text जवाब ऊपर है।"


def _database_counts() -> dict[str, int | None]:
    try:
        registry = len(AshaRegistry(settings.database_path, settings.session_salt).ids())
        statuses = len(StatusStore(settings.database_path).all())
        return {"registry_count": registry, "status_rows": statuses}
    except Exception as error:
        logger.warning("health db check failed: %s", type(error).__name__)
        return {"registry_count": None, "status_rows": None}


_demo_only = [Depends(require_demo_enabled)]
_strict_chat_user = require_permission(Permission.CHAT_USE)


async def _chat_principal(request: Request, config: Settings = Depends(get_settings)) -> Principal:
    """A signed-in chat user; or, only in the open demo (ASHA_DEMO_OPEN_CHAT), a guest."""
    if config.demo_enabled and config.demo_open_chat:
        principal = await authenticate_request(request, config)
        if principal is not None and principal.has(Permission.CHAT_USE):
            return principal
        return Principal(
            username="demo-guest", role=Role.ASHA, auth_method="demo_guest",
            permissions=frozenset({Permission.CHAT_USE, Permission.CHAT_ANY_WORKER}),
        )
    return await _strict_chat_user(request, config)


_chat_user = Depends(_chat_principal)


def _locked_asha_id(principal: Principal) -> str | None:
    """None when the user may look up any worker; otherwise the one ID they are bound to."""
    if principal.has(Permission.CHAT_ANY_WORKER):
        return None
    if not principal.asha_id:
        raise HTTPException(
            status_code=403, detail="this account is not linked to an ASHA ID"
        )
    return principal.asha_id


def _scoped_session(principal: Principal, client_session: str | None) -> str:
    """Conversation state is keyed by user *and* the browser's session ID, so one signed-in
    person can never read or steer another person's conversation by guessing an ID."""
    owner = principal.user_id.hex if principal.user_id else principal.username
    return f"{owner}-{client_session or 'default'}"


@router.get("/chat", include_in_schema=False, dependencies=_demo_only)
async def chat_page() -> FileResponse:
    # The page itself carries no data; every API call it makes needs a signed-in user.
    return FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-store"})


@router.get("/api/health", include_in_schema=False, dependencies=_demo_only)
async def health(
    request: Request, config: Settings = Depends(get_settings)
) -> dict[str, Any]:
    """Anonymous callers learn only that the server is up. Nothing here reveals the
    database location; counts and configuration flags need the health-detail permission."""
    principal = await authenticate_request(request, config)
    has_key = bool(settings.sarvam_api_key)
    if principal is None and config.demo_open_chat:
        return {"ok": True, "open_chat": True, "voice_transcription": has_key, "voice_reply": has_key}
    if principal is None:
        return {"ok": True}
    body: dict[str, Any] = {"ok": True}
    if principal.has(Permission.CHAT_USE):
        body.update(voice_transcription=has_key, voice_reply=has_key)
    if principal.has(Permission.SYSTEM_HEALTH_DETAIL):
        body.update(
            ffmpeg=bool(shutil.which("ffmpeg")),
            session_salt_set=bool(settings.session_salt),
            **_database_counts(),
        )
    return body


@router.post("/api/text", dependencies=_demo_only)
async def text_message(
    message: TextMessage, request: Request, principal: Principal = _chat_user
) -> dict[str, Any]:
    locked = _locked_asha_id(principal)
    session_id = _scoped_session(principal, session_id_from(request))
    receipt_id, _duplicate = save_demo_message({"type": "text", "text": message.text})
    try:
        result = bot_response(message.text, receipt_id, session_id, locked_asha_id=locked)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        logger.exception("text reply failed")
        raise HTTPException(
            status_code=500, detail="सर्वर में दिक्कत आई, कृपया दोबारा कोशिश करें।"
        ) from error
    if message.speak:
        await attach_audio(result)
    return result


def _voice_failure(receipt_id: str, error: VoiceError) -> dict[str, Any]:
    logger.warning("voice failed: %s", error)
    return {
        "ok": False,
        "kind": "voice",
        "receipt_id": receipt_id,
        "error_code": error.code,
        "error": VOICE_MESSAGES.get(error.code, VOICE_ERROR),
    }


MAX_PHOTO_BYTES = 8 * 1024 * 1024


class _UploadedMedia:
    """Stands in for the WhatsApp media download: the bytes already arrived in the request."""

    def __init__(self, content: bytes, mime: str) -> None:
        self._content, self._mime = content, mime

    async def download_document(self, media_id: str) -> tuple[bytes, str]:
        return self._content, self._mime


def _sniff_photo(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    return None


@router.post("/api/photo", include_in_schema=False, dependencies=_demo_only)
async def photo_message(request: Request, principal: Principal = _chat_user) -> dict[str, Any]:
    """The web chat's version of sending a form photo on WhatsApp: same OCR, same rules,
    same confirm-with-हाँ step. The sender is this chat session, bound by sending an ASHA ID."""
    from asha_shahayak.claims_intake.service import process_photo_document

    content = await request.body()
    if not content:
        raise HTTPException(status_code=400, detail="फ़ोटो खाली है।")
    if len(content) > MAX_PHOTO_BYTES:
        raise HTTPException(status_code=413, detail="फ़ोटो बहुत बड़ी है (8 MB तक)।")
    mime = _sniff_photo(content)
    if mime is None:
        raise HTTPException(status_code=415, detail="कृपया JPG, PNG या PDF भेजें।")
    session_id = _scoped_session(principal, session_id_from(request))
    receipt_id, _dup = save_demo_message({"type": "image", "content_type": mime})
    replies: list[str] = []
    if settings.demo_open_chat:
        # Open demo: the ASHA ID typed earlier in this chat is all the "login" there is.
        chosen = get_selected_asha_id(session_id)
        registry = AshaRegistry(settings.database_path, settings.session_salt)
        if chosen is None or registry.resolve_sender(f"demo-{session_id}") is None:
            if chosen is None or not registry.bind_open_demo_chat(chosen, f"demo-{session_id}"):
                return {"ok": True, "kind": "photo", "receipt_id": receipt_id,
                        "replies": ["पहले अपनी ASHA ID लिखकर भेजें, जैसे ASHA-106। फिर फ़ोटो भेजें।"]}

    async def collect(text: str) -> None:
        replies.append(text)

    try:
        await process_photo_document(
            {"from": f"demo-{session_id}", "type": "image", "id": f"web-{receipt_id}", "image": {"id": "upload"}},
            settings,
            _UploadedMedia(content, mime),
            receipt_id,
            reply=collect,
        )
    except Exception:
        logger.exception("photo intake crashed")
        replies.append("फ़ोटो पढ़ते समय दिक्कत आई। कृपया दोबारा कोशिश करें।")
    # The first line is only "got it, reading"; the useful answer is the last one.
    return {"ok": True, "kind": "photo", "receipt_id": receipt_id, "replies": replies or ["फ़ोटो मिल गई।"]}


@router.post("/api/voice", dependencies=_demo_only)
async def voice_message(request: Request, principal: Principal = _chat_user) -> dict[str, Any]:
    locked = _locked_asha_id(principal)
    audio = await request.body()
    if not audio:
        raise HTTPException(status_code=400, detail="Voice recording is empty")
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail=VOICE_MESSAGES["too_long"])
    content_type = request.headers.get("content-type", "")
    session_id = _scoped_session(principal, session_id_from(request))
    receipt_id, _duplicate = save_demo_message(
        {"type": "audio", "content_type": content_type}
    )
    if len(audio) < MIN_AUDIO_BYTES:
        return _voice_failure(receipt_id, VoiceError("too_short"))
    try:
        transcript, language = await transcribe_voice(audio, content_type)
    except VoiceError as error:
        return _voice_failure(receipt_id, error)
    except Exception as error:
        logger.exception("voice transcription crashed")
        return _voice_failure(receipt_id, VoiceError("service", type(error).__name__))
    try:
        result = bot_response(transcript, receipt_id, session_id, locked_asha_id=locked)
    except Exception:
        logger.exception("voice reply crashed")
        return _voice_failure(receipt_id, VoiceError("service", "reply"))
    result.update({"kind": "voice", "language": language})
    await attach_audio(result)
    return result


@app.get("/", response_class=FileResponse, dependencies=_demo_only)
async def home() -> FileResponse:
    return FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-store"})


# The standalone app serves the same guarded routes plus the sign-in API.
app.add_middleware(RequestContextMiddleware)
app.include_router(router)
app.include_router(auth_router)


if __name__ == "__main__":
    import uvicorn

    # Loopback only. Expose it deliberately (reverse proxy + TLS) rather than by default.
    uvicorn.run("demo_test_bot.main:app", host="127.0.0.1", port=8010, reload=True)
