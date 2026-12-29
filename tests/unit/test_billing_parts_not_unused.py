"""D-887: what another customer passed on is not this one's unused money."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import passing
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.stand_ins import stand_in

ACCOUNT = uuid4()


@pytest.mark.parametrize(
    ("part_named", "named", "may"),
    [
        (False, False, "0"),  # own used and bounced, own unused, 40 passed on
        (False, True, "0"),  # one own payment drawn from
        (True, True, "40"),  # the part itself draws its own
    ],
)
def test_a_draw_leaves_what_was_passed_on(monkeypatch, part_named, named, may) -> None:
    monkeypatch.setattr(
        passing,
        "unused_on_parts",
        stand_in(passing.unused_on_parts, lambda *a: Decimal(40)),
    )
    monkeypatch.setattr(passing, "_parts", stand_in(passing._parts, lambda *a: ["one"]))
    monkeypatch.setattr(passing, "is_part", lambda one: part_named)
    said = passing.drawable(
        None,
        TenantScope(uuid4()),
        ACCOUNT,
        Decimal(40),
        uuid4() if named else None,
    )
    assert said == Decimal(may)
