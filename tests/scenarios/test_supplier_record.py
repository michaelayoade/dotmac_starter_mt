"""A supplier is kept with its terms, the tax withheld, its bank account, its
tax number and a person to speak to.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewCompany, make_company

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


RIGHTS = frozenset(
    f"{module}.{record}.{right}"
    for module, record in (
        ("payables", "supplier"),
        ("payables", "supplier_bank_account"),
        ("party", "identity"),
        ("party", "company_contact"),
    )
    for right in ("read", "change")
) | {"accounting.account.read"}


@pytest.mark.journey("E17")
def test_a_supplier_is_kept(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
    with cast.staff("buyer", RIGHTS | SETUP) as ctx:
        held.ids["company"] = str(
            make_company(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,
                actor=UUID(ctx.actor_id),
                company=NewCompany(f"Made-up {held.run[:8]}", confirmed_new=True),
            )
        )

    def new(name: str, record: str, given: dict[str, str]) -> None:
        with cast.staff("buyer", RIGHTS) as ctx:
            make(ctx, held, f"{key}:{name}", name, record, given=given)

    new(
        "supplier",
        "supplier",
        {
            "existing_supplier": held.ids["company"],
            "payment_days": "30",
            "currency_code": "NGN",
            "expense_account": cost,
            "liability_account": owed,
        },
    )
    new(
        "bank",
        "supplier_bank_account",
        {
            "supplier": held.ids["company"],
            "account_name": "Made-up Supplies",
            "bank_code": "044",
        },
    )
    new("identity", "party_identity", {"party_id": held.ids["company"]})
    with cast.staff("buyer", RIGHTS) as ctx:
        act(
            ctx,
            held,
            f"{key}:number",
            "identity",
            "party_identity",
            "details",
            values={"tax_no": "0000-made-up"},
        )
    new(
        "contact",
        "company_contact",
        {
            "company_party_id": held.ids["company"],
            "existing_person": str(cast.person("agent contact")),
            "role_or_function": "Accounts",
        },
    )
    with cast.staff("buyer", RIGHTS) as ctx:
        row = ctx.db.get(kind("supplier").model, held.ids["supplier"])
        assert row.payment_days == 30, row.payment_days
