"""Google Ads leads and a profile's numbers. Made-up bodies only."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest
from dotmac_connector_google import ADS, BUSINESS
from dotmac_connector_google.business import GoogleBusinessReads
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.spi import IngressRequest

LEAD = {
    "lead_id": "made-up",
    "google_key": "held",
    "creative_id": 7,
    "user_column_data": [{"column_id": "EMAIL", "string_value": "ada@example.com"}],
}


def test_both_conform() -> None:
    assert_plugin_conforms(ADS)
    assert_plugin_conforms(BUSINESS)


def test_a_lead_needs_the_key_and_does_not_carry_it_on() -> None:
    calls = ADS.ingress_handler_for("leads.receive.v1")
    request = IngressRequest(raw_body=json.dumps(LEAD).encode())
    assert calls.verify(request, config={}, secrets={"google_key": "held"})
    assert not calls.verify(request, config={}, secrets={"google_key": "other"})
    (event,), _ = calls.normalize(request, config={})
    assert event.payload["advert_id"] == "7" and "google_key" not in event.payload


def test_a_profile_brings_numbers_and_no_person() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "made-up"})
        series = {
            "dailyMetric": "CALL_CLICKS",
            "timeSeries": {
                "datedValues": [
                    {"date": {"year": 2026, "month": 3, "day": 2}, "value": "4"}
                ]
            },
        }
        return httpx.Response(
            200,
            json={"multiDailyMetricTimeSeries": [{"dailyMetricTimeSeries": [series]}]},
        )

    secrets = dict.fromkeys(("client_id", "client_secret", "refresh_token"), "x")
    found = GoogleBusinessReads(httpx.MockTransport(answer)).poll_job(
        "adverts", None, config={"location_id": "5"}, secrets=secrets
    )
    _, day = found.events
    assert day.payload["other"] == {"calls": 4}
    assert day.payload["seen"] is None


def test_an_answer_that_is_not_the_one_asked_for_fails() -> None:
    from dotmac_integration.reads import ReadRefused

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "made-up"})
        return httpx.Response(200, json={"elsewhere": []})

    secrets = dict.fromkeys(("client_id", "client_secret", "refresh_token"), "x")
    reads = GoogleBusinessReads(httpx.MockTransport(answer))
    for job in ("adverts", "reviews"):
        with pytest.raises(ReadRefused):
            reads.poll_job(
                job,
                None,
                config={"location_id": "5", "account_id": "6"},
                secrets=secrets,
            )


def test_one_review_without_a_rating_is_put_aside() -> None:
    changed = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
    rows = [
        {"reviewId": "odd", "updateTime": changed},
        {"reviewId": "fine", "updateTime": changed, "starRating": "FIVE"},
    ]

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "made-up"})
        return httpx.Response(200, json={"reviews": rows})

    secrets = dict.fromkeys(("client_id", "client_secret", "refresh_token"), "x")
    found = GoogleBusinessReads(httpx.MockTransport(answer)).poll_job(
        "reviews",
        None,
        config={"location_id": "5", "account_id": "6"},
        secrets=secrets,
    )
    assert len(found.events) == 1
    assert found.unread == ("review_odd_unread",)
