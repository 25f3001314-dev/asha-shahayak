from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from asha_shahayak.claims_intake.readers import DocumentExtraction
from asha_shahayak.claims_intake.store import PhotoIntakeError, PhotoIntakeStore
from asha_shahayak.config import Settings
from asha_shahayak.db.base import Base
from asha_shahayak.db.models import Worker


def _session():
    engine = sa.create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine)


def _worker(db):
    worker = Worker(
        asha_id="ASHA-101",
        full_name="Synthetic Worker",
        state_code="UP",
        registration_status="registered",
    )
    db.add(worker)
    db.flush()
    return worker


def test_photo_intake_encrypts_content_and_is_idempotent():
    db = _session()
    worker = _worker(db)
    settings = Settings(
        integration_encryption_keys=Fernet.generate_key().decode(),
        photo_intake_retention_days=10,
    )
    store = PhotoIntakeStore(settings)
    original = b"%PDF-1.7 synthetic test document"
    first = store.create_or_get(
        db, external_message_id="wamid-test-1", worker=worker,
        mime_type="application/pdf", content=original,
    )
    again = store.create_or_get(
        db, external_message_id="wamid-test-1", worker=worker,
        mime_type="application/pdf", content=b"different replay bytes",
    )

    assert not first.duplicate
    assert again.duplicate
    assert first.intake.document_ciphertext != original
    assert store.decrypt_document(first.intake) == original
    assert first.intake.worker_id == worker.id
    assert first.intake.external_message_id == "wamid-test-1"
    db.close()


def test_photo_intake_requires_encryption_and_retention_clears_ciphertext():
    db = _session()
    worker = _worker(db)
    no_key = PhotoIntakeStore(Settings())
    with pytest.raises(PhotoIntakeError, match="not configured"):
        no_key.create_or_get(
            db, external_message_id="wamid-no-key", worker=worker,
            mime_type="image/jpeg", content=b"\xff\xd8\xffsynthetic",
        )

    store = PhotoIntakeStore(
        Settings(integration_encryption_keys=Fernet.generate_key().decode())
    )
    now = datetime.now(timezone.utc)
    intake = store.create_or_get(
        db, external_message_id="wamid-expired", worker=worker,
        mime_type="image/jpeg", content=b"\xff\xd8\xffsynthetic", now=now - timedelta(days=31),
    ).intake
    store.save_extraction(
        db, intake, DocumentExtraction(asha_id="ASHA-101"), status="incomplete"
    )

    assert store.purge_expired(db, now=now) == 1
    assert intake.document_ciphertext is None
    assert intake.extraction_ciphertext is None
    assert store.purge_expired(db, now=now, dry_run=True) == 0
    db.close()


def test_photo_message_id_cannot_be_rebound_to_another_worker():
    db = _session()
    worker = _worker(db)
    other = Worker(
        asha_id="ASHA-202",
        full_name="Other Synthetic Worker",
        state_code="UP",
        registration_status="registered",
    )
    db.add(other)
    db.flush()
    store = PhotoIntakeStore(
        Settings(integration_encryption_keys=Fernet.generate_key().decode())
    )
    store.create_or_get(
        db, external_message_id="wamid-bound", worker=worker,
        mime_type="image/png", content=b"\x89PNG\r\n\x1a\nsynthetic",
    )

    with pytest.raises(PhotoIntakeError, match="another worker"):
        store.create_or_get(
            db, external_message_id="wamid-bound", worker=other,
            mime_type="image/png", content=b"\x89PNG\r\n\x1a\nsynthetic",
        )
    db.close()
