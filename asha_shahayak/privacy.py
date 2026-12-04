"""Keep personal data out of what is stored from incoming messages."""

import re
from typing import Any

from .session import sender_hash

# Ten or more digits in a row look like a phone, account or ID number, and they are never
# needed to reconcile a claim. Latin and Devanagari digits are both covered.
_LONG_NUMBER = re.compile(r"[0-9०-९]{10,}")
REMOVED = "[number removed]"
REDACTED_PAYLOAD = '{"redacted": true}'


def scrub_numbers(text: str) -> str:
    return _LONG_NUMBER.sub(REMOVED, text)


def minimize_whatsapp_message(message: dict[str, Any], salt: str) -> dict[str, Any]:
    """The part of a Meta message worth keeping for audit and retries.

    The raw webhook carries the sender's phone number, the profile name and our own
    business number. None of that is stored: the sender appears only as a salted hash
    (and not at all if no salt is configured), the same pseudonym the complaint and
    session tables already use.
    """
    kept: dict[str, Any] = {
        "id": message.get("id"),
        "type": message.get("type"),
        "timestamp": message.get("timestamp"),
    }
    sender = message.get("from")
    if sender and salt:
        kept["sender_hash"] = sender_hash(str(sender), salt)
    if message.get("type") == "text":
        body = (message.get("text") or {}).get("body", "")
        kept["text"] = {"body": scrub_numbers(str(body))}
    elif message.get("type") == "audio":
        audio = message.get("audio") or {}
        kept["audio"] = {"id": audio.get("id"), "mime_type": audio.get("mime_type")}
    return kept
