"""Lines that become assets, against a stand-in for the assets module. Not run."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import capitalise as billing
from dotmac_payables import match, price_credits
from dotmac_payables.contracts import InvalidTransition
from dotmac_procurement import capitalise
from dotmac_procurement.contracts import ContractError

from app.example import prices


class _Assets:
    def __init__(self) -> None:
        self.found: dict[str, Decimal] = {}
        self.serials: list[str | None] = []

    def make(self, ctx, *, ref, cost, serial, **said) -> None:
        self.found.setdefault(ref, cost)
        self.serials.append(serial)

    def made(self, ctx, prefix):
        return {k: v for k, v in self.found.items() if k.startswith(prefix)}


def _receive(
    assets,
    monkeypatch,
    quantity: str,
    serials: str | None = None,
    price: str = "50",
) -> None:
    monkeypatch.setattr(capitalise, "maker", lambda: assets)
    monkeypatch.setattr(capitalise, "resolve", lambda db, spec, **said: True)
    capitalise.receive(
        SimpleNamespace(db=None, tenant_id=None),
        line=SimpleNamespace(serial_numbers=serials),
        ordered=SimpleNamespace(
            id=_ORDER_LINE,
            description="Router",
            asset_category_id=uuid.uuid4(),
            unit_price=Decimal(price),
        ),
        quantity=Decimal(quantity),
        currency="NGN",
        day=date(2026, 1, 1),
        supplier=None,
    )


_ORDER_LINE = uuid.uuid4()


def test_one_asset_for_each_piece_across_deliveries(monkeypatch) -> None:
    assets = _Assets()

    _receive(assets, monkeypatch, "2", "A\nB")
    _receive(assets, monkeypatch, "1", "C")

    assert sorted(assets.found) == [f"order_line:{_ORDER_LINE}:{n}" for n in (1, 2, 3)]
    assert assets.serials == ["A", "B", "C"]


@pytest.mark.parametrize(("quantity", "serials"), [("1.5", None), ("2", "A")])
def test_part_pieces_and_missing_serials_are_refused(
    monkeypatch, quantity: str, serials: str | None
) -> None:
    with pytest.raises(ContractError):
        _receive(_Assets(), monkeypatch, quantity, serials)


def test_a_bill_line_with_an_order_may_not_say_it_again(monkeypatch) -> None:
    monkeypatch.setattr(billing, "maker", _Assets)
    line = SimpleNamespace(
        unit_price=Decimal(1), asset_category_id=uuid.uuid4(), order_line="x"
    )

    with pytest.raises(InvalidTransition, match="order line"):
        billing.on_booking(None, None, [line], uuid.uuid4())


def test_the_last_piece_takes_the_rest(monkeypatch) -> None:
    """Three at 333.333333 come to 1,000.00, not 999.99."""
    wanted = [Decimal("333.33"), Decimal("333.33"), Decimal("333.34")]
    assets = _Assets()

    _receive(assets, monkeypatch, "3", price="333.333333")

    assert [assets.found[k] for k in sorted(assets.found)] == wanted
    assert billing.split(Decimal("333.333333"), Decimal(3)) == wanted


def test_a_bill_takes_the_lowest_pieces_no_booked_bill_holds(monkeypatch) -> None:
    other = SimpleNamespace(bill=uuid.uuid4(), asset_pieces="1,3")
    monkeypatch.setattr(billing, "_held", lambda db, tenant, line: [other])
    line = SimpleNamespace(order_line=uuid.uuid4(), billed=Decimal(2))

    claimed = billing._claim(
        SimpleNamespace(db=None, tenant_id=None),
        SimpleNamespace(id=uuid.uuid4()),
        line,
    )

    assert claimed == [2, 4] and line.asset_pieces == "2,4"


def test_a_piece_already_billed_is_received_at_the_billed_price(monkeypatch) -> None:
    assets = _Assets()
    monkeypatch.setattr(
        capitalise.ports,
        "billed_piece",
        lambda db, tenant, line, number: Decimal(48) if number == 1 else None,
    )

    _receive(assets, monkeypatch, "2")

    assert [assets.found[k] for k in sorted(assets.found)] == [Decimal(48), Decimal(50)]


@pytest.mark.parametrize(
    ("before", "quantity", "parts"),
    [
        ("0", "4", [("4", "110")]),
        ("2", "4", [("2", "110"), ("2", "100")]),
        ("4", "2", None),
    ],
)
def test_a_bill_that_came_first_prices_the_delivery(
    monkeypatch, before: str, quantity: str, parts
) -> None:
    """Four billed at 110 against an order at 100."""
    billed = SimpleNamespace(
        quantity=Decimal(4), unit_price=Decimal(110), created_at=1, line_number=1
    )
    monkeypatch.setattr(
        match,
        "held_lines",
        stand_in(match.held_lines, lambda db, tenant, *where: [billed]),
    )

    found = match.billed_parts(
        None, None, uuid.uuid4(), Decimal(before), Decimal(quantity), Decimal(100)
    )

    assert found == (
        None if parts is None else [(Decimal(q), Decimal(p)) for q, p in parts]
    )


def test_a_delivery_takes_the_numbers_no_other_delivery_holds() -> None:
    """A reversed delivery's numbers come free again, the others stay."""
    assert capitalise.free_numbers({3, 4}, 3) == [1, 2, 5]


