"""The searches that find a customer through a service: each is asked only of
who holds the right of the module that knows the key. Written new, not run."""

from __future__ import annotations

from importlib import import_module
from uuid import uuid4

import pytest
from dotmac_customers import found_by
from dotmac_network_access import services_by_login

_SEARCHES = [
    ("ipam_customer_search_link", "ipam.ip_address.read"),
    ("network_access_customer_search_link", "network_access.login.read"),
    ("pon_access_customer_search_link", "pon_access.customer_device.read"),
]


@pytest.mark.parametrize(("link", "right"), _SEARCHES)
def test_a_key_needs_the_right_of_the_module_that_knows_it(
    monkeypatch: pytest.MonkeyPatch, link: str, right: str
) -> None:
    (contribution,) = import_module(f"dotmac_services.{link}").module.contributions
    key = contribution.entry.target
    assert key.right == right
    monkeypatch.setattr(found_by, "keys", lambda: (key,))
    everything_else = {
        "services.read",
        "services.manage",
        "customers.read",
        "customers.manage",
    }
    # without the right the key is not asked at all: no database is touched
    none = found_by.found(None, uuid4(), "192.0.2.7", everything_else.__contains__)  # type: ignore[arg-type]
    assert none == {}


def test_a_login_of_fewer_than_three_letters_reads_nothing() -> None:
    assert services_by_login(None, uuid4(), "ad", 10) == {}  # type: ignore[arg-type]
