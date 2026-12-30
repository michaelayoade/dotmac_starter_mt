"""A report that leaves a switched-off module's part out says so."""

from __future__ import annotations

import pytest
from dotmac_kernel import contributions, point_calls

from app.example.assembly import assembly


@pytest.mark.parametrize(
    ("point", "off", "part"),
    [
        ("procurement.receipt_booking", "payables", "supplier bills"),
        ("tax.held_purchase_tax", "payables", "supplier bills"),
        ("assets.vehicle_costs", "expenses", "expense claims"),
        ("money_flows.charge_previews", "usage_rating", "usage charges"),
    ],
)
def test_a_switched_off_giver_is_named(point: str, off: str, part: str) -> None:
    registry = contributions.ContributionRegistry(assembly.modules)
    gone = frozenset({off})
    assert part in registry.missing_parts(gone, frozenset())[point]
    assert point not in registry.missing_parts()


def test_a_module_never_switched_on_is_nobody() -> None:
    """It never ran here: it has no data, so nothing is missing."""
    registry = contributions.ContributionRegistry(assembly.modules)
    off = frozenset({"payables"})
    assert registry.missing_parts(off, off) == {}
    assert registry.missing_keys(off, off) == {}


def test_the_page_says_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contributions, "_missing", {"x.y": ("supplier bills",)})
    said = "Without supplier bills: that part is switched off."
    assert point_calls.say_missing("x.y") == (said,)
    assert said in point_calls.left_out_said()


def test_a_file_keeps_what_was_said_while_it_was_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(contributions, "_missing", {"x.y": ("stock",)})
    with point_calls.said_during() as said:
        point_calls.say_missing("x.y")
    assert said == ["Without stock: that part is switched off."]
