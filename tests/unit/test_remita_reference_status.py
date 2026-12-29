"""What Remita says of one reference, in the shared words. Not run."""

from __future__ import annotations

import uuid

import httpx
import pytest
from dotmac_connector_remita import lookup
from dotmac_integration.spi import QueryRequest, QueryStatus


@pytest.mark.parametrize("code,state", [("00", "paid"), ("021", "")])
def test_only_the_paid_code_is_read_as_paid(code: str, state: str) -> None:
    said = {"status": code, "amount": "15.00", "paymentDate": "2026-08-20 10:30:00"}
    handler = lookup.RemitaLookupHandler(
        httpx.MockTransport(lambda request: httpx.Response(200, json=said))
    )
    result = handler.query(
        QueryRequest(
            installation_id=uuid.uuid4(),
            capability_id=lookup.REFERENCE_STATUS,
            payload={"number": "310007769676"},
            config={"merchant_id": "example", "environment": "live"},
            secrets={lookup.API_KEY: "made-up"},
        )
    )
    assert result.status is QueryStatus.SUCCEEDED and result.observation is not None
    assert result.observation["state"] == state
    assert result.observation["live"] is True
    assert result.observation["paid_on"] == "2026-08-20"
