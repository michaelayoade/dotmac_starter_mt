"""A plan is refused only where both regions are known and differ.

Not run: testing is off."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_subscriptions import sold_in

TENANT, PLAN = uuid.uuid4(), uuid.uuid4()
NORTH, KANO, COAST = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
_ABOVE = {KANO: NORTH}


@pytest.fixture(autouse=True)
def _unbound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sold_in, "_REGION", [])


def _db(named: list, asked: list) -> SimpleNamespace:
    """``named``: the plan's regions; parents are asked one at a time."""
    return SimpleNamespace(
        scalars=lambda *a: named,
        scalar=lambda *a: _ABOVE.get(asked.pop(0)) if asked else None,
    )


@pytest.mark.parametrize(
    ("named", "region", "walk", "found"),
    [
        ([], COAST, [], "fits"),
        ([NORTH], None, [], "unknown"),
        ([NORTH], NORTH, [], "fits"),
        ([NORTH], KANO, [KANO], "fits"),  # the region above is named
        ([NORTH], COAST, [COAST], "outside"),
    ],
)
def test_where_a_plan_stands(named, region, walk, found) -> None:
    if region is not None:
        sold_in.bind_customer_region(lambda *a: region)
    db = _db(named, walk)
    assert sold_in.standing(db, TENANT, PLAN, None, None) == found


@pytest.mark.parametrize("enforced", [True, False])
def test_the_switch_off_leaves_only_the_warning(monkeypatch, enforced: bool) -> None:
    sold_in.bind_customer_region(lambda *a: COAST)
    monkeypatch.setattr(sold_in, "resolve_value", lambda *a, **k: enforced)
    said = sold_in.refusal(_db([NORTH], [COAST]), TENANT, PLAN, None, None)
    assert (said is not None) is enforced
