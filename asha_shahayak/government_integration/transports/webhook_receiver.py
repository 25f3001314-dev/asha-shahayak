"""Inbound webhooks, for a state whose system really offers them. Nothing assumes they exist.

A call is accepted only when: the connector is LIVE, enabled and in an authorised connected status;
the HMAC signature (method, path, timestamp, nonce, body hash) verifies against the connector's
stored secret; the timestamp is fresh; and the nonce was not seen before (replay protection, kept in
`integration_webhook_events`). A call that fails authentication leaves no row and gets one generic answer; a call that is
authenticated, accepted or refused, leaves a webhook event row. The body is
stored encrypted without personal fields. Events are written through the event store, so
a re-delivery of the same event adds nothing to the ledger."""

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...config import Settings
from ...db.base import utcnow
from ...db.enums import LedgerEventType, SourceMode, VerificationResult, WebhookStatus
from ...db.models import IntegrationConnector, IntegrationRawPayload, IntegrationWebhookEvent
from ..access import StateScope
from ..core.credential_manager import CredentialError, CredentialManager
from ..core.crypto import SecretBox
from ..core.idempotency import canonical_json, payload_hash
from ..core.request_signing import SignatureError, verify_request
from ..sanitize import strip_personal_fields
from ..ledger import LedgerConflict, LedgerError
from ..status import CONNECTED
from ..synchronization.dead_letter_queue import DeadLetterQueue
from ..synchronization.retry_manager import safe_message
from ..tracking.event_store import EventStore, ObservedEvent

MAX_BODY_BYTES = 256 * 1024
SECRET_NAME = "webhook_secret"


#: The one answer for every refusal before the signature is verified, so a caller who cannot sign
#: learns nothing about which connectors exist or what status they are in.
NOT_AUTHENTICATED = "the request could not be authenticated"


