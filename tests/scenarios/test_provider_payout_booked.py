"""The provider pays out what it took, less its fee. Recorded before anybody
says which bank got it, it waits; the finance person then books it naming the
bank: the bank has the money, the fee is a cost and what the provider held is
gone from its account. Written new, not run.

The provider's own list is read in test_provider_list_booked.

Stand-ins: as the online payment this goes on from (only what the provider's
server would answer is made up).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios import books
from tests.scenarios.invoiced import TOTAL
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_online_payment import FEE, _desk_asks, paid_online
from tests.test_integration_organisation_pg import _activate, _key

_HEAD = ("finance head", "head_of_finance")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-walk-payout")  # a made-up app key, as the online payment's
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


@pytest.mark.journey("E29")
def test_a_payout_reaches_the_bank_in_the_books(cast: Cast) -> None:
    seen: list[tuple[Held, str]] = []

    def asks(
        cast_: Cast, held: Held, key: str, send: Callable[[ListContext], None]
    ) -> str:
        seen.append((held, key))
        return _desk_asks(cast_, held, key, send)

    def then(cast_: Cast, again: Callable[[], int]) -> None:
        ((held, key),) = seen
        _book(cast_, held, key)

    paid_online(cast, asks, then=then)


def _book(cast: Cast, held: Held, key: str) -> None:
    with cast.acting("first administrator", "staff") as ctx:
        bank = books.open_account(ctx, held, "bank", "asset")
        fees = books.open_account(ctx, held, "provider fees", "cost")
        # where billing books a provider's fee: said on the account's page
        books.use_for(
            ctx, held, f"{key}:fee-rule", "own:provider fees", "provider_fee", "source"
        )
    with cast.acting(*_HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank-account",
            "bank_account",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": bank},
        )
        row = ctx.db.scalars(select(kind("payout").model)).one()
        held.ids["payout"] = str(row.id)
        assert row.not_booked_why == "say the bank account", row.not_booked_why
        assert balance(ctx, bank) == 0 and balance(ctx, fees) == 0
    with cast.acting(*_HEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:book",
            "payout",
            "payout",
            "book",
            values={"bank_account": held.ids["bank_account"]},
        )
    with cast.acting(*_HEAD) as ctx:
        row = ctx.db.get(kind("payout").model, UUID(held.ids["payout"]))
        assert row.not_booked_why in ("", None), row.not_booked_why
        assert balance(ctx, bank) == Decimal(TOTAL) - FEE
        assert balance(ctx, fees) == FEE
        assert balance(ctx, held.ids["account:cash"]) == 0, "the provider holds it"
        assert row.paid_on == datetime.now(UTC).date()
