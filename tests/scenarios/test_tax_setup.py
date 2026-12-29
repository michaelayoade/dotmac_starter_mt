"""An authority, its area, a tax and a fiscal position that takes the tax away
are set up, and the position is switched off.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import TAX_SETUP, of


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


RIGHTS = of(TAX_SETUP, ("tax.position.read", "tax.position.change"))


@pytest.mark.journey("E30", "J44")
def test_tax_is_set_up(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    code = held.run[:6].upper()

    def new(name: str, record: str, given: dict[str, str]) -> None:
        with cast.staff("tax officer", RIGHTS) as ctx:
            make(ctx, held, f"{key}:{name}", name, record, given=given)

    new("authority", "tax_authority", {"code": f"A{code}", "name": "Made-up office"})
    new(
        "area",
        "tax_jurisdiction",
        {
            "authority_id": held.ids["authority"],
            "code": f"J{code}",
            "name": "Made-up area",
            "country_code": "NG",
            "currency_code": "NGN",
        },
    )
    new(
        "tax",
        "tax_code",
        {
            "jurisdiction_id": held.ids["area"],
            "code": f"T{code}",
            "name": "Made-up tax",
            "tax_kind_code": "vat",
        },
    )
    new("position", "fiscal_position", {"name": f"Exempt {code}"})
    new(
        "mapping",
        "fiscal_position_map",
        {
            "position_id": held.ids["position"],
            "from_code_id": held.ids["tax"],
            "no_tax": "true",
        },
    )
    with cast.staff("tax officer", RIGHTS) as ctx:
        act(ctx, held, f"{key}:off", "position", "fiscal_position", "switch_off")
    with cast.staff("tax officer", RIGHTS) as ctx:
        row = ctx.db.get(kind("fiscal_position").model, held.ids["position"])
        assert not row.active, "still on"
    # the tax itself is switched off from a last day on
    today = datetime.now(UTC).date().isoformat()
    with cast.staff("tax officer", RIGHTS) as ctx:
        act(
            ctx,
            held,
            f"{key}:end",
            "tax",
            "tax_code",
            "switch_off",
            values={"last_day": today},
        )
    with cast.staff("tax officer", RIGHTS) as ctx:
        row = ctx.db.get(kind("tax_code").model, UUID(held.ids["tax"]))
        assert str(row.ends_on) == today, "no last day was kept"