class WebhookRejected(Exception):
    """The call was refused. `reason` is safe to return to the caller."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class WebhookResult:
    webhook_event: IntegrationWebhookEvent
    created: int
    duplicates: int
    rejected: int = 0


def parse_events(body: bytes, system: str) -> list[ObservedEvent]:
    try:
        data = json.loads(body)
    except ValueError as error:
        raise WebhookRejected("the body is not valid JSON") from error
    items = data.get("events") if isinstance(data, dict) and "events" in data else [data]
    if not isinstance(items, list) or not items or len(items) > 500:
        raise WebhookRejected("the body must hold between 1 and 500 events")
    events = []
    for item in items:
        if not isinstance(item, dict):
            raise WebhookRejected("each event must be an object")
        try:
            when = item.get("occurred_at")
            moment = datetime.fromisoformat(str(when).replace("Z", "+00:00")) if when else None
            if moment is not None and moment.tzinfo is None:
                raise ValueError("occurred_at needs a UTC offset")
            amount = item.get("amount_paise")
            if amount is not None and (not isinstance(amount, int) or isinstance(amount, bool) or amount < 0):
                raise ValueError("amount_paise must be a whole number of paise")
            events.append(ObservedEvent(
                external_system=system, source_mode=SourceMode.LIVE,
                event_type=LedgerEventType(item["event_type"]), external_event_id=str(item["external_event_id"])[:160],
                stage_marker=item.get("stage_marker"), claim_ref=item.get("claim_number"),
                external_transaction_id=item.get("transaction_reference"), pfms_reference=item.get("pfms_reference"),
                batch_reference=item.get("batch_number"), amount_paise=amount, source_timestamp=moment,
                transaction_date=date.fromisoformat(item["transaction_date"]) if item.get("transaction_date") else None,
                raw=item,
            ))
        except (KeyError, ValueError, TypeError) as error:
            raise WebhookRejected(f"invalid event: {error}"[:160]) from error
    return events


class WebhookReceiver:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox, settings: Settings):
        self.db, self.scope, self.box, self.settings = db, scope, box, settings

    def _record(self, connector, replay_key, valid, status, body_hash, reason=None, when=None, ts=None):
        row = IntegrationWebhookEvent(
            state_code=connector.state_code, connector_code=connector.connector_code, replay_key=replay_key,
            signature_valid=valid, status=status.value, payload_hash=body_hash, reject_reason=reason,
            source_timestamp=ts,
        )
        self.db.add(row)
        self.db.flush()
        return row

    def receive(
        self, connector: IntegrationConnector, *, method: str, path: str, body: bytes,
        timestamp: str, nonce: str, signature: str, now: datetime | None = None,
    ) -> WebhookResult:
        self.scope.require(connector.state_code)
        now = now or utcnow()
        body_hash = payload_hash(body.decode("utf-8", "replace"))
        if (not connector.enabled or SourceMode(connector.mode) is not SourceMode.LIVE
                or connector.status not in {s.value for s in CONNECTED}):
            raise WebhookRejected(NOT_AUTHENTICATED)
        if len(body) > MAX_BODY_BYTES:
            raise WebhookRejected("the body is too large")
        if not nonce or len(nonce) > 120:
            raise WebhookRejected(NOT_AUTHENTICATED)
        try:
            CredentialManager(self.db, self.box, self.scope).use_secret(
                connector.id, SECRET_NAME,
                lambda secret: verify_request(secret, method, path, body, timestamp=timestamp, nonce=nonce,
                                              signature=signature, now=now),
                now=now)
        except (SignatureError, CredentialError):
            # No row is written: nothing unauthenticated may grow the database.
            raise WebhookRejected(NOT_AUTHENTICATED)
        replay_key = nonce
        if self.db.scalar(sa.select(IntegrationWebhookEvent.id).where(
                IntegrationWebhookEvent.state_code == connector.state_code,
                IntegrationWebhookEvent.connector_code == connector.connector_code,
                IntegrationWebhookEvent.replay_key == replay_key)):
            raise WebhookRejected("this request was already received")
        try:
            events = parse_events(body, connector.connector_code)
        except WebhookRejected as error:
            self._record(connector, replay_key, True, WebhookStatus.REJECTED, body_hash, error.reason[:160])
            raise
        try:
            with self.db.begin_nested():  # two identical nonces racing: the unique key lets one win
                hook = self._record(connector, replay_key, True, WebhookStatus.VERIFIED, body_hash,
                                    ts=datetime.fromtimestamp(int(timestamp), tz=now.tzinfo))
        except sa.exc.IntegrityError as error:
            raise WebhookRejected("this request was already received") from error
        clean, _ = strip_personal_fields(json.loads(body))
        self.db.add(IntegrationRawPayload(
            state_code=connector.state_code, webhook_event_id=hook.id,
            encrypted_payload=self.box.encrypt(canonical_json(clean).encode("utf-8")), payload_hash=body_hash,
            retain_until=now + timedelta(days=self.settings.integration_payload_retention_days)))
        store = EventStore(self.db, self.scope, self.box, self.settings)
        dead_letters = DeadLetterQueue(self.db, self.scope, self.box)
        created = duplicates = rejected = 0
        for observed in events:
            try:
                with self.db.begin_nested():
                    result = store.record(observed, actor_identity=f"webhook:{connector.connector_code}",
                                          verification=VerificationResult.SIGNATURE_VALID,
                                          state_code=connector.state_code, now=now)
            except (LedgerError, ValueError, sa.exc.IntegrityError) as error:
                # One bad event must not roll back the batch and the nonce: quarantine it, as the sync engine does.
                dead_letters.add_record(
                    connector, observed,
                    reason_code="ledger_conflict" if isinstance(error, LedgerConflict) else "ledger_refused",
                    reason=safe_message(error), verification=VerificationResult.SIGNATURE_VALID.value)
                rejected += 1
                continue
            if hook.ledger_event_id is None:
                hook.ledger_event_id = result.event.id
            created += result.created
            duplicates += not result.created
        hook.status = WebhookStatus.PROCESSED.value
        self.db.flush()
        return WebhookResult(hook, created, duplicates, rejected)
