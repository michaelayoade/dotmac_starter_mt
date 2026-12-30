"""A customer keeps two open accounts from a time when several were allowed. The
company then allows one: opening again names both and chooses neither. Written
new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_billing.account_holder import accounts_in_words
from dotmac_billing.accounts import SEVERAL_ACCOUNTS
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, OFFICE, SETUP
from tests.scenarios.selling import _customer, _terms


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_opening_again_chooses_no_account(cast: Cast) -> None:
    held = Held()
    key = f"accounts:{held.run}"
    for step, run in (("books", open_books), ("terms", _terms)):
        with cast.staff("setup", SETUP) as ctx:
            run(ctx, held, f"{key}:{step}")
    with cast.staff("office", FRONT) as ctx:
        _customer(ctx, held, f"{key}:customer")

    def press(name: str) -> None:
        with cast.staff("office", OFFICE) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "billing_account",
                given={
                    "customer_id": held.ids["customer"],
                    "contract_type": "prepaid",
                },
            )

    cast.switch_on(SEVERAL_ACCOUNTS)
    press("first")
    press("second")
    assert held.ids["first"] != held.ids["second"]
    with tenant_session(cast.engine, cast.organisation) as db:
        upsert_by_key(
            db,
            SEVERAL_ACCOUNTS.domain,
            SEVERAL_ACCOUNTS.key,
            False,
            tenant_id=cast.organisation,
        )
    with pytest.raises(SaidRefusal) as refused:
        press("third")
    with tenant_session(cast.engine, cast.organisation) as db:
        ids = (UUID(held.ids["first"]), UUID(held.ids["second"]))
        words = accounts_in_words(db, cast.organisation, ids)
    first, second = (words[one] for one in ids)
    # the customer's number and name, never the reference; the second told apart
    assert first.endswith(", account 1)")
    assert second == f"{first.removesuffix('1)')}2)"
    assert "customer:" not in first
    said = refused.value.word.default
    assert f"several open accounts in NGN: {first}, {second}." in said
