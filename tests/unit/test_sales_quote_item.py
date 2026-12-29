"""Staff put an item kept in stock on a quote line: chosen by name and code,
priced by hand; whoever keeps the goods says what may be chosen."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_inventory.models import Item
from dotmac_inventory.sold import LineWork
from dotmac_kernel.lists import ActionRefused
from dotmac_sales import definitions, handover

_T = UUID(int=1)
_Q = UUID(int=2)


class _Line:
    tenant_id = quote_id = position = None

    def __init__(self, **said: object) -> None:
        self.said = said


class _Query:
    def where(self, *a: object) -> "_Query":
        return self

    def with_for_update(self) -> "_Query":
        return self


def _add(
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, str],
    *,
    name: str | None = "Router",
) -> list[dict[str, object]]:
    added: list[dict[str, object]] = []
    quote = SimpleNamespace(id=_Q, currency="NGN")
    monkeypatch.setattr(definitions, "_draft", lambda *a: quote)
    monkeypatch.setattr(definitions, "_totals", lambda *a: None)
    monkeypatch.setattr(definitions, "QuoteLine", _Line)
    monkeypatch.setattr(definitions, "select", lambda *a: _Query())
    monkeypatch.setattr(definitions, "func", SimpleNamespace(max=lambda _c: None))
    monkeypatch.setattr(handover, "goods_name", lambda *a: name)
    answers = iter([_Q, 1])
    db = SimpleNamespace(
        scalar=lambda _q: next(answers),
        add=lambda line: added.append(line.said),
        flush=lambda: None,
    )
    definitions._add_item(SimpleNamespace(db=db, tenant_id=_T), _Q, values)
    return added


def test_the_line_names_the_item_at_the_typed_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = {"item": "RT-1", "quantity": "2", "price": "15000"}
    line = _add(monkeypatch, values)[0]
    assert (
        line["line_kind"],
        line["catalogue_ref"],
        line["description"],
        line["quantity"],
        line["unit_price"],
        line["position"],
    ) == ("other", "RT-1", "Router", Decimal("2"), Decimal("15000"), 2)


@pytest.mark.parametrize(
    ("values", "name"),
    [
        ({"item": "RT-1", "price": "1"}, None),
        ({"item": "RT-1", "price": "1", "quantity": "0"}, "Router"),
        ({"item": "RT-1", "price": "1", "quantity": "1.5"}, "Router"),
        ({"item": "RT-1", "price": "-1"}, "Router"),
        ({"item": "RT-1"}, "Router"),
    ],
    ids=["not-sold", "none", "part-of-one", "below-nothing", "no-price"],
)
def test_it_is_refused(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str], name: str | None
) -> None:
    with pytest.raises(ActionRefused):
        _add(monkeypatch, values, name=name)


def test_nobody_keeps_goods_and_nothing_is_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handover, "_keeping_goods", list)
    assert not handover.sells_goods()
    assert handover.goods_name(None, _T, "RT-1") is None  # type: ignore[arg-type]


def test_inventory_keeps_goods_and_sells_no_plan() -> None:
    assert hasattr(LineWork, "staff_goods")
    assert not hasattr(LineWork, "for_line"), "'Add a plan' would appear"


def test_the_choices_say_a_name_and_a_code_only() -> None:
    asked: list[object] = []

    def execute(query: object) -> list[tuple[str, str]]:
        asked.append(query)
        return [("RT-1", "Router")]

    db = SimpleNamespace(execute=execute)
    assert LineWork().staff_goods(db, _T) == [("RT-1", "Router (RT-1)")]  # type: ignore[arg-type]
    read = [column.name for column in asked[0].selected_columns]  # type: ignore[attr-defined]
    assert read == ["sku", "name"], read


@pytest.mark.parametrize(
    "found",
    [
        None,
        Item(name="Router", is_active=False, item_type="stock"),
        Item(name="Call-out", is_active=True, item_type="service"),
    ],
    ids=["unknown", "no-longer-used", "not-kept-in-stock"],
)
def test_a_name_is_given_only_for_what_is_still_sold(found: Item | None) -> None:
    db = SimpleNamespace(scalar=lambda _q: found)
    assert LineWork().goods_name(db, _T, "RT-1") is None  # type: ignore[arg-type]
