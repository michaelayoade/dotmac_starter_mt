"""A report shows a person the rest without the column they may not see."""

from types import SimpleNamespace

from dotmac_kernel.report_declarations import ReportShape, Total
from dotmac_reporting import figures


def _column(name: str, permission: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(name=name, permission=permission)


HOLDINGS = SimpleNamespace(
    columns=(
        _column("warehouse"),
        _column("quantity"),
        _column("value", "inventory.cost.read"),
    )
)


def test_value_is_left_out_without_the_cost_right() -> None:
    shape = ReportShape(
        "inventory.holdings",
        group_by=("warehouse",),
        totals=(Total("value"), Total("quantity")),
    )
    viewer = SimpleNamespace(holds=lambda code: code != "inventory.cost.read")
    shown = figures._theirs(HOLDINGS, viewer, shape)  # type: ignore[arg-type]
    assert [t.column for t in shown.totals] == ["quantity"]
    assert shown.group_by == ("warehouse",)
