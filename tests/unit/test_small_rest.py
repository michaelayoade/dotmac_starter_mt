"""The policy, own services in IPv6 forms, redirects, and the code of a refused
address. Written with the code; not yet run."""

from __future__ import annotations

from typing import Any

import pytest
from dotmac_integration import typed_connection
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.runtime_policy import derive_runtime_policy
from dotmac_integration.spi import NetworkTargetError, require_not_ours


def test_the_policy_says_who_reaches_a_typed_address() -> None:
    oidc = pytest.importorskip("dotmac_connector_oidc.plugin").PLUGIN
    webhook = pytest.importorskip("dotmac_connector_webhook.plugin").PLUGIN

    policy = derive_runtime_policy(ConnectorRegistry((oidc, webhook)))

    assert {one.connector_key: one.typed_address for one in policy.connectors} == {
        "oidc": True,
        "webhook": False,
    }


@pytest.mark.parametrize(
    "written",
    ["192.0.2.7", "::ffff:192.0.2.7", "64:ff9b::c000:207", "2002:c000:207::1"],
)
def test_an_own_service_is_known_in_every_form(written: str) -> None:
    def resolve(host: str, port: Any, type: int = 0) -> list[Any]:
        return [(None, None, None, "", ("192.0.2.7", 0))]

    with pytest.raises(NetworkTargetError):
        require_not_ours(
            written,
            held_here=lambda _a: False,
            names=lambda: ("database",),
            resolve=resolve,
        )


def test_a_pinned_pool_follows_no_redirect() -> None:
    urllib3 = pytest.importorskip("urllib3")
    seen: list[Any] = []

    class Manager(urllib3.PoolManager):
        def urlopen(
            self, method: str, url: str, redirect: bool = True, **given: Any
        ) -> Any:
            seen.append(redirect)

    typed_connection.pinned_pool(Manager()).request(
        "POST", "https://errors.example/", redirect=True
    )

    assert seen == [False]


def test_a_refused_address_is_known_through_what_wraps_it() -> None:
    inner = ConnectionError(typed_connection.REFUSED)
    try:
        try:
            raise inner
        except ConnectionError:
            raise ConnectionError("storage_unreachable") from None
    except ConnectionError as outer:
        assert typed_connection.was_refused(outer)
    assert not typed_connection.was_refused(ConnectionError("storage_unreachable"))
