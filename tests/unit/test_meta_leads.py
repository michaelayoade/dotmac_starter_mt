"""Leads of a page's forms, read in the shared shape. Made-up answers only."""

from __future__ import annotations

import json

import httpx
import pytest
from dotmac_connector_meta_social import PLUGIN
from dotmac_connector_meta_social.leads import MetaLeadReads
from dotmac_integration.reads import ReadRefused

CONFIG = {
    "graph_api_version": "v21.0",
    "auth_mode": "individual",
    "timeout_seconds": 5,
    "facebook_page_id": "100",
}
SECRETS = {"facebook_page_access_token": "made-up"}
LEAD = {
    "id": "9001",
    "created_time": "2026-03-02T10:00:00+0000",
    "ad_id": "77",
    "field_data": [
        {"name": "full_name", "values": ["Ada Example"]},
        {"name": "email", "values": ["ada@example.com"]},
    ],
    "custom_disclaimer_responses": [{"checkbox_key": "news", "is_checked": True}],
}


def _reads(handler) -> MetaLeadReads:
    held = PLUGIN.poll_handler_for("leads.receive.v1")
    return MetaLeadReads(held.host, held.opened, httpx.MockTransport(handler))


def test_a_lead_comes_with_its_advert_and_no_consent_without_words() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if request.url.path.endswith("/leadgen_forms"):
            return httpx.Response(200, json={"data": [{"id": "55", "name": "Ask"}]})
        return httpx.Response(200, json={"data": [LEAD]})

    found = _reads(answer).poll_job("leads", None, config=CONFIG, secrets=SECRETS)
    [event] = found.events
    assert event.provider_event_id == "9001"
    assert event.payload["advert_id"] == "77"
    assert event.payload["person"] == {
        "name": "Ada Example",
        "email": "ada@example.com",
        "phone": "",
    }
    [consent] = event.payload["consents"]  # type: ignore[misc]
    assert consent["given"] is True and consent["text"] == ""
    assert json.loads(found.next_cursor or "")["since"] > 0


def test_a_refusal_says_nothing_meta_said() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"message": "ada@example.com"}})

    with pytest.raises(ReadRefused) as refused:
        _reads(answer).poll_job("leads", None, config=CONFIG, secrets=SECRETS)
    assert str(refused.value) == "access_refused"


def test_advert_figures_come_with_what_they_belong_to() -> None:
    row = {
        "campaign_id": "1",
        "campaign_name": "Rains",
        "adset_id": "2",
        "ad_id": "3",
        "date_start": "2026-03-02",
        "impressions": "10",
        "spend": "2.50",
        "account_currency": "USD",
    }

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path.endswith("/act_42/insights")
        return httpx.Response(200, json={"data": [row]})

    held = PLUGIN.poll_handler_for("adverts.read.v1")
    reads = type(held)(held.host, held.opened, httpx.MockTransport(answer))
    config = {**CONFIG, "ad_account_id": "42"}
    secrets = {"meta_oauth_access_token": "made-up"}
    found = reads.poll_job("adverts", None, config=config, secrets=secrets)
    *entities, day = found.events
    assert [e.payload["level"] for e in entities] == ["campaign", "set", "advert"]
    assert entities[2].payload["parent_ref"] == "2"
    assert day.payload["seen"] == 10 and day.payload["clicks"] is None


def test_one_refused_form_keeps_its_mark_and_stops_no_other() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/leadgen_forms"):
            forms = [{"id": "55", "name": "Ask"}, {"id": "56", "name": "Shut"}]
            return httpx.Response(200, json={"data": forms})
        if "/56/" in request.url.path:
            return httpx.Response(403, json={})
        return httpx.Response(200, json={"data": [LEAD]})

    before = json.dumps({"since": 1_000_000})
    found = _reads(answer).poll_job("leads", before, config=CONFIG, secrets=SECRETS)
    mark = json.loads(found.next_cursor or "")
    assert len(found.events) == 1
    assert found.unread == ("form_56_unread",)
    assert mark["behind"] == {"56": 1_000_000}
    assert mark["since"] > 1_000_000


def test_a_lead_of_metas_testing_tool_is_marked_a_test() -> None:
    made = {
        **LEAD,
        "field_data": [{"name": "email", "values": ["<test lead: dummy data>"]}],
    }

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/leadgen_forms"):
            return httpx.Response(200, json={"data": [{"id": "55", "name": "Ask"}]})
        return httpx.Response(200, json={"data": [made]})

    [event] = (
        _reads(answer).poll_job("leads", None, config=CONFIG, secrets=SECRETS).events
    )
    assert event.payload["test"] is True


def test_one_odd_lead_is_put_aside_and_the_rest_are_read() -> None:
    odd = {**LEAD, "id": "9002", "created_time": "yesterday"}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/leadgen_forms"):
            return httpx.Response(200, json={"data": [{"id": "55", "name": "Ask"}]})
        return httpx.Response(200, json={"data": [odd, LEAD]})

    found = _reads(answer).poll_job("leads", None, config=CONFIG, secrets=SECRETS)
    assert [event.provider_event_id for event in found.events] == ["9001"]
    assert found.unread == ("lead_9002_unread",)
