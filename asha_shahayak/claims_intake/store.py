"""Storage for photo claims: the encrypted photo, the encrypted read result, retention, and the
one scope-checked way to read a photo back.

* The photo and the read result are encrypted with the integration layer's Fernet keys
  (ASHA_INTEGRATION_ENCRYPTION_KEYS). With no key, nothing is stored: `CryptoUnavailable` is
  raised and the caller makes no claim. Plaintext is never written as a fallback.
* A beneficiary or line reference is an HMAC (ASHA_INTEGRATION_HASH_KEY), never the raw text.
* `purge_expired` clears the blobs after the retention period. The row stays, because it ties
  a claim to the message it came from.
* `read_photo` is the only reader. It checks the caller is an officer (or the ASHA herself)
  who may reach this worker, and writes an audit row. The intake service accounts cannot read.
"""

import hashlib
import json
import uuid
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..claims_service.service import ClaimError, _reaches_worker
from ..config import Settings
from ..db.enums import AuditOutcome, ConfigStatus, PhotoSubmissionStatus
from ..db.models import FormActivityAlias, PhotoClaimSubmission, Worker
from ..government_integration.core.crypto import CryptoUnavailable, SecretBox
from .readers import ExtractedForm
from .validation import ValidationResult

__all__ = [
    "CryptoUnavailable", "StoredResult", "alias_table", "awaiting_submission", "beneficiary_ref",
    "load_result", "purge_expired", "read_photo", "save_result", "store_photo",
]

READ_PERMISSIONS = (Permission.CLAIMS_VERIFY, Permission.CLAIMS_ENTER, Permission.CLAIMS_APPROVE,
                    Permission.CLAIMS_RECORD)
INTAKE_AUTH_METHODS = ("whatsapp-intake", "demo-bot")


def beneficiary_ref(settings: Settings, value: str) -> str:
    """A keyed hash of a beneficiary (or form line) reference, safe to store and to compare."""
    return SecretBox(settings).keyed_hash(value.strip().casefold(), "photo-claim-ref")


def store_photo(settings: Settings, db: Session, *, worker: Worker, channel: str, message_id: str,
                content: bytes, media_type: str, now: datetime) -> PhotoClaimSubmission:
    """Encrypt and add the photo as a new submission (flushed, not committed). A repeated
    (channel, message_id) violates the unique key; the caller looks it up first."""
    box = SecretBox(settings)
    submission = PhotoClaimSubmission(
        channel=channel, message_id=message_id, worker_id=worker.id, media_type=media_type,
        status=PhotoSubmissionStatus.RECEIVED.value,
        photo_sha256=hashlib.sha256(content).hexdigest(), encrypted_photo=box.encrypt(content),
        retain_until=now + timedelta(days=settings.photo_retention_days), created_at=now,
    )
    db.add(submission)
    db.flush()
    return submission


class StoredResult:
    """What was read and decided for a submission, plus the reply that was sent."""

    def __init__(self, form: ExtractedForm | None, validation: ValidationResult | None, reply: str | None):
        self.form, self.validation, self.reply = form, validation, reply


def save_result(settings: Settings, submission: PhotoClaimSubmission, *, form: ExtractedForm | None,
                validation: ValidationResult | None, reply: str | None) -> None:
    payload = {
        "form": form.to_json() if form else None,
        "validation": validation.as_dict() if validation else None,
        "reply": reply,
    }
    submission.encrypted_result = SecretBox(settings).encrypt(json.dumps(payload, ensure_ascii=False).encode())


def load_result(settings: Settings, submission: PhotoClaimSubmission) -> StoredResult | None:
    """The stored result, or None if it was purged or cannot be decrypted."""
    if submission.encrypted_result is None:
        return None
    try:
        data = json.loads(SecretBox(settings).decrypt(submission.encrypted_result))
    except (CryptoUnavailable, ValueError):
        return None
    return StoredResult(
        ExtractedForm.from_json(data["form"]) if data.get("form") else None,
        ValidationResult.from_dict(data["validation"]) if data.get("validation") else None,
        data.get("reply"))


def awaiting_submission(db: Session, worker_id, now: datetime, window_hours: int) -> PhotoClaimSubmission | None:
    """The newest submission of this worker that is waiting for her yes or no. One older than the
    window is marked expired and not returned."""
    row = db.scalar(sa.select(PhotoClaimSubmission).where(
        PhotoClaimSubmission.worker_id == worker_id,
        PhotoClaimSubmission.status == PhotoSubmissionStatus.AWAITING_CONFIRMATION.value,
    ).order_by(PhotoClaimSubmission.created_at.desc()).limit(1))
    if row is not None and row.created_at + timedelta(hours=window_hours) < now:
        row.status = PhotoSubmissionStatus.EXPIRED.value
        db.flush()
        return None
    return row


def alias_table(db: Session) -> dict[str, set[str]]:
    """Active, approved alias rows as {alias text: {serials}}. Draft and retired rows are ignored."""
    table: dict[str, set[str]] = {}
    for row in db.scalars(sa.select(FormActivityAlias).where(
            FormActivityAlias.status == ConfigStatus.ACTIVE.value)):
        table.setdefault(" ".join(row.alias.casefold().split()), set()).add(row.serial)
    return table


def purge_expired(db: Session, now: datetime, *, dry_run: bool = False) -> int:
    """Clear the photo and the read result of submissions past `retain_until`."""
    due = sa.and_(
        PhotoClaimSubmission.retain_until < now,
        sa.or_(PhotoClaimSubmission.encrypted_photo.is_not(None),
               PhotoClaimSubmission.encrypted_result.is_not(None)))
    if dry_run:
        return db.scalar(sa.select(sa.func.count()).select_from(PhotoClaimSubmission).where(due)) or 0
    return db.execute(sa.update(PhotoClaimSubmission).where(due).values(
        encrypted_photo=None, encrypted_result=None, purged_at=now)).rowcount or 0


def read_photo(settings: Settings, db: Session, principal: Principal, submission_id) -> tuple[bytes, str]:
    """The photo as (bytes, media type), for a person who may reach this worker. Every refusal
    looks the same as "no such photo", so a block cannot tell whether another block's exists."""
    try:
        submission = db.get(PhotoClaimSubmission, uuid.UUID(str(submission_id)))
    except ValueError:
        submission = None
    worker = db.get(Worker, submission.worker_id) if submission else None
    allowed = (
        submission is not None and worker is not None
        and principal.auth_method not in INTAKE_AUTH_METHODS
        and principal.user_id is not None
        and any(principal.has(p) for p in READ_PERMISSIONS)
        and _reaches_worker(db, principal, worker)
    )
    if not allowed:
        record_audit(db, action="claims_intake.photo_read", outcome=AuditOutcome.DENIED, principal=principal,
                     resource_type="photo_claim_submission", resource_id=str(submission_id))
        raise ClaimError("photo_not_found", "that photo is not in your records", 404)
    if submission.encrypted_photo is None:
        raise ClaimError("photo_removed", "that photo was removed after the retention period", 410)
    try:
        content = SecretBox(settings).decrypt(submission.encrypted_photo)
    except CryptoUnavailable as error:
        raise ClaimError("photo_unreadable", "the photo cannot be read right now", 503) from error
    record_audit(db, action="claims_intake.photo_read", principal=principal,
                 resource_type="photo_claim_submission", resource_id=str(submission.id))
    return content, submission.media_type
