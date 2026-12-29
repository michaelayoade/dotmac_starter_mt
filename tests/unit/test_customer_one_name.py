"""A customer's name is its person's or company's (D-622)."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_customers import commands, openers

_T, _P = UUID(int=1), UUID(int=2)


def test_every_account_of_a_renamed_party_follows() -> None:
    party = SimpleNamespace(tenant_id=_T, display_name="Ade Holdings")
    accounts = [SimpleNamespace(display_name="Ade Ltd") for _ in range(2)]
    db = SimpleNamespace(
        get=lambda *a: party, scalars=lambda _q: accounts, flush=lambda: None
    )
    openers.follow_name(db, _T, _P)
    assert [a.display_name for a in accounts] == ["Ade Holdings", "Ade Holdings"]


@pytest.mark.parametrize(
    ("right", "taken"), [("customers.manage", True), ("people.manage", False)]
)
def test_without_the_actors_rights_only_the_customers_one_is_assumed(
    right: str, taken: bool
) -> None:
    assert commands._customers_only(right) is taken
