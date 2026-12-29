"""The chart of accounts: a class of account and an account are made, the
account is retired and brought back, and its code is not taken twice. A starting
chart is chosen while nothing is posted and refused once something is. An account
with postings is moved to a new code, by someone who may post the journal.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotmac_accounting.models import Account
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import FieldErrors, ListContext, SaidRefusal
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance, pressable
from tests.scenarios.roles import SETUP

RIGHTS = frozenset(
    {
        "accounting.account.read",
        "accounting.account.change",
        "accounting.account_category.read",
        "accounting.account_category.change",
    }
)
#: A move posts a journal, so it takes the rights to write and post one.
MOVES = RIGHTS | {"accounting.journal.change", "accounting.journal.post"}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E1")
def test_an_account_is_kept(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    code = f"9{held.run[:5]}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("accounts", RIGHTS) as ctx:
        _start_with_a_chart(ctx, f"{key}:chart")
    with cast.staff("accounts", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:class",
            "class",
            "account_category",
            given={"code": code, "name": "Made-up costs", "account_class": "EXPENSE"},
        )
    given = {
        "category_id": held.ids["class"],
        "code": code,
        "name": "Stationery",
        "kind": "POSTING",
        "normal_balance": "DEBIT",
        "parent_id": "",
    }
    with cast.staff("accounts", RIGHTS) as ctx:
        make(ctx, held, f"{key}:one", "account", "account", given=given)
    with cast.staff("accounts", RIGHTS) as ctx, pytest.raises(FieldErrors) as said:
        make(ctx, held, f"{key}:two", "twice", "account", given=given)
    assert said.value.errors["code"].word.message_id == "accounting.account.code.taken"
    with cast.staff("accounts", RIGHTS) as ctx:
        why = {"why": "No longer used"}
        act(ctx, held, f"{key}:off", "account", "account", "retire", values=why)
    with cast.staff("accounts", RIGHTS) as ctx:
        assert "activate" in pressable(ctx, "account", held.ids["account"])
        why = {"why": "Used again"}
        act(ctx, held, f"{key}:on", "account", "account", "activate", values=why)
    with cast.staff("accounts", RIGHTS) as ctx:
        assert "retire" in pressable(ctx, "account", held.ids["account"])

    today = datetime.now(UTC).date()
    spent = held.ids["account"]
    cash = held.ids["account:cash"]
    booked(cast, held, f"{key}:spent", "spent", today, ((spent, cash, "50.00"),))
    # something is posted now
    with (
        cast.staff("accounts", RIGHTS) as ctx,
        pytest.raises(SaidRefusal) as said,
    ):
        _start_with_a_chart(ctx, f"{key}:late-chart")
    assert (
        said.value.word.default
        == "Something is already posted: add accounts one by one."
    )
    to = {"new_code": f"8{held.run[:5]}", "day": today.isoformat()}
    # may not post the journal
    with (
        cast.staff("accounts", RIGHTS) as ctx,
        pytest.raises(SaidRefusal) as said,
    ):
        act(ctx, held, f"{key}:no-post", "account", "account", "move_to", values=to)
    assert said.value.word.default == "The move posts a journal: you may not post one."
    with cast.staff("chief accountant", MOVES) as ctx:
        act(ctx, held, f"{key}:move", "account", "account", "move_to", values=to)
    with cast.staff("chief accountant", MOVES) as ctx:
        new = ctx.db.scalars(
            select(Account.id).where(
                Account.tenant_id == ctx.tenant_id,
                Account.code == to["new_code"].upper(),
            )
        ).one()
        assert balance(ctx, spent) == Decimal(0), "the old account still holds it"
        assert balance(ctx, str(new)) == Decimal("50.00")
    # the old account is retired already: retiring it again says so
    held.ids["spent"] = spent
    with (
        pytest.raises(SaidRefusal) as said,
        cast.staff("accounts", RIGHTS) as ctx,
    ):
        why = {"why": "Once more"}
        act(ctx, held, f"{key}:off:twice", "spent", "account", "retire", values=why)
    assert said.value.word.default == "the account is already retired"


def _start_with_a_chart(ctx: ListContext, key: str) -> None:
    spec = kind("account").kind.declared.spec
    run_action(ctx, spec, "starting_chart", "", {"chart": "services"}, None, key=key)
