"""Regression tests for the review of the V3 integration layer: dead-letter replay and webhook batches."""

import json

import pytest
import sqlalchemy as sa

from asha_shahayak.db import models
from asha_shahayak.db.enums import ConnectorStatus
from asha_shahayak.government_integration.service import ConnectorService
from asha_shahayak.government_integration.synchronization import DeadLetterQueue
from asha_shahayak.government_integration.transports.webhook_receiver import NOT_AUTHENTICATED, WebhookRejected
from tests.test_database_foundation import make_user
from tests.test_government_integration import UP, box, cfg  # noqa: F401  (fixtures)
from tests.test_government_sync import BODY, NOW, hook, live, observed, signed, world  # noqa: F401

pytestmark = pytest.mark.govint


def test_replaying_a_dead_letter_from_an_attested_import_keeps_it_attested(world):
    db, connector = world["db"], world["connectors"]["bank_response_file"]
    queue = DeadLetterQueue(db, UP, world["box"])
    item = queue.add_record(connector, observed("payment_success", "P-1", external_transaction_id="UTR-P"),
                            reason_code="ledger_refused", reason="test", verification="attested")
    officer = make_user(db, "bam")
    world["engine"].replay_dead_letter(connector, item, user_id=officer.id, reason="cause fixed", actor_identity="u")
    assert db.scalar(sa.select(models.PaymentEventLedger.verification_result)) == "attested"


def test_the_stored_verification_cannot_be_mistaken_for_a_record_field(world):
    connector = world["connectors"]["bank_response_file"]
    queue = DeadLetterQueue(world["db"], UP, world["box"])
    item = queue.add_record(connector, observed("payment_success", "P-2"), reason_code="x", reason="t",
                            verification="signature_valid")
    assert queue.payload(item).external_event_id == "P-2"
    world["engine"].replay_dead_letter(connector, item, user_id=make_user(world["db"], "bam").id,
                                       reason="cause fixed", actor_identity="u")
    # only attested and schema_valid are ever reused from a stored value
    assert world["db"].scalar(sa.select(models.PaymentEventLedger.verification_result)) == "schema_valid"


# --- 7. webhook refusals are one generic answer and store nothing -------------------------------------------------
def test_every_unauthenticated_webhook_refusal_is_the_same_and_leaves_no_row(world, live, hook):
    db = world["db"]
    for nonce, kwargs in (("n1", {"secret": b"wrong"}), ("n2", {})):
        with pytest.raises(WebhookRejected) as bad:
            hook.receive(live, method="POST", path="/hooks/pfms", body=BODY + (b" " if not kwargs else b""),
                         now=NOW, **signed(BODY, nonce, **kwargs))
        assert bad.value.reason == NOT_AUTHENTICATED
    assert db.scalar(sa.select(sa.func.count()).select_from(models.IntegrationWebhookEvent)) == 0
    ConnectorService(db, UP).transition(live, ConnectorStatus.CONFIGURED, reason="paused")
    with pytest.raises(WebhookRejected) as paused:
        hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n3"))
    assert paused.value.reason == NOT_AUTHENTICATED


# --- 8. one conflicting event does not sink the batch --------------------------------------------------------------
def test_a_conflicting_event_in_a_signed_batch_is_quarantined_and_the_rest_is_stored(world, live, hook):
    db = world["db"]
    hook.receive(live, method="POST", path="/hooks/pfms", body=BODY, now=NOW, **signed(BODY, "n1"))
    poison = json.loads(BODY)["events"][0] | {"amount_paise": 99999}
    good = {"external_event_id": "W-2", "event_type": "payment_success", "claim_number": "CLM-SYN-1",
            "transaction_reference": "UTR-W2", "amount_paise": 30000, "occurred_at": "2026-04-12T10:00:00+05:30"}
    body = json.dumps({"events": [poison, good]}).encode()
    result = hook.receive(live, method="POST", path="/hooks/pfms", body=body, now=NOW, **signed(body, "n2"))
    assert (result.created, result.rejected) == (1, 1) and result.webhook_event.status == "processed"
    assert db.scalar(sa.select(sa.func.count()).select_from(models.PaymentEventLedger)) == 2
    [dead] = DeadLetterQueue(db, UP, world["box"]).list_open()
    assert dead.reason_code == "ledger_conflict" and dead.item_key == "W-1"
    # the sender's retry of the same batch is a replay, not an endless poison loop
    with pytest.raises(WebhookRejected, match="already received"):
        hook.receive(live, method="POST", path="/hooks/pfms", body=body, now=NOW, **signed(body, "n2"))


