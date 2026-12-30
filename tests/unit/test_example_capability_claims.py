"""Every connector claims exactly what the example company publishes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_connector_flutterwave import PLUGIN as FLUTTERWAVE
from dotmac_connector_google.ads import ADS_MANIFEST
from dotmac_connector_linkedin.plugin import PLUGIN as LINKEDIN
from dotmac_connector_meta_social import PLUGIN as META
from dotmac_connector_mono.identity import IDENTITY_PLUGIN
from dotmac_connector_paystack.checkout import CHECKOUT_PLUGIN
from dotmac_connector_paystack.lookup import LOOKUP_PLUGIN
from dotmac_connector_remita.lookup import LOOKUP_PLUGIN as REMITA
from dotmac_connector_smtp.bounces import PLUGIN as BOUNCES
from dotmac_connector_smtp.plugin import PLUGIN as SMTP
from dotmac_connector_smtp.zeptomail import PLUGIN as MAIL_REPORTS
from dotmac_connector_whatsapp import PLUGIN as WHATSAPP
from dotmac_integration.capability_registry import CapabilityPayloadRejected

from app.example.capabilities import contracts

PUBLISHED = {contract.capability_id: contract for contract in contracts()}


@pytest.mark.parametrize(
    "plugin",
    [
        SMTP,
        WHATSAPP,
        META,
        LOOKUP_PLUGIN,
        IDENTITY_PLUGIN,
        CHECKOUT_PLUGIN,
        FLUTTERWAVE,
        REMITA,
        BOUNCES,
        MAIL_REPORTS,
        LINKEDIN,
        SimpleNamespace(manifest=ADS_MANIFEST),
    ],
)
def test_the_claim_is_the_published_digest(plugin) -> None:
    served = [
        item for item in plugin.manifest.capabilities if item.capability_id in PUBLISHED
    ]
    assert served
    for item in served:
        assert (
            item.claims_contract_digest == PUBLISHED[item.capability_id].contract_digest
        )


@pytest.mark.parametrize(
    ("capability_id", "payload"),
    [
        ("messaging.send.v1", {"action": "send_text", "params": {"recipient": "1"}}),
        ("messaging.send.v1", {"action": "made_up", "params": {}}),
        ("messaging.send.v1", {"action": "send_text"}),
        ("bank.account.check.v1", {"number": "0000000001"}),
        ("bank.list.v1", {"extra": "x"}),
        ("identity.check.v1", {}),
    ],
)
def test_a_wrongly_formed_request_is_refused(capability_id, payload) -> None:
    with pytest.raises(CapabilityPayloadRejected):
        PUBLISHED[capability_id].require_command(payload)


def test_a_well_formed_chat_message_is_accepted() -> None:
    PUBLISHED["messaging.send.v1"].require_command(
        {"action": "send_text", "params": {"recipient": "1", "body": "made up"}}
    )
