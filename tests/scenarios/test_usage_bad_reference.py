"""Usage rating case (finding F5): a charge for something that is not a service
is refused before it is kept. Expected to fail until repaired: the writer
takes any text and the payer lookup later reads it as a UUID.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_usage_rating.contracts import Conflict, CreateRatingRule, RateUsage
from dotmac_usage_rating.models import RatedUsageObligation
from dotmac_usage_rating.service import create_rating_rule, rate_usage
from sqlalchemy import select

from tests.scenarios.journey import Held, Missing, gap
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J23")
def test_a_charge_names_a_real_service(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    now = datetime.now(UTC)
    with cast.staff("rating", frozenset({"usage_rating.price.write"})) as ctx:
        rule = create_rating_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRatingRule(
                f"w-{held.run[:8]}",
                "data",
                "GB",
                Decimal("1.00"),
                "NGN",
                now - timedelta(days=1),
            ),
        )
        held.ids["rule"] = str(rule.id)
    with (
        pytest.raises(Conflict, match="service that can be charged"),
        cast.staff("rating", frozenset()) as ctx,
    ):
        rate_usage(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=RateUsage(
                f"{key}:use",
                "not-a-service",
                UUID(held.ids["rule"]),
                Decimal("3"),
                now,
                now,
            ),
        )
    with cast.staff("rating", frozenset()) as ctx:
        assert not ctx.db.scalars(select(RatedUsageObligation)).all()
    raise Missing(
        "usage that names no service, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "usage rating",
                    "usage of a login moved to another service, billed to the first",
                ),
            )
        )
    )
