"""The exchange rate connector reads the published shape and nothing else."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
from dotmac_connector_currency_api.plugin import HOSTS, PLUGIN, RatesClient

_BODY = b'{"date": "2026-01-02", "usd": {"eur": 0.1, "bad": -1, "x-y": 2, "z": 0}}'


def test_rates_are_read_as_written() -> None:
    client = RatesClient(
        httpx.MockTransport(lambda _: httpx.Response(200, content=_BODY))
    )
    assert client.rates("usd") == (date(2026, 1, 2), {"EUR": Decimal("0.1")})


def test_the_second_host_is_asked_when_the_first_fails() -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if len(asked) == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=_BODY)

    assert RatesClient(httpx.MockTransport(answer)).rates("USD") is not None
    assert asked == [host for host, _ in HOSTS]


def test_anything_else_is_no_answer_and_no_code_is_no_call() -> None:
    client = RatesClient(
        httpx.MockTransport(lambda _: httpx.Response(200, content=b"[]"))
    )
    assert client.rates("USD") is None
    assert client.rates("../x") is None


def test_only_the_two_fixed_hosts_are_reached() -> None:
    assert set(PLUGIN.manifest.egress.hosts) == {host for host, _ in HOSTS}
