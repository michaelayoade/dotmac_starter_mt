"""What a received message must say, and who states that they emit it."""

from __future__ import annotations

from dotmac_connector_meta_social import plugin as meta
from dotmac_connector_whatsapp import plugin as whatsapp
from dotmac_inbox.integrator import RECEIVE_SCHEMA, receive_contract
from jsonschema import Draft202012Validator

_EVENT = {
    "provider": "p",
    "provider_account_scope": "account-1",
    "provider_event_id": "event-1",
    "channel": "whatsapp",
}


def test_both_connectors_claim_the_published_schema() -> None:
    digest = receive_contract("example").contract_digest
    for manifest in (whatsapp.MANIFEST, meta.MANIFEST):
        (claim,) = [
            c.claims_contract_digest
            for c in manifest.capabilities
            if c.capability_id == "messaging.receive.v1"
        ]
        assert claim == digest


def test_a_message_without_a_sender_does_not_fit_and_is_kept() -> None:
    fits = Draft202012Validator(RECEIVE_SCHEMA).is_valid
    assert fits(_EVENT)
    assert not fits({**_EVENT, "message": {"body": "hello"}})
    assert receive_contract("example").keep_rejected