@pytest.mark.parametrize("used", [False, True])
def test_reversing_a_bill_withdraws_what_it_made_unless_used(
    monkeypatch, used: bool
) -> None:
    line = SimpleNamespace(
        id=uuid.uuid4(), asset_category_id=uuid.uuid4(), order_line=None
    )
    ref, gone = f"bill_line:{line.id}:1", []
    made_by = SimpleNamespace(
        made=lambda ctx, prefix: {ref: Decimal(10)},
        why_not=lambda ctx, found: "in use" if used else None,
        withdraw=lambda ctx, found, reason: gone.append(found),
    )
    monkeypatch.setattr(billing, "maker", lambda: made_by)

    def reverse() -> None:
        billing.on_reversal(None, [line], reason="wrong", day=date(2026, 1, 1))

    if used:
        with pytest.raises(InvalidTransition, match="in use"):
            reverse()
    else:
        reverse()
    assert gone == ([] if used else [ref])


def test_reversing_a_bill_takes_its_price_correction_back(monkeypatch) -> None:
    line = SimpleNamespace(
        id=uuid.uuid4(),
        asset_category_id=None,
        order_line=str(_ORDER_LINE),
        asset_pieces="1:5.00,2",
    )
    start, said = f"order_line:{_ORDER_LINE}:", []
    made_by = SimpleNamespace(
        made=lambda ctx, prefix: {f"{start}1": Decimal(55), f"{start}2": Decimal(50)},
        correct=lambda ctx, **given: said.append((given["ref"], given["difference"])),
        gone=lambda ctx, found: "",
    )
    monkeypatch.setattr(billing, "maker", lambda: made_by)

    billing.on_reversal(None, [line], reason="wrong", day=date(2026, 1, 1))

    assert said == [(f"{start}1", Decimal("-5.00"))]


def test_what_came_in_is_taken_after_the_pieces_billed_before() -> None:
    """Two deliveries, four at 100 and four at 110; four billed already."""
    place = uuid.uuid4()
    pieces = [
        (Decimal(4), Decimal(100), None, place),
        (Decimal(4), Decimal(110), None, place),
    ]

    found = prices._span(pieces, Decimal(4), Decimal(2))

    assert found == [(Decimal(2), Decimal(110), None, place)]


@pytest.mark.parametrize(("credited", "refused"), [(2, False), (3, True)])
def test_the_credits_of_a_return_are_never_for_more_than_it(
    monkeypatch, credited: int, refused: bool
) -> None:
    """Five went back; three are on a booked credit of it already."""
    books = SimpleNamespace(returned=lambda db, tenant, number: {"line": Decimal(5)})
    monkeypatch.setattr(match, "price_books", lambda: books)
    db = SimpleNamespace(
        execute=lambda said: SimpleNamespace(all=lambda: [(Decimal(3), None)])
    )
    ctx = SimpleNamespace(db=db, tenant_id=uuid.uuid4())
    credit = SimpleNamespace(id=uuid.uuid4(), return_number="RTS-1")
    lines = [SimpleNamespace(bill_line=None, credited=Decimal(credited))]

    def book() -> None:
        price_credits._within_return(ctx, credit, lines)

    if refused:
        with pytest.raises(InvalidTransition, match="more than went back"):
            book()
    else:
        book()
