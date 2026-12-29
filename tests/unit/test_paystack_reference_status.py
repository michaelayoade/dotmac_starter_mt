"""What Paystack says of one reference, asked by the connection that started
it: the mode, the day and the reference come back, nothing of the payer."""

from __future__ import annotations

import uuid

import httpx
import pytest
from dotmac_connector_paystack import checkout
from dotmac_integration.spi import QueryRequest, QueryStatus


def _query(mode: str, key: str, response: httpx.Response):
    handler = checkout.PaystackStatusHandler(httpx.MockTransport(lambda r: response))
    return handler.query(
        QueryRequest(
            installation_id=uuid.uuid4(),
            capability_id=checkout.REFERENCE_STATUS,
            payload={"number": "a1"},
            config={"mode": mode},
            secrets={checkout.API_SECRET_KEY: key},
        )
    )


def _found(domain: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "status": True,
            "data": {
                "status": "success",
                "reference": "a1",
                "amount": 15_000,
                "currency": "NGN",
                "domain": domain,
                "paid_at": "2026-08-20T10:00:00.000Z",
                "customer": {"email": "someone@example.test"},
            },
        },
    )


@pytest.mark.parametrize("domain,live", [("live", True), ("test", False)])
def test_the_answer_says_live_or_test(domain: str, live: bool) -> None:
    result = _query("live", "sk_live_made_up", _found(domain))
    assert result.status is QueryStatus.SUCCEEDED
    assert result.observation is not None
    assert result.observation["live"] is live
    assert result.observation["state"] == "paid"
    assert result.observation["paid_on"] == "2026-08-20"
    assert "customer" not in result.observation


def test_a_test_key_never_answers_for_a_live_connection() -> None:
    result = _query("live", "sk_test_made_up", _found("test"))
    assert result.status is QueryStatus.UNAUTHORIZED_PROVIDER_SESSION


def test_an_unknown_reference_is_not_found() -> None:
    response = httpx.Response(
        400, json={"status": False, "message": "Transaction reference not found"}
    )
    assert _query("test", "sk_test_made_up", response).status is QueryStatus.NOT_FOUND


def test_a_dispute_that_ended_is_told_with_how_it_ended() -> None:
    from tests.unit.test_paystack_connector import _normalize

    event = _normalize(
        {
            "event": "charge.dispute.resolve",
            "data": {
                "id": 9,
                "status": "resolved",
                "resolution": "merchant-accepted",
                "transaction": {"reference": "a1", "amount": 100, "currency": "NGN"},
            },
        }
    )
    assert event.payload["observation_kind"] == "dispute_ended"
    assert event.payload["provider_status"] == "merchant-accepted"
