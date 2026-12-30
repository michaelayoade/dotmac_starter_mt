"""A typed address is checked before it is connected to (D-1872, D-1882).

No name is looked up and nothing is sent: the lookup is a stand-in, and each
connector's case replaces the check with one that records what was asked and
refuses.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_integration import connections, typed_connection
from dotmac_integration.spi import (
    AddressNotFound,
    EgressDeclaration,
    NetworkTargetError,
    typed_address,
)


def _answers(*addresses: str) -> Callable[..., Any]:
    def resolve(host: str, port: int, type: int = 0) -> list[Any]:
        return [(None, None, None, "", (address, port)) for address in addresses]

    return resolve


def _nothing_of_ours(address: str) -> None:
    return None


def _typed(*addresses: str, **given: Any) -> str:
    given.setdefault("refuse_ours", _nothing_of_ours)
    return typed_address("host.example", 443, resolve=_answers(*addresses), **given)


def test_any_other_address_is_reached_and_is_the_one_returned() -> None:
    assert _typed("192.0.2.7") == "192.0.2.7"


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "::1", "169.254.169.254", "224.0.0.1", "::ffff:127.0.0.1"],
)
def test_what_is_never_an_endpoint_is_refused(address: str) -> None:
    with pytest.raises(NetworkTargetError):
        _typed(address)


def test_one_bad_answer_refuses_the_whole_name() -> None:
    with pytest.raises(NetworkTargetError):
        _typed("192.0.2.7", "127.0.0.1")


def test_one_of_the_apps_own_services_is_refused() -> None:
    def ours(address: str) -> None:
        assert address == "192.0.2.7"
        raise NetworkTargetError("this address is one of the app's own services")

    with pytest.raises(NetworkTargetError):
        _typed("::ffff:192.0.2.7", refuse_ours=ours)


def test_a_developers_own_machine_is_this_computer_only() -> None:
    assert _typed("127.0.0.1", this_computer=True) == "127.0.0.1"
    with pytest.raises(NetworkTargetError):
        _typed("192.0.2.7", this_computer=True)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int, bool]]:
    seen: list[tuple[str, int, bool]] = []

    def refuse(host: str, port: int, *, this_computer: bool = False) -> str:
        seen.append((host, port, this_computer))
        raise NetworkTargetError("refused")

    monkeypatch.setattr(typed_connection, "typed_address", refuse)
    return seen


def test_a_name_with_no_address_is_not_a_refusal() -> None:
    with pytest.raises(AddressNotFound):
        _typed()


@pytest.fixture
def unfound(monkeypatch: pytest.MonkeyPatch) -> None:
    def lost(host: str, port: int, *, this_computer: bool = False) -> str:
        raise AddressNotFound("the fleet endpoint name did not resolve")

    monkeypatch.setattr(typed_connection, "typed_address", lost)


def test_an_unfound_name_is_answered_as_unreachable(unfound: None) -> None:
    plugin = pytest.importorskip("dotmac_connector_oidc.plugin")

    client = plugin.SignInClient("https://id.example", "", "")
    with pytest.raises(plugin.SignInUnavailable, match="provider_unreachable"):
        client.get_json("https://id.example/keys")


def test_an_unfound_name_is_not_said_to_be_refused_by_the_pool(unfound: None) -> None:
    urllib3 = pytest.importorskip("urllib3")
    pool = typed_connection.pinned_pool(urllib3.PoolManager(retries=False))

    with pytest.raises(urllib3.exceptions.NewConnectionError) as raised:
        pool.request("GET", "https://store.example/")

    assert not typed_connection.was_refused(raised.value)


def test_the_sign_in_connector_asks(asked: list[tuple[str, int, bool]]) -> None:
    plugin = pytest.importorskip("dotmac_connector_oidc.plugin")

    client = plugin.SignInClient("https://id.example", "", "")
    with pytest.raises(plugin.SignInUnavailable, match=typed_connection.REFUSED):
        client.get_json("https://id.example/keys")

    assert asked == [("id.example", 443, False)]


def test_the_mail_connector_asks(asked: list[tuple[str, int, bool]]) -> None:
    plugin = pytest.importorskip("dotmac_connector_mailcow.plugin")
    config = {"server": "https://mail.example", "domain": "example.test"}

    server = plugin._Server(config, {plugin.API_KEY: "made-up"}, None)
    with pytest.raises(plugin.NotSent, match=typed_connection.REFUSED):
        server.box("a@example.test")

    assert asked == [("mail.example", 443, False)]


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("https://models.example/v1", ("models.example", 443, False)),
        ("http://localhost:11434/v1", ("localhost", 11434, True)),
        ("https://localhost/v1", ("localhost", 443, False)),
    ],
)
def test_the_model_connector_asks(
    asked: list[tuple[str, int, bool]],
    address: str,
    expected: tuple[str, int, bool],
) -> None:
    from dotmac_integration.spi import QueryRequest

    plugin = pytest.importorskip("dotmac_connector_model.plugin")
    handler = plugin.PLUGIN.request_handler_for(plugin.MODEL)
    with pytest.raises(typed_connection.AddressRefused):
        handler.query(
            QueryRequest(
                installation_id=uuid4(),
                capability_id=plugin.MODEL,
                payload={"check": True},
                config={"address": address, "model": "m", "monthly_usage_limit": 1},
                secrets={plugin.KEY: "made-up"},
            )
        )

    assert asked == [expected]


def test_the_error_connector_asks(asked: list[tuple[str, int, bool]]) -> None:
    from dotmac_integration.spi import QueryRequest

    plugin = pytest.importorskip("dotmac_connector_sentry.plugin")
    handler = plugin.PLUGIN.request_handler_for(plugin.ERRORS)
    with pytest.raises(typed_connection.AddressRefused):
        handler.query(
            QueryRequest(
                installation_id=uuid4(),
                capability_id=plugin.ERRORS,
                payload={},
                config={"address": "https://errors.example/1"},
                secrets={plugin.KEY: "made-up"},
            )
        )

    assert asked == [("errors.example", 443, False)]


def test_the_store_and_the_report_sender_use_a_pool_that_asks(
    asked: list[tuple[str, int, bool]],
) -> None:
    urllib3 = pytest.importorskip("urllib3")
    pool = typed_connection.pinned_pool(urllib3.PoolManager(retries=False))

    with pytest.raises(urllib3.exceptions.NewConnectionError):
        pool.request("GET", "https://store.example/")

    assert asked == [("store.example", 443, False)]


@pytest.mark.parametrize("key", ["s3", "oidc", "sentry", "mailcow", "model"])
def test_the_manifest_says_it_and_old_connections_stay_pinned(key: str) -> None:
    plugin = pytest.importorskip(f"dotmac_connector_{key}.plugin").PLUGIN
    (before,) = plugin.historical_manifests

    assert plugin.manifest.egress == EgressDeclaration(typed_address=True)
    assert before == replace(plugin.manifest, egress=EgressDeclaration())
    assert before.digest != plugin.manifest.digest


@pytest.mark.parametrize("address", ["https://[x", "https://example.test:99999"])
def test_a_mistyped_web_address_is_answered_at_its_own_box(address: str) -> None:
    plugin = pytest.importorskip("dotmac_connector_webhook.plugin").PLUGIN

    _, errors = connections._config(plugin.manifest, {"address": address})

    assert errors == {"address": "This is not an address: https://..."}
