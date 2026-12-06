"""Encrypted persistence for WhatsApp photo claim intake."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import Settings
from ..db.models import Claim, PhotoIntake, Worker
from ..government_integration.core.crypto import CryptoUnavailable, SecretBox
from .readers import DocumentExtraction


class PhotoIntakeError(Exception):
    """A safe, expected refusal to persist or retrieve a document intake."""


class DuplicateDocumentError(PhotoIntakeError):
    """The same file (same SHA-256) has already been used to make a claim."""


class DuplicateDocumentError(PhotoIntakeError):
    """The same file (same SHA-256) has already been used to make a claim."""


@dataclass(frozen=True)
class StoredPhoto:
    intake: PhotoIntake
    duplicate: bool


class PhotoIntakeStore:
    """Stores only ciphertext and non-content identifiers; never stores a phone number."""

    def __init__(self, settings: Settings, box: SecretBox | None = None) -> None:
        self.settings = settings
        self.box = box or SecretBox(settings)

    def create_or_get(
        self,
        db: Session,
        *,
        external_message_id: str,
        worker: Worker,
        mime_type: str,
        content: bytes,
        now: datetime | None = None,
    ) -> StoredPhoto:
        if not external_message_id or not content:
            raise PhotoIntakeError("message id and document are required")
        if mime_type not in {"application/pdf", "image/jpeg", "image/png"}:
            raise PhotoIntakeError("unsupported document type")
        now = now or datetime.now(timezone.utc)
        existing = db.scalar(
            sa.select(PhotoIntake).where(PhotoIntake.external_message_id == external_message_id)
        )
        if existing is not None:
            if existing.worker_id != worker.id:
                raise PhotoIntakeError("message id is already bound to another worker")
            return StoredPhoto(existing, True)
        digest = hashlib.sha256(content).hexdigest()
        # The hash row is kept even after the photo itself is deleted, so a reused file is caught later too.
        if not self.settings.allow_duplicate_documents and db.scalar(
            sa.select(PhotoIntake.id).where(
                PhotoIntake.content_sha256 == digest, PhotoIntake.status == "claim_created"
            ).limit(1)
        ) is not None:
            raise DuplicateDocumentError("this document was already used for a claim")
        digest = hashlib.sha256(content).hexdigest()
        # The hash row is kept even after the photo itself is deleted, so a reused file is caught later too.
        if not self.settings.allow_duplicate_documents and db.scalar(
            sa.select(PhotoIntake.id).where(
                PhotoIntake.content_sha256 == digest, PhotoIntake.status == "claim_created"
            ).limit(1)
        ) is not None:
            raise DuplicateDocumentError("this document was already used for a claim")
        try:
            ciphertext = self.box.encrypt(content)
        except CryptoUnavailable as error:
            raise PhotoIntakeError("encrypted document storage is not configured") from error
        row = PhotoIntake(
            external_message_id=external_message_id,
            worker_id=worker.id,
            mime_type=mime_type,
            byte_size=len(content),
            content_sha256=digest,
            document_ciphertext=ciphertext,
            status="received",
            expires_at=now + timedelta(days=self.settings.photo_intake_retention_days),
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
            return StoredPhoto(row, False)
        except IntegrityError:
            existing = db.scalar(
                sa.select(PhotoIntake).where(PhotoIntake.external_message_id == external_message_id)
            )
            if existing is None:
                raise
            if existing.worker_id != worker.id:
                raise PhotoIntakeError("message id is already bound to another worker")
            return StoredPhoto(existing, True)

    def save_extraction(
        self,
        db: Session,
        intake: PhotoIntake,
        extraction: DocumentExtraction,
        *,
        status: str,
        validation: dict | None = None,
    ) -> None:
        if status not in {"incomplete", "review", "confirmation_pending", "failed"}:
            raise ValueError("invalid extraction state")
        payload = json.dumps(
            {"extraction": extraction.model_dump(mode="json"), "validation": validation},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        try:
            intake.extraction_ciphertext = self.box.encrypt(payload)
        except CryptoUnavailable as error:
            raise PhotoIntakeError("encrypted OCR storage is not configured") from error
        intake.status = status
        db.flush()

    def decrypt_document(self, intake: PhotoIntake) -> bytes:
        if intake.document_ciphertext is None:
            raise PhotoIntakeError("document has expired")
        try:
            return self.box.decrypt(intake.document_ciphertext)
        except CryptoUnavailable as error:
            raise PhotoIntakeError("document cannot be decrypted") from error

    def decrypt_extraction(self, intake: PhotoIntake) -> DocumentExtraction:
        if intake.extraction_ciphertext is None:
            raise PhotoIntakeError("extracted fields are unavailable")
        try:
            payload = self.box.decrypt(intake.extraction_ciphertext)
            decoded = json.loads(payload)
            return DocumentExtraction.model_validate(decoded.get("extraction", decoded))
        except (CryptoUnavailable, ValueError) as error:
            raise PhotoIntakeError("extracted fields cannot be read") from error

    def decrypt_validation(self, intake: PhotoIntake) -> dict | None:
        if intake.extraction_ciphertext is None:
            raise PhotoIntakeError("extracted fields are unavailable")
        try:
            payload = json.loads(self.box.decrypt(intake.extraction_ciphertext))
        except (CryptoUnavailable, ValueError) as error:
            raise PhotoIntakeError("extracted fields cannot be read") from error
        validation = payload.get("validation")
        return validation if isinstance(validation, dict) else None

    def by_message_id(self, db: Session, external_message_id: str) -> PhotoIntake | None:
        return db.scalar(
            sa.select(PhotoIntake).where(PhotoIntake.external_message_id == external_message_id)
        )

    def purge_expired(
        self, db: Session, *, now: datetime | None = None, dry_run: bool = False
    ) -> int:
        now = now or datetime.now(timezone.utc)
        expired = sa.select(PhotoIntake).where(
            PhotoIntake.expires_at <= now,
            sa.or_(
                PhotoIntake.document_ciphertext.is_not(None),
                PhotoIntake.extraction_ciphertext.is_not(None),
            ),
        )
        rows = list(db.scalars(expired))
        if not dry_run:
            for row in rows:
                row.document_ciphertext = None
                row.extraction_ciphertext = None
            db.flush()
        return len(rows)

    def link_claim(self, db: Session, intake: PhotoIntake, claim_id: uuid.UUID) -> None:
        intake.claim_id = claim_id
        intake.status = "claim_created"
        db.flush()
        from .notifications import queue_status_notice

        claim = db.get(Claim, claim_id)
        if claim is not None:
            queue_status_notice(db, claim)
