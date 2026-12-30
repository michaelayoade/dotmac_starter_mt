"""A bill and a delivery of the same order, pressed by two people at once, and
goods received and billed in parts.

The second press is made in its own database session, after the first has worked
out what it will do and before it takes its locks. Written new, not run.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement import ports, unbilled
from dotmac_procurement.approvals_link import ASKED
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.company import approved_by
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import BUYER, SETUP, STOCK_SETUP, STOREKEEPER, of
from tests.scenarios.supplying import new_supplier
from tests.scenarios.test_equipment_is_installed import _stock_setup

_CLERK = frozenset(roles.TYPE_BILL) | frozenset(roles.BOOK_BILL)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


class _Order:
    """Ten pieces of a stock item at 100.00, ordered and approved."""

    def __init__(self, cast: Cast) -> None:
        self.cast, self.held = cast, Held()
        self.key = f"walk:{self.held.run}"
        held, key = self.held, self.key
        self.today = datetime.now(UTC).date().isoformat()
        with cast.staff("setup", SETUP) as ctx:
            open_books(ctx, held, f"{key}:books")
        with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
            _stock_setup(ctx, held, f"{key}:stock")
            self.owed = open_account(ctx, held, "owed", "owed")
        self.supplier = new_supplier(cast, held, f"{key}:supplier")
        cast.hired("finance head", "head_of_finance")
        approved_by(cast, ASKED["purchase_order"].process, "head_of_finance")
        with cast.staff("buyer", BUYER) as ctx:
            make(
                ctx,
                held,
                f"{key}:order",
                "order",
                "purchase_order",
                given={
                    "supplier_party_id": self.supplier,
                    "ordered_on": self.today,
                    "currency_code": "NGN",
                },
                lines={
                    "purchase_order_line": [
                        {
                            "description": "Router",
                            "quantity_ordered": "10",
                            "unit": "each",
                            "unit_price": "100.00",
                            "item_id": held.ids["item"],
                        }
                    ]
                },
            )
        self.press("buyer", BUYER, "order", "purchase_order", "submit")
        self.head("order", "purchase_order", "approve")
        with cast.staff("buyer", BUYER) as ctx:
            model = kind("purchase_order_line").model
            self.line = str(
                ctx.db.scalars(
                    select(model.id).where(model.tenant_id == ctx.tenant_id)
                ).one()
            )

    def press(
        self, who: str, rights: Any, name: str, code: str, action: str, at: str = ""
    ) -> None:
        with self.cast.staff(who, frozenset(rights)) as ctx:
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(self.held.ids[name]),
                key=f"{self.key}:{name}:{action}{at}",
                reason="Wrong delivery" if action == "reverse" else "",
            )

    def head(self, name: str, code: str, action: str) -> None:
        with self.cast.acting("finance head", "head_of_finance") as ctx:
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(self.held.ids[name]),
                key=f"{self.key}:{name}:{action}",
            )

    def receipt(self, name: str, pieces: int) -> None:
        with self.cast.staff("store", STOREKEEPER) as ctx:
            make(
                ctx,
                self.held,
                f"{self.key}:{name}",
                name,
                "goods_receipt",
                given={
                    "purchase_order": self.held.ids["order"],
                    "received_on": self.today,
                    "warehouse_id": self.held.ids["warehouse"],
                },
                lines={
                    "goods_receipt_line": [
                        {
                            "order_line": self.line,
                            "received": str(pieces),
                            "refused": "0",
                        }
                    ]
                },
            )

    def bill(
        self,
        name: str,
        pieces: int,
        price: str,
        receipt: str = "",
        *,
        explanation: str = "The price went up",
    ) -> None:
        line = {
            "description": "Routers",
            "billed": str(pieces),
            "unit_price": price,
            "tax": "",
            "order_line": self.line,
        }
        if receipt:
            line["receipt"] = self.held.ids[receipt]
        with self.cast.staff("bill clerk", _CLERK) as ctx:
            make(
                ctx,
                self.held,
                f"{self.key}:{name}",
                name,
                "supplier_bill",
                given={
                    "supplier": self.supplier,
                    "liability_account": self.owed,
                    # asked wherever the price is above the order's
                    "explanation": explanation,
                },
                lines={"supplier_bill_line": [line]},
            )

    def send_back(self, receipt: str) -> None:
        """One piece of a delivery goes back to the supplier."""
        with self.cast.staff("returner", roles.RETURNER) as ctx:
            model = kind("goods_receipt_line").model
            received = str(
                ctx.db.scalars(
                    select(model.id).where(
                        model.tenant_id == ctx.tenant_id,
                        model.receipt == UUID(self.held.ids[receipt]),
                    )
                ).one()
            )
            make(
                ctx,
                self.held,
                f"{self.key}:return",
                "return",
                "supplier_return",
                given={
                    "receipt": self.held.ids[receipt],
                    "returned_on": self.today,
                    "explanation": "One is faulty",
                },
                lines={
                    "supplier_return_line": [
                        {"receipt_line": received, "returned": "1"}
                    ]
                },
            )
        self.press("sender", roles.RETURN_SENDER, "return", "supplier_return", "send")

    def approved_bill(self, name: str, pieces: int, price: str) -> None:
        self.bill(name, pieces, price)
        with self.cast.staff("bill clerk", _CLERK) as ctx:
            key = f"{self.key}:{name}:ask"
            act(ctx, self.held, key, name, "supplier_bill", "ask")
        self.head(name, "supplier_bill", "approve")

    def agrees(
        self,
        stock: str | None = None,
        intake: str | None = None,
        *,
        explained: bool = True,
    ) -> None:
        """The account of goods received and not billed equals the report."""
        with self.cast.staff("bill clerk", _CLERK) as ctx:
            account = balance(ctx, self.held.ids["own:intake_account"])
            rows = unbilled.rows_on(ctx.db, ctx.tenant_id, datetime.now(UTC).date())
            assert sum((x["value"] for x in rows), Decimal(0)) == -account
            if explained:
                assert not [x for x in rows if "not explained" in x["cause"]]
            if stock is not None:
                held = balance(ctx, self.held.ids["own:stock_account"])
                assert held == Decimal(stock)
            if intake is not None:
                assert account == Decimal(intake)


def _meanwhile(monkeypatch: pytest.MonkeyPatch, press: Callable[[], None]) -> None:
    """Runs ``press`` once, when the next press that moves stock has worked out
    what it will do and holds none of its locks yet."""
    intake = ports.stock()
    assert intake is not None
    with_record = intake.with_record
    # as a second person's request: nothing of the first one's press
    before = contextvars.copy_context()
    waiting = [press]

    def hooked(*args: Any, **said: Any) -> Any:
        if waiting:
            before.run(waiting.pop())
        return with_record(*args, **said)

    monkeypatch.setattr(intake, "with_record", hooked)


@pytest.mark.journey("E21", part=True)
def test_a_bill_booked_while_the_goods_are_accepted(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    order = _Order(cast)
    order.receipt("receipt", 10)
    # the bill comes before the goods are accepted, and is dearer
    order.bill("bill", 10, "110.00")
    with cast.staff("bill clerk", _CLERK) as ctx:
        act(ctx, order.held, f"{order.key}:bill:ask", "bill", "supplier_bill", "ask")

    _meanwhile(monkeypatch, lambda: order.head("bill", "supplier_bill", "approve"))
    accept = ("store", STOREKEEPER, "receipt", "goods_receipt", "accept")
    with pytest.raises(ConflictError, match=r"The records changed\. Try again\."):
        order.press(*accept)
    # nothing of the refused press is kept
    order.agrees(stock="0", intake="1100.00")

    order.press(*accept, at=":again")
    order.agrees(stock="1100.00", intake="0")


@pytest.mark.journey("E21", part=True)
def test_goods_received_and_billed_in_parts(cast: Cast) -> None:
    order = _Order(cast)
    order.receipt("first", 4)
    order.press("store", STOREKEEPER, "first", "goods_receipt", "accept")
    order.agrees(stock="400.00", intake="-400.00")

    # six billed, dearer, with four here
    order.bill("bill", 6, "110.00")
    with cast.staff("bill clerk", _CLERK) as ctx:
        act(ctx, order.held, f"{order.key}:bill:ask", "bill", "supplier_bill", "ask")
    order.head("bill", "supplier_bill", "approve")
    order.agrees(stock="440.00", intake="220.00")

    # the rest: two at the billed price, four at the order's
    order.receipt("rest", 6)
    order.press("store", STOREKEEPER, "rest", "goods_receipt", "accept")
    order.agrees(stock="1060.00", intake="-400.00")

    order.send_back("rest")
    # the piece sent back clears its price, and the report still counts six as
    # billed until the credit is booked (D-2115): a row the report can't name yet
    order.agrees(intake="-290.00", explained=False)


@pytest.mark.journey("E21", part=True)
def test_a_bill_booked_while_the_delivery_is_taken_back(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    order = _Order(cast)
    order.receipt("receipt", 10)
    order.press("store", STOREKEEPER, "receipt", "goods_receipt", "accept")
    order.bill("bill", 10, "100.00", receipt="receipt")

    def book() -> None:
        with cast.staff("bill clerk", _CLERK) as ctx:
            key = f"{order.key}:bill:book"
            act(ctx, order.held, key, "bill", "supplier_bill", "book")

    _meanwhile(monkeypatch, book)
    undoer = STOREKEEPER | {"procurement.goods_receipt.reverse"}
    with pytest.raises(ConflictError, match="a bill names this receipt"):
        order.press("undoer", undoer, "receipt", "goods_receipt", "reverse")
    # the goods are still in stock, and the bill took off what they left
    order.agrees(stock="1000.00", intake="0")


_UNDOER = roles.RETURN_SENDER | {"procurement.supplier_return.reverse"}


@pytest.mark.journey("E21", part=True)
def test_a_return_is_not_cancelled_after_a_dearer_bill(cast: Cast) -> None:
    order = _Order(cast)
    order.receipt("receipt", 10)
    order.press("store", STOREKEEPER, "receipt", "goods_receipt", "accept")
    order.send_back("receipt")
    order.approved_bill("bill", 10, "110.00")
    order.agrees(stock="990.00", intake="110.00")

    with pytest.raises(ConflictError, match="accept them as a new delivery"):
        order.press("undoer", _UNDOER, "return", "supplier_return", "reverse")
    order.agrees(stock="990.00", intake="110.00")

    order.receipt("again", 1)
    order.press("store", STOREKEEPER, "again", "goods_receipt", "accept")
    order.agrees(stock="1100.00", intake="0")


@pytest.mark.journey("E21", part=True)
def test_a_return_is_cancelled_where_the_dearer_bill_came_first(cast: Cast) -> None:
    order = _Order(cast)
    order.receipt("receipt", 10)
    order.press("store", STOREKEEPER, "receipt", "goods_receipt", "accept")
    order.approved_bill("bill", 10, "110.00")
    order.send_back("receipt")
    order.press("undoer", _UNDOER, "return", "supplier_return", "reverse")
    order.agrees(stock="1100.00", intake="0")


@pytest.mark.journey("E21", part=True)
def test_a_dearer_bill_is_not_handed_in_without_its_explanation(cast: Cast) -> None:
    order = _Order(cast)
    order.receipt("receipt", 10)
    order.press("store", STOREKEEPER, "receipt", "goods_receipt", "accept")
    order.bill("bill", 10, "110.00", explanation="")
    with pytest.raises(BadRequestError, match="explain why on the bill"):
        with cast.staff("bill clerk", _CLERK) as ctx:
            key = f"{order.key}:bill:ask"
            act(ctx, order.held, key, "bill", "supplier_bill", "ask")


_CHANGER = (
    BUYER
    | {
        f"procurement.{code}.{right}"
        for code in ("purchase_order_change", "purchase_order_change_line")
        for right in ("read", "change")
    }
    | {"procurement.purchase_order_change.submit"}
)


@pytest.mark.journey("E21", part=True)
def test_a_return_is_not_cancelled_after_the_price_was_changed(cast: Cast) -> None:
    order = _Order(cast)
    order.receipt("receipt", 10)
    order.press("store", STOREKEEPER, "receipt", "goods_receipt", "accept")
    order.send_back("receipt")

    # the order now says the dearer price, and the bill agrees with it
    approved_by(cast, ASKED["change_order"].process, "head_of_finance")
    with cast.staff("buyer", _CHANGER) as ctx:
        make(
            ctx,
            order.held,
            f"{order.key}:change",
            "change",
            "purchase_order_change",
            given={
                "purchase_order": order.held.ids["order"],
                "explanation": "The price went up",
            },
            lines={
                "purchase_order_change_line": [
                    {
                        "order_line": order.line,
                        "ordered": "10",
                        "unit_price": "110.00",
                    }
                ]
            },
        )
    order.press("buyer", _CHANGER, "change", "purchase_order_change", "submit")
    order.head("change", "purchase_order_change", "approve")
    order.approved_bill("bill", 10, "110.00")
    order.agrees(stock="990.00", intake="110.00")

    with pytest.raises(ConflictError, match="accept them as a new delivery"):
        order.press("undoer", _UNDOER, "return", "supplier_return", "reverse")
    order.agrees(stock="990.00", intake="110.00")

    order.receipt("again", 1)
    order.press("store", STOREKEEPER, "again", "goods_receipt", "accept")
    order.agrees(stock="1100.00", intake="0")
