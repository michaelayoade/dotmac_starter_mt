"""Who of a company may see what: nothing by default, own accounts for no need."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_customers.contracts import PortalNeed
from dotmac_customers.models import PortalRole
from dotmac_kernel.datasets import accounts_of, install_accounts
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER


def test_paying_cannot_be_given() -> None:
    assert [need.value for need in PortalNeed] == ["money", "services", "requests"]


def test_the_kernel_refuses_an_unknown_need_and_a_reseller_with_one() -> None:
    install_accounts({})
    with pytest.raises(ValueError):
        accounts_of(CUSTOMER, uuid4(), "everything")
    with pytest.raises(ValueError):
        accounts_of(RESELLER, uuid4(), "money")


def test_no_need_asks_the_source_for_own_accounts_only() -> None:
    asked: list[tuple[object, ...]] = []
    install_accounts({CUSTOMER: lambda *given: asked.append(given)})
    person = uuid4()
    accounts_of(CUSTOMER, person, None)
    accounts_of(CUSTOMER, person, "money")
    assert asked == [(person,), (person, "money")]
    install_accounts({})


def test_a_grant_is_ended_and_stopped_by_actions_of_its_own() -> None:
    codes = {a.code for a in PortalRole.__kind__.lifecycle.actions}
    assert codes == {"end", "stop_sign_in"}
