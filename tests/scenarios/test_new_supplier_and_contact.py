"""A supplier nobody knows yet, and a new person to speak to there, are made on
their own pages (D-1398). Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_a_new_supplier_and_a_new_person_are_made_in_one(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    company = f"Cables {held.run}"

    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:supplier",
            "supplier",
            "supplier",
            given={
                "name": company,
                "email": f"{held.run}@example.test",
                "payment_days": "30",
            },
        )
    # the same name again is said, not made a second time
    with (
        pytest.raises(ActionRefused) as told,
        cast.acting("payables", "payables_clerk") as ctx,
    ):
        make(
            ctx,
            held,
            f"{key}:again",
            "again",
            "supplier",
            given={"name": company, "payment_days": "30"},
        )
    assert told.value.word and "already exists" in told.value.word.default
    with cast.acting("payables", "payables_clerk") as ctx:
        terms = ctx.db.get(kind("supplier").model, UUID(held.ids["supplier"]))
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "company_contact",
            given={
                "company_party_id": str(terms.supplier),
                "first_name": "Ada",
                "last_name": held.run,
                "phone": "+2340000000000",
            },
        )


def test_a_new_person_needs_a_way_to_reach_them(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:supplier",
            "supplier",
            "supplier",
            given={"name": f"Poles {held.run}", "payment_days": "7"},
        )
    with (
        pytest.raises(ActionRefused) as told,
        cast.acting("payables", "payables_clerk") as ctx,
    ):
        terms = ctx.db.get(kind("supplier").model, UUID(held.ids["supplier"]))
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "company_contact",
            given={"company_party_id": str(terms.supplier), "first_name": "Ada"},
        )
    assert told.value.word and "phone or an e-mail" in told.value.word.default
