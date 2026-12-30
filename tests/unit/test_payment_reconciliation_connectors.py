from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime

import httpx
from dotmac_connector_flutterwave.plugin import (
    API_CLIENT_ID,
    API_CLIENT_SECRET,
    FlutterwaveConnector,
)
from dotmac_connector_flutterwave.plugin import (
    CAPABILITY_ID as FLUTTERWAVE_CAPABILITY,
)
from dotmac_connector_paystack.plugin import (
    API_SECRET_KEY,
    PaystackConnector,
)
from dotmac_connector_paystack.plugin import (
    CAPABILITY_ID as PAYSTACK_CAPABILITY,
)
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.spi import ConnectorMode


def test_paystack_adds_poll_without_invalidating_the_published_manifest() -> None:
    plugin = PaystackConnector(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"data": [], "meta": {}})
        )
    )
    assert plugin.manifest.version == "0.1.0a4"
    # a4, and every published version retained. The outbound slice changed
    # the manifest of the already-tagged a2, so a2 is preserved rather than
    # redefined — `docs/inventories/released-manifest-digests.json` holds the
    # digest each tag published and the sweep fails if either moves.
    assert tuple(item.version for item in plugin.historical_manifests) == (
        "0.1.0a1",
        "0.1.0a2",
        "0.1.0a3",
    )
    assert plugin.historical_manifests[0].capabilities[0].config_schema == {
        "type": "object",
        "additionalProperties": False,
    }
    assert plugin.modes == frozenset(
        {
            ConnectorMode.INGRESS,
            ConnectorMode.POLL,
            ConnectorMode.DELIVERY,
            ConnectorMode.REQUEST,
        }
    )
    assert plugin.manifest.egress is not None
    assert plugin.manifest.egress.hosts == ("api.paystack.co",)
    assert_plugin_conforms(plugin)


def test_paystack_reconciliation_pages_transactions_with_exact_subunits() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": [
                    {
                        "id": 4099260516,
                        "status": "success",
                        "reference": "merchant-ref-1",
                        "amount": 40333,
                        "fees": 333,
                        "currency": "NGN",
                        "paid_at": "2026-08-20T10:00:00.000Z",
                        "created_at": "2026-08-20T09:59:00.000Z",
                    }
                ],
                "meta": {"page": 1, "pageCount": 2},
            },
        )

    plugin = PaystackConnector(transport=httpx.MockTransport(respond))
    events, cursor = plugin.poll_handler_for(PAYSTACK_CAPABILITY).poll(
        None,
        config={"reconcile_from": "2026-08-20T00:00:00Z", "page_size": 50},
        secrets={API_SECRET_KEY: "held-api-secret"},
    )
    request = seen[0]
    assert request.url == httpx.URL(
        "https://api.paystack.co/transaction?perPage=50&page=1&from=2026-08-20T00%3A00%3A00Z"
    )
    assert request.headers["authorization"] == "Bearer held-api-secret"
    assert events[0].payload["amount"] == {"amount": "403.33", "currency": "NGN"}
    assert events[0].payload["arrival_mode"] == "poll"
    assert json.loads(cursor or "{}")["page"] == 2


def test_flutterwave_adds_v4_poll_without_a_v3_fallback() -> None:
    plugin = FlutterwaveConnector(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"access_token": "short-lived"}
                if request.url.host == "idp.flutterwave.com"
                else {"data": [], "meta": {}},
            )
        )
    )
    assert plugin.manifest.version == "0.1.0a3"
    # The a1 ingress-only shape stays first in the window; the published a2
    # ingress+poll shape joined it when the outbound capabilities landed, so an
    # installation pinned to either digest still resolves.
    assert plugin.historical_manifests[0].version == "0.1.0a1"
    assert plugin.historical_manifests[0].capabilities[0].config_schema == {
        "type": "object",
        "additionalProperties": False,
    }
    assert {ConnectorMode.INGRESS, ConnectorMode.POLL} <= plugin.modes
    assert plugin.manifest.egress is not None
    assert plugin.manifest.egress.hosts == (
        "developersandbox-api.flutterwave.com",
        "f4bexperience.flutterwave.com",
        "idp.flutterwave.com",
    )
    assert_plugin_conforms(plugin)


def test_flutterwave_v4_reconciliation_uses_oauth_and_list_charges() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "idp.flutterwave.com":
            return httpx.Response(200, json={"access_token": "short-lived-token"})
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "chg_1",
                        "status": "succeeded",
                        "reference": "merchant-ref-1",
                        "amount": 2500.25,
                        "currency": "KES",
                        "created_datetime": "2026-08-21T10:00:00Z",
                    }
                ],
                "meta": {"page": 1, "total_pages": 1},
            },
        )

    plugin = FlutterwaveConnector(transport=httpx.MockTransport(respond))
    events, cursor = plugin.poll_handler_for(FLUTTERWAVE_CAPABILITY).poll(
        None,
        config={
            "environment": "live",
            "reconcile_from": "2026-08-21T00:00:00Z",
            "page_size": 20,
        },
        secrets={API_CLIENT_ID: "held-client-id", API_CLIENT_SECRET: "held-secret"},
    )
    token_request, charges_request = seen
    assert token_request.url.host == "idp.flutterwave.com"
    assert b"grant_type=client_credentials" in token_request.content
    assert charges_request.url.host == "f4bexperience.flutterwave.com"
    assert charges_request.url.path == "/charges"
    assert charges_request.headers["authorization"] == "Bearer short-lived-token"
    assert events[0].payload["amount"] == {"amount": "2500.25", "currency": "KES"}
    assert events[0].payload["arrival_mode"] == "poll"
    assert cursor is not None


