from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

import httpx
import pytest
from dotmac_connector_mono import MANIFEST, __version__
from dotmac_connector_mono.plugin import (
    API_SECRET_KEY,
    CAPABILITY_ID,
    MonoPlugin,
    MonoPollHandler,
    MonoProtocolError,
    MonoRequestError,
)
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.spi import ConnectorMode, PollHandler


def _config(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "account_id": "acc_123",
        "currency": "NGN",
        "page_size": 100,
        "start_date": "01-08-2026",
    }
    value.update(overrides)
    return value


def _response(*, next_url: str | None = None) -> dict[str, object]:
    return {
        "status": "successful",
        "data": [
            {
                "id": "txn_1",
                "narration": "NIP TRANSFER",
                "amount": 125050,
                "type": "credit",
                "balance": 900000,
                "date": "2026-08-20T10:30:00.000Z",
                "category": "transfer",
            },
            {
                "id": "txn_2",
                "narration": "CARD PAYMENT",
                "amount": 5000,
                "type": "debit",
                "balance": None,
                "date": "2026-08-20T11:30:00.000Z",
                "category": "card",
            },
        ],
        "meta": {"page": 1, "total": 2, "next": next_url},
    }


def _plugin(handler) -> MonoPlugin:
    return MonoPlugin(transport=httpx.MockTransport(handler))


def _poll(plugin: MonoPlugin) -> PollHandler:
    return plugin.poll_handler_for(CAPABILITY_ID)


def test_manifest_is_a_poll_only_exact_host_contract() -> None:
    plugin = _plugin(lambda request: httpx.Response(200, json={"data": {}}))
    assert MANIFEST.connector_key == "mono"
    assert MANIFEST.version == __version__ == "0.1.0a1"
    assert MANIFEST.capability_ids == {CAPABILITY_ID}
    assert plugin.modes == frozenset({ConnectorMode.POLL})
    assert tuple(binding.name for binding in MANIFEST.secret_bindings or ()) == (
        API_SECRET_KEY,
    )
    assert MANIFEST.egress is not None
    assert MANIFEST.egress.hosts == ("api.withmono.com",)
    assert_plugin_conforms(plugin)


def test_first_poll_uses_the_official_v2_endpoint_and_declared_material() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_response())

    plugin = _plugin(respond)
    events, cursor = _poll(plugin).poll(
        None,
        config=_config(),
        secrets={API_SECRET_KEY: "held-secret"},
    )

    assert len(seen) == 1
    request = seen[0]
    assert request.url.host == "api.withmono.com"
    assert request.url.path == "/v2/accounts/acc_123/transactions"
    assert request.url.params["limit"] == "100"
    assert request.url.params["paginate"] == "true"
    assert request.url.params["start"] == "01-08-2026"
    assert request.headers["mono-sec-key"] == "held-secret"
    assert [event.provider_event_id for event in events] == ["txn_1", "txn_2"]
    assert cursor is not None


def test_transactions_preserve_lowest_denomination_and_provider_direction() -> None:
    plugin = _plugin(lambda request: httpx.Response(200, json=_response()))
    events, _ = _poll(plugin).poll(
        None,
        config=_config(),
        secrets={API_SECRET_KEY: "held-secret"},
    )

    assert events[0].event_type == CAPABILITY_ID
    assert events[0].payload == {
        "capability_id": CAPABILITY_ID,
        "provider_account_id": "acc_123",
        "provider_transaction_id": "txn_1",
        "amount_minor": "125050",
        "currency": "NGN",
        "direction": "credit",
        "occurred_at": "2026-08-20T10:30:00.000Z",
        "narration": "NIP TRANSFER",
        "balance_minor": "900000",
        "category": "transfer",
        "arrival_mode": "poll",
    }
    assert events[1].payload["direction"] == "debit"
    assert "balance_minor" not in events[1].payload
    assert "amount" not in events[0].payload


def test_same_origin_pagination_is_normalized_before_it_becomes_a_cursor() -> None:
    next_url = (
        "https://api.withmono.com/v2/accounts/acc_123/transactions?page=2&limit=100"
    )
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json=_response(next_url=next_url if len(seen) == 1 else None),
        )

    plugin = _plugin(respond)
    _, cursor = _poll(plugin).poll(
        None,
        config=_config(),
        secrets={API_SECRET_KEY: "held-secret"},
    )
    assert cursor is not None
    state = json.loads(cursor)
    assert state["next"] == ("/v2/accounts/acc_123/transactions?page=2&limit=100")
    _poll(plugin).poll(
        cursor,
        config=_config(),
        secrets={API_SECRET_KEY: "held-secret"},
    )
    assert seen[1].url.host == "api.withmono.com"
    assert seen[1].url.path == "/v2/accounts/acc_123/transactions"
    assert seen[1].url.params["page"] == "2"


def test_off_origin_pagination_is_refused_before_a_secret_can_follow_it() -> None:
    plugin = _plugin(
        lambda request: httpx.Response(
            200,
            json=_response(next_url="https://attacker.invalid/collect?page=2"),
        )
    )

    with pytest.raises(MonoProtocolError, match="pagination origin"):
        _poll(plugin).poll(
            None,
            config=_config(),
            secrets={API_SECRET_KEY: "held-secret"},
        )


