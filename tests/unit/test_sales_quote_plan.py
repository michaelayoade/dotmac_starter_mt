"""Staff put a plan on a quote line: chosen from the plans sold, with its name
and price of that moment."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import definitions, handover
from dotmac_subscriptions import sold

_T = UUID(int=1)
_Q = UUID(int=2)
_PLAN = str(UUID(int=3))


def _add(
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, str],
    *,
    found: tuple[str, Decimal, str] | None = ("Home 50", Decimal("10000"), "v-1"),
    last: int | None = 2,
) -> list[dict[str, object]]:
    added: list[dict[str, object]] = []
    quote = SimpleNamespace(
        id=_Q, currency="NGN", customer_id=None, place_id=UUID(int=4)
    )
    monkeypatch.setattr(definitions, "_draft", lambda *a: quote)
    monkeypatch.setattr(definitions, "_totals", lambda *a: None)
    monkeypatch.setattr(definitions, "QuoteLine", _Line)
    monkeypatch.setattr(handover, "for_line", lambda *a: found)
    answers = iter([_Q, last])
    db = SimpleNamespace(
        scalar=lambda _q: next(answers),
        add=lambda line: added.append(line.said),
        flush=lambda: None,
    )
    definitions._add_plan(SimpleNamespace(db=db, tenant_id=_T), _Q, values)
    return added


class _Line:
    tenant_id = quote_id = position = None

    def __init__(self, **said: object) -> None:
        self.said = said


def test_the_line_takes_the_plans_name_price_and_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        definitions, "func", SimpleNamespace(max=lambda _c: None), raising=True
    )
    monkeypatch.setattr(definitions, "select", lambda *a: _Query(), raising=True)
    line = _add(monkeypatch, {"plan": _PLAN, "quantity": "2"})[0]
    assert (
        line["description"],
        line["unit_price"],
        line["quantity"],
        line["position"],
        line["catalogue_ref"],
        line["pricing_snapshot_ref"],
        line["line_kind"],
    ) == (
        "Home 50",
        Decimal("10000"),
        Decimal("2"),
        3,
        _PLAN,
        "plan_version:v-1",
        "running_service",
    )


class _Query:
    def where(self, *a: object) -> "_Query":
        return self

    def with_for_update(self) -> "_Query":
        return self


@pytest.mark.parametrize(
    ("values", "found"),
    [
        ({"plan": _PLAN}, None),
        ({"plan": _PLAN, "quantity": "0"}, ("a", Decimal(1), "v")),
        ({"plan": _PLAN, "quantity": "1.5"}, ("a", Decimal(1), "v")),
    ],
    ids=["not-sold", "none", "part-of-one"],
)
def test_it_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, str],
    found: tuple[str, Decimal, str] | None,
) -> None:
    monkeypatch.setattr(definitions, "select", lambda *a: _Query())
    with pytest.raises(ActionRefused):
        _add(monkeypatch, values, found=found)


@pytest.mark.parametrize(
    ("status", "offered"), [("draft", True), ("sent", False), ("accepted", False)]
)
def test_offered_on_a_draft_only(status: str, offered: bool) -> None:
    assert definitions._quote_draft({"status": status}) is offered


@pytest.mark.parametrize(
    ("closed", "price", "sold_as"),
    [
        ("Not open to them", (SimpleNamespace(id=9), None), None),
        (None, None, None),
    ],
    ids=["closed-to-them", "no-price-in-currency"],
)
def test_a_plan_not_sold_there_gives_nothing(
    monkeypatch: pytest.MonkeyPatch,
    closed: str | None,
    price: object,
    sold_as: None,
) -> None:
    monkeypatch.setattr(
        sold, "_plan", stand_in(sold._plan, lambda *a: SimpleNamespace(id=9, name="x"))
    )
    monkeypatch.setattr(
        sold, "closed_to", stand_in(sold.closed_to, lambda *a, **k: closed)
    )
    monkeypatch.setattr(
        sold, "_published_price", stand_in(sold._published_price, lambda *a: price)
    )
    assert sold._LineWork().for_line(None, _T, _PLAN, "NGN", None, None) is sold_as


@pytest.mark.parametrize(
    ("sold_now", "mode", "unit_price", "word"),
    [
        (None, "catalog_price", "10000", "not sold to this customer"),
        ("10000", "catalog_price", "10000", ""),
        ("12000", "catalog_price", "10000", "add it again, or keep the price"),
        ("10000", "catalog_price", "9000", "sold at its own price"),
        ("10000", "agreed", "9000", ""),
    ],
    ids=["place-or-customer", "as-added", "catalogue-moved", "typed", "agreed-plan"],
)
def test_what_staff_are_told_of_a_plan_line(
    monkeypatch: pytest.MonkeyPatch,
    sold_now: str | None,
    mode: str,
    unit_price: str,
    word: str,
) -> None:
    now = None if sold_now is None else ("Home 50", Decimal(sold_now), "v-2")
    monkeypatch.setattr(
        sold, "_plan", stand_in(sold._plan, lambda *a: SimpleNamespace(id=9))
    )
    monkeypatch.setattr(
        sold._LineWork, "for_line", stand_in(sold._LineWork.for_line, lambda *a: now)
    )
    answers = iter(
        [
            SimpleNamespace(id=UUID(int=8), pricing_mode=mode),
            SimpleNamespace(amount=Decimal("10000"), quantity=Decimal(1)),
        ]
    )
    db = SimpleNamespace(scalar=lambda _q: next(answers))
    said = sold._LineWork().quote_line_note(
        db,
        _T,
        _PLAN,
        "NGN",
        None,
        None,
        f"plan_version:{UUID(int=8)}",
        Decimal(unit_price),
    )
    assert (word in said) if word else said == ""


def test_a_line_that_names_no_version_is_not_told_to_keep_its_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = ("Home 50", Decimal("10000"), str(UUID(int=8)))
    monkeypatch.setattr(
        sold, "_plan", stand_in(sold._plan, lambda *a: SimpleNamespace(id=9))
    )
    monkeypatch.setattr(
        sold._LineWork, "for_line", stand_in(sold._LineWork.for_line, lambda *a: now)
    )
    db = SimpleNamespace(
        scalar=lambda _q: SimpleNamespace(pricing_mode="catalog_price")
    )
    said = sold._LineWork().quote_line_note(
        db, _T, _PLAN, "NGN", None, None, "", Decimal("9000")
    )
    assert "it would not be started" in said