# -- where the list is read from (D-1389) ------------------------------------


@dataclass
class _Clock:
    at: datetime

    def __call__(self) -> datetime:
        return self.at


def _reader(pages: int, seen: list[httpx.Request], clock: _Clock) -> object:
    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"status": True, "data": [], "meta": {"pageCount": pages}}
        )

    handler = PaystackConnector(
        transport=httpx.MockTransport(respond)
    ).poll_handler_for(PAYSTACK_CAPABILITY)
    return replace(handler, now=clock)


def _read(handler, cursor: str | None, **config: object):
    return handler.poll_job(
        "transactions",
        cursor,
        config=config,
        secrets={API_SECRET_KEY: "held-api-secret"},
    )


def test_a_first_read_without_a_date_begins_one_hour_back() -> None:
    seen: list[httpx.Request] = []
    handler = _reader(1, seen, _Clock(datetime(2026, 8, 20, 12, tzinfo=UTC)))
    _read(handler, None)
    assert seen[0].url.params["from"] == "2026-08-20T11:00:00Z"


def test_the_next_round_asks_again_from_three_days_before_the_last_began() -> None:
    # a payment made before a read and paid after it is still seen
    seen: list[httpx.Request] = []
    clock = _Clock(datetime(2026, 8, 20, 12, tzinfo=UTC))
    handler = _reader(1, seen, clock)
    first = _read(handler, None, reconcile_from="2026-08-01T00:00:00Z")
    _read(handler, first.next_cursor, reconcile_from="2026-08-01T00:00:00Z")
    assert seen[1].url.params["from"] == "2026-08-17T12:00:00Z"
    assert first.has_more is False


def test_a_round_never_goes_back_before_where_it_is_read_from() -> None:
    seen: list[httpx.Request] = []
    handler = _reader(1, seen, _Clock(datetime(2026, 8, 20, 12, tzinfo=UTC)))
    first = _read(handler, None, reconcile_from="2026-08-19T00:00:00Z")
    _read(handler, first.next_cursor, reconcile_from="2026-08-19T00:00:00Z")
    assert seen[1].url.params["from"] == "2026-08-19T00:00:00Z"


def test_three_pages_are_one_round_that_began_with_page_one() -> None:
    seen: list[httpx.Request] = []
    clock = _Clock(datetime(2026, 8, 20, 12, tzinfo=UTC))
    handler = _reader(3, seen, clock)
    place = None
    more = []
    for day in (20, 24, 28, 29):
        clock.at = datetime(2026, 8, day, 12, tzinfo=UTC)
        page = _read(handler, place, reconcile_from="2026-08-01T00:00:00Z")
        place = page.next_cursor
        more.append(page.has_more)
    assert [r.url.params["page"] for r in seen] == ["1", "2", "3", "1"]
    assert more == [True, True, False, True]
    # three days before page 1 of the first round was asked, not its last page
    assert seen[3].url.params["from"] == "2026-08-17T12:00:00Z"


def test_another_date_entered_later_begins_again_at_page_one() -> None:
    seen: list[httpx.Request] = []
    handler = _reader(3, seen, _Clock(datetime(2026, 8, 20, 12, tzinfo=UTC)))
    first = _read(handler, None, reconcile_from="2026-08-10T00:00:00Z")
    _read(handler, first.next_cursor, reconcile_from="2026-08-05T00:00:00Z")
    assert seen[1].url.params["page"] == "1"
    assert seen[1].url.params["from"] == "2026-08-05T00:00:00Z"


def test_a_date_taken_away_later_keeps_the_place() -> None:
    seen: list[httpx.Request] = []
    handler = _reader(3, seen, _Clock(datetime(2026, 8, 20, 12, tzinfo=UTC)))
    first = _read(handler, None, reconcile_from="2026-08-10T00:00:00Z")
    _read(handler, first.next_cursor)
    assert seen[1].url.params["page"] == "2"
    assert seen[1].url.params["from"] == "2026-08-10T00:00:00Z"


def test_an_old_place_is_begun_again_and_not_refused() -> None:
    seen: list[httpx.Request] = []
    handler = _reader(3, seen, _Clock(datetime(2026, 8, 20, 12, tzinfo=UTC)))
    old = json.dumps({"page": 2, "from": "2026-08-12T00:00:00Z"})
    _read(handler, old, reconcile_from="2026-08-10T00:00:00Z")
    assert seen[0].url.params["page"] == "1"


def test_records_per_run_is_held_within_what_the_provider_takes() -> None:
    seen: list[httpx.Request] = []
    handler = _reader(1, seen, _Clock(datetime(2026, 8, 20, 12, tzinfo=UTC)))
    _read(handler, None, _page_size=500)
    assert seen[0].url.params["perPage"] == "100"


def test_paystack_is_asked_about_a_reference_with_the_same_key() -> None:
    plugin = PaystackConnector(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))
    )
    assert "payments.reference.status.v1" in plugin.manifest.capability_ids
    assert plugin.request_handler_for("payments.reference.status.v1") is not None
    # the published a3 is offered no such question
    assert (
        "payments.reference.status.v1"
        not in plugin.historical_manifests[-1].capability_ids
    )