@pytest.mark.parametrize(
    "replacement",
    [
        {"amount": None},
        {"amount": -1},
        {"type": "incoming"},
        {"date": ""},
        {"id": ""},
    ],
)
def test_a_malformed_money_fact_refuses_the_whole_page(
    replacement: dict[str, object],
) -> None:
    payload = _response()
    data = cast(list[dict[str, object]], payload["data"])
    data[1].update(replacement)
    plugin = _plugin(lambda request: httpx.Response(200, json=payload))

    with pytest.raises(MonoProtocolError):
        _poll(plugin).poll(
            None,
            config=_config(),
            secrets={API_SECRET_KEY: "held-secret"},
        )


def test_provider_errors_do_not_render_response_or_secret_material() -> None:
    plugin = _plugin(
        lambda request: httpx.Response(
            401,
            text="held-secret provider-private-body",
        )
    )
    with pytest.raises(MonoRequestError) as caught:
        _poll(plugin).poll(
            None,
            config=_config(),
            secrets={API_SECRET_KEY: "held-secret"},
        )
    rendered = str(caught.value)
    assert "held-secret" not in rendered
    assert "provider-private-body" not in rendered


def test_connection_validation_is_live_but_material_free() -> None:
    healthy = _plugin(
        lambda request: httpx.Response(200, json={"data": {"id": "acc_123"}})
    )
    assert (
        healthy.validate_connection(
            config=_config(),
            secrets={API_SECRET_KEY: "held-secret"},
        )
        == ()
    )

    denied = _plugin(lambda request: httpx.Response(401, json={"message": "no"}))
    diagnostics = denied.validate_connection(
        config=_config(),
        secrets={API_SECRET_KEY: "held-secret"},
    )
    assert tuple(item.code for item in diagnostics) == ("authentication_rejected",)
    assert "held-secret" not in repr(diagnostics)


def _bank(lines: list[dict[str, object]], seen: list[str]) -> httpx.MockTransport:
    """A bank that answers with the lines from the asked day on."""

    def respond(request: httpx.Request) -> httpx.Response:
        start = request.url.params["start"]
        seen.append(start)
        first = datetime.strptime(start, "%d-%m-%Y").date()
        data = [
            x for x in lines if datetime.fromisoformat(str(x["date"])).date() >= first
        ]
        return httpx.Response(200, json={"data": data, "meta": {"next": None}})

    return httpx.MockTransport(respond)


def _line(ident: str, when: str) -> dict[str, object]:
    return {"id": ident, "amount": 5000, "type": "credit", "date": when}


def _rounds(
    lines: list[dict[str, object]], seen: list[str], **config: object
) -> Callable[[str | None, int], tuple[list[str], str | None]]:
    def read(cursor: str | None, day: int) -> tuple[list[str], str | None]:
        began = datetime(2026, 12, day, 9, tzinfo=UTC)
        handler = MonoPollHandler(_bank(lines, seen), now=lambda: began)
        events, after = handler.poll(
            cursor, config=_config(**config), secrets={API_SECRET_KEY: "held-secret"}
        )
        assert all(event.restated for event in events)
        return [event.provider_event_id for event in events], after

    return read


def test_a_later_round_reads_a_line_delivered_after_a_newer_one() -> None:
    lines = [_line("new", "2026-12-27T08:00:00+00:00")]
    seen: list[str] = []
    read = _rounds(lines, seen)
    got, cursor = read(None, 27)
    assert got == ["new"]
    lines.append(_line("late", "2026-12-26T12:00:00.000Z"))
    got, cursor = read(cursor, 28)
    assert seen == ["01-08-2026", "24-12-2026"]
    assert sorted(got) == ["late", "new"]
    read(cursor, 29)
    assert seen[-1] == "25-12-2026"


def test_a_round_that_brought_nothing_does_not_move_the_start() -> None:
    seen: list[str] = []
    read = _rounds([], seen)
    _, cursor = read(None, 20)
    read(cursor, 21)
    assert seen == ["01-08-2026", "01-08-2026"]


def test_the_days_are_a_setting_and_an_old_place_counts_from_the_newest_line() -> None:
    old = json.dumps(
        {
            "account_id": "acc_123",
            "next": None,
            "watermark": "2026-12-20T10:00:00+00:00",
        }
    )
    seen: list[str] = []
    _rounds([], seen, read_again_days=5)(old, 28)
    assert seen == ["15-12-2026"]
    _rounds([], seen)(old, 28)
    assert seen[-1] == "17-12-2026"


def test_the_newest_line_is_found_by_time_not_by_text() -> None:
    lines = [
        _line("text_first", "2026-12-20T23:00:00-05:00"),
        _line("text_last", "2026-12-21T01:00:00+00:00"),
    ]
    _, cursor = _rounds(lines, [])(None, 28)
    assert cursor is not None
    held = json.loads(cursor)["watermark"]
    assert datetime.fromisoformat(held) == datetime(2026, 12, 21, 4, tzinfo=UTC)
