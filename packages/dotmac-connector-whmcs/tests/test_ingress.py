from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import replace
from pathlib import Path
from secrets import token_hex

import pytest
from dotmac_connector_whmcs import PLUGIN
from dotmac_connector_whmcs.plugin import CAPABILITY_ID, SIGNING_SECRET
from dotmac_integration.capability_registry import CapabilityContract, CapabilityOwner
from dotmac_integration.spi import IngressRequest

SECRET = token_hex(16)
DELIVERY_ID = "whmcs-module-outcome-1"
BODY = (
    b'{"client_id":11,"service_id":12,"product_id":13,'
    b'"outcome":"succeeded","occurred_at":"2026-12-15T09:00:00+01:00"}'
)


def _request(body: bytes = BODY) -> IngressRequest:
    signed = DELIVERY_ID.encode() + b"." + body
    digest = hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()
    return IngressRequest(
        raw_body=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Dotmac-Delivery": DELIVERY_ID,
            "X-Dotmac-Signature": f"sha256={digest}",
        },
    )


def test_verified_outcome_preserves_identity_and_normalizes_time() -> None:
    handler = PLUGIN.ingress_handler_for(CAPABILITY_ID)
    request = _request()

    assert handler.verify(request, config={}, secrets={SIGNING_SECRET: SECRET})
    for _ in range(2):
        (event,), acknowledgement = handler.normalize(request, config={})
        assert event.provider_event_id == DELIVERY_ID
        assert event.event_type == CAPABILITY_ID
        assert event.payload == {
            "client_id": 11,
            "service_id": 12,
            "product_id": 13,
            "outcome": "succeeded",
            "occurred_at": "2026-12-15T08:00:00.000000+00:00",
        }
        assert acknowledgement is not None


def test_signature_covers_exact_body_and_delivery_identity() -> None:
    handler = PLUGIN.ingress_handler_for(CAPABILITY_ID)
    request = _request()
    secrets = {SIGNING_SECRET: SECRET}

    assert not handler.verify(request, config={}, secrets={})
    assert not handler.verify(
        replace(request, raw_body=BODY + b" "), config={}, secrets=secrets
    )
    headers = dict(request.headers)
    headers["X-Dotmac-Delivery"] = "different-delivery"
    assert not handler.verify(
        replace(request, headers=headers), config={}, secrets=secrets
    )


def test_signed_payload_with_unknown_fields_is_refused() -> None:
    handler = PLUGIN.ingress_handler_for(CAPABILITY_ID)
    request = _request(BODY[:-1] + b',"extra":true}')

    assert handler.verify(request, config={}, secrets={SIGNING_SECRET: SECRET})
    with pytest.raises(ValueError, match="Invalid WHMCS provisioning observation"):
        handler.normalize(request, config={})


def test_connector_claims_the_starter_observation_contract() -> None:
    path = (
        Path(__file__).resolve().parents[3]
        / "docs/contracts/whmcs-provisioning-observation-v1.json"
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    owner = CapabilityOwner(**document.pop("owner"))
    contract = CapabilityContract(owner=owner, **document)
    (declaration,) = PLUGIN.manifest.capabilities

    assert declaration.capability_id == contract.capability_id
    assert declaration.claims_contract_digest == contract.contract_digest
