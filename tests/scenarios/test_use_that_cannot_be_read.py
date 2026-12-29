"""Rated use kept with a service reference that is no id: listed, charged by
nobody, and settled only by a person. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.testing.kind_conformance import World
from dotmac_usage_rating.contracts import CreateRatingRule
from dotmac_usage_rating.models import RatedUsageObligation
from dotmac_usage_rating.service import create_rating_rule
from dotmac_usage_rating.unreadable import waiting_use

from tests.scenarios.journey import Held, act
from tests.scenarios.people import Cast

RIGHTS = frozenset({"usage_rating.rated_usage.read", "usage_rating.rated_usage.change"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_a_person_says_an_unreadable_use_is_not_charged(cast: Cast) -> None:
    held = Held()
    key = f"usage:{held.run}"
    with cast.staff("usage", RIGHTS) as ctx:
        rule = create_rating_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRatingRule(
                code=f"gb-{held.run[:8]}",
                meter_code="data",
                unit="GB",
                unit_price=Decimal("2"),
                currency="NGN",
                effective_from=ctx.now - timedelta(days=60),
            ),
        )
        # as kept before the door refused such a reference
        old = RatedUsageObligation(
            tenant_id=ctx.tenant_id,
            usage_reference=f"old:{held.run}",
            service_reference="line-7",
            rule_id=rule.id,
            quantity=Decimal("3"),
            unit_price=Decimal("2"),
            net_amount=Decimal("6.00"),
            currency="NGN",
            usage_occurred_at=ctx.now - timedelta(days=40),
            rated_at=ctx.now - timedelta(days=39),
        )
        ctx.db.add(old)
        ctx.db.flush()
        held.ids["old"] = str(old.id)
        assert [row.id for row in waiting_use(ctx.db, ctx.tenant_id)] == [old.id]

    with pytest.raises(FieldErrors) as silent:
        with cast.staff("usage", RIGHTS) as ctx:
            act(
                ctx,
                held,
                f"{key}:silent",
                "old",
                "rated_usage",
                "set_aside",
                values={"why": " "},
            )
    assert set(silent.value.errors) == {"why"}, "not refused at the reason"
    with cast.staff("usage", RIGHTS) as ctx:
        act(
            ctx,
            held,
            f"{key}:aside",
            "old",
            "rated_usage",
            "set_aside",
            values={"why": "A test line, never a customer's"},
        )
        assert waiting_use(ctx.db, ctx.tenant_id) == []
