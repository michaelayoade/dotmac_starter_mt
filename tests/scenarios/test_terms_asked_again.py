"""A new version of the terms asks the customer again, by the hourly job, and
the earlier request no longer waits. Sending stays switched off. Written new,
not run. The public page
is driven in test_legal_terms.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers import legal
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT
from tests.scenarios.selling import new_customer

RIGHTS = frozenset({"customers.read", "customers.legal"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J61")
def test_a_new_version_asks_the_customer_again(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    email = f"asked-{held.run[:8]}@example.com"

    def publish(name: str) -> None:
        with cast.staff("legal", RIGHTS) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "legal_version",
                given={
                    "page": "terms",
                    "title": "Terms",
                    "body": f"Made up, {name}.",
                    "effective_from": ctx.now.date().isoformat(),
                    "asks_acceptance": "true",
                },
            )
        with cast.staff("legal", RIGHTS) as ctx:
            act(ctx, held, f"{key}:publish:{name}", name, "legal_version", "publish")

    def asked() -> dict[UUID, str]:
        with cast.staff("legal", RIGHTS) as ctx:
            rows = ctx.db.scalars(select(legal.LegalAcceptance))
            return {row.version_id: row.status.value for row in rows}

    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(ctx, "Walk", f"Asked {held.run[:8]}", email=email)
        ctx.db.add(
            PortalAccess(
                tenant_id=ctx.tenant_id,
                party_id=opened.account.party_id,
                audience="customer",
                email=email,
            )
        )
    publish("first")
    cast.run_job("customers", "customers.terms")
    first = UUID(held.ids["first"])
    assert asked() == {first: legal.AcceptanceStatus.WAITING.value}
    publish("second")
    second = UUID(held.ids["second"])
    for _ in range(2):  # the job again asks nobody twice
        cast.run_job("customers", "customers.terms")
    assert asked() == {
        first: legal.AcceptanceStatus.REPLACED.value,
        second: legal.AcceptanceStatus.WAITING.value,
    }
