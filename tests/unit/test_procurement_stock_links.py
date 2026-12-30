"""Item, warehouse and serial on purchasing documents, with stock on or off.
Written from the rules; not run."""

from __future__ import annotations

import os
import subprocess
import sys
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_procurement import forms, ports
from dotmac_procurement.contracts import ContractError


def test_the_picked_item_wins_and_a_typed_line_stays_typed() -> None:
    picked = uuid4()
    assert ports.stock_item(SimpleNamespace(item_id=picked, item_ref="x")) == picked
    assert ports.stock_item(SimpleNamespace(item_id=None, item_ref="Cable")) is None
    assert ports.stock_item(SimpleNamespace(item_id=None, item_ref=None)) is None


class _Session:
    """The receipt line, its receipt and the order line it received."""

    def __init__(self, warehouse: object, item: object) -> None:
        self.rows = {
            "GoodsReceiptLine": SimpleNamespace(receipt=uuid4(), order_line=uuid4()),
            "GoodsReceipt": SimpleNamespace(warehouse_id=warehouse),
            "PurchaseOrderLine": SimpleNamespace(item_id=item, item_ref=None),
        }

    def get(self, model: type, record_id: object) -> object:
        return self.rows[model.__name__]


@pytest.mark.parametrize("found", ["SN-7", None])
def test_a_serial_is_taken_only_from_the_item_and_warehouse_received(
    monkeypatch: pytest.MonkeyPatch, found: str | None
) -> None:
    warehouse, item = uuid4(), uuid4()
    asked: list[tuple[object, object]] = []

    class Stock:
        def serial_number(self, db, tenant_id, serial_id, *, item_id, warehouse_id):
            asked.append((item_id, warehouse_id))
            return found

    monkeypatch.setattr(forms.ports, "stock", Stock)
    row = SimpleNamespace(
        tenant_id=uuid4(),
        receipt_line=uuid4(),
        serial_id=uuid4(),
        serial_numbers="SN-1",
    )
    session = _Session(warehouse, item)
    if found is None:
        with pytest.raises(ContractError, match="not of this item"):
            forms._from_stock(session, row)  # type: ignore[arg-type]
    else:
        forms._from_stock(session, row)  # type: ignore[arg-type]
        assert row.serial_numbers == "SN-1\nSN-7"
    assert asked == [(item, warehouse)]


@pytest.mark.parametrize("other_item,refused", [(True, False), (False, True)])
def test_one_serial_of_an_item_stands_on_one_receipt(
    monkeypatch: pytest.MonkeyPatch, other_item: bool, refused: bool
) -> None:
    other = SimpleNamespace(serial_numbers="SN-1, SN-2", item="b")
    row = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), serial_numbers="SN-2", item="a"
    )
    if not other_item:
        other.item = "a"
    monkeypatch.setattr(forms, "_what_of", lambda session, line: line.item)
    session = SimpleNamespace(scalars=lambda query: [other])
    if refused:
        with pytest.raises(ContractError, match="SN-2"):
            forms.refuse_serials_twice(session, row)  # type: ignore[arg-type]
    else:
        forms.refuse_serials_twice(session, row)  # type: ignore[arg-type]


def test_without_approvals_no_step_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ports, "_approval", None)
    asked = ports.approval()
    assert asked.ask(None, "purchase_order", uuid4(), "sha256:x", "k") == ""
    assert asked.approved(None, "purchase_order", uuid4(), "", "sha256:x", "k")


def test_an_asked_approval_is_not_passed_without_approvals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ports, "_approval", None)
    with pytest.raises(ContractError, match="submit it again"):
        ports.approval().approved(None, "purchase_order", uuid4(), "run", "c", "k")


def test_installed_but_not_connected_approvals_refuses(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ports, "_approval", None)
    monkeypatch.setattr(ports, "_approvals_installed", lambda: True)
    with pytest.raises(ContractError, match="Approving isn't set up here"):
        ports.approval()
    assert "approvals_link" in caplog.text


def test_an_order_submitted_without_approvals_is_not_approved_by_nothing() -> None:
    from dotmac_procurement.approvals_link import _Approvals

    with pytest.raises(ContractError, match="send it back"):
        _Approvals().approved(None, "purchase_order", uuid4(), "", "c", "k")


@pytest.mark.parametrize(
    ("subject", "words"),
    [
        ("change_order", "refuse it and make another change"),
        ("award", "press Choose again"),
    ],
)
def test_the_way_round_again_is_a_button_that_is_there(subject, words) -> None:
    assert ports.again(subject).startswith(words)


# ------------------------------------------ who answers what stock is asked


def _todays(
    monkeypatch: pytest.MonkeyPatch, account: object, bills: bool, item: object
) -> object:
    from dotmac_inventory import purchase_link

    monkeypatch.setattr(purchase_link, "today", lambda db, tenant_id: account)
    monkeypatch.setattr(purchase_link, "bills_known", lambda: bills)
    db: Any = _Session(uuid4(), item)
    return purchase_link._on_todays(db, uuid4(), uuid4(), Decimal(0), Decimal(5))


def test_goods_wait_while_bills_are_not_connected_to_stock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Else the bill is a cost and what the delivery left stays open."""
    account = uuid4()
    with pytest.raises(ConflictError, match="not connected to stock"):
        _todays(monkeypatch, account, bills=True, item=uuid4())
    # an ordinary cost, no bills at all, and stock that is in no ledger
    assert _todays(monkeypatch, account, bills=True, item=None) == account
    assert _todays(monkeypatch, account, bills=False, item=uuid4()) == account
    assert _todays(monkeypatch, None, bills=True, item=uuid4()) is None


def test_who_knows_the_bills_says_the_account_before_stock_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stocks, bills = uuid4(), uuid4()
    monkeypatch.setattr(ports, "_stock_account", lambda *asked: stocks)
    monkeypatch.setattr(ports, "_intake_account", None)
    asked: Any = (None, uuid4(), uuid4(), Decimal(0), Decimal(5))
    assert ports.intake_account(*asked) == stocks
    monkeypatch.setattr(ports, "_intake_account", lambda *asked: bills)
    assert ports.intake_account(*asked) == bills
    # its "not booked" stands too: stock isn't asked after it
    monkeypatch.setattr(ports, "_intake_account", lambda *asked: None)
    assert ports.intake_account(*asked) is None


@pytest.mark.parametrize(
    ("held", "bind"),
    [
        ("_stock", "bind_stock"),
        ("_shortage", "bind_shortage"),
        ("_level_short", "bind_level_short"),
        ("_asker", "bind_asker"),
        ("_stock_account", "bind_stock_account"),
    ],
)
def test_two_givers_for_one_question_refuse_the_start(
    monkeypatch: pytest.MonkeyPatch, held: str, bind: str
) -> None:
    def first(*asked: object) -> None: ...

    def second(*asked: object) -> None: ...

    monkeypatch.setattr(ports, held, None)
    connect = getattr(ports, bind)
    connect(first)
    connect(first)  # a second application of the same process
    with pytest.raises(RuntimeError, match="two answer") as refused:
        connect(second)
    assert "first" in str(refused.value) and "second" in str(refused.value)
    assert getattr(ports, held) is first
    connect(None)
    connect(second)
    assert getattr(ports, held) is second


def test_the_start_names_what_is_not_connected_to_stock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for held in ("_bills", "_billed", "_credit", "_approval"):
        monkeypatch.setattr(ports, held, object())
    held_by_stock = ("_stock", "_shortage", "_level_short", "_asker")
    for held in (*held_by_stock, "_stock_account", "_intake_account"):
        monkeypatch.setattr(ports, held, None)
    monkeypatch.setattr(ports, "_stock_installed", lambda: False)
    ports.require_bound()

    monkeypatch.setattr(ports, "_stock_installed", lambda: True)
    with pytest.raises(RuntimeError) as refused:
        ports.require_bound()
    for name in ("stock", "shortage", "level_short", "asker", "intake_account"):
        assert f"bind_{name}" in str(refused.value)

    for held in (*held_by_stock, "_stock_account"):
        monkeypatch.setattr(ports, held, object())
    ports.require_bound()


#: What an application of these modules connects, whatever their order.
_CONNECTED = """
import sys
from importlib import import_module
from dotmac_kernel.modules import ModuleRegistry
said = [import_module(f"dotmac_{code}.manifest") for code in sys.argv[1:]]
ModuleRegistry([one.module for one in said])
from dotmac_procurement import ports
print(type(ports.stock()).__name__, ports._shortage.__name__,
      ports._level_short.__name__, ports._asker.__name__,
      ports._stock_account.__name__)
"""


@pytest.mark.parametrize(
    "codes",
    [("party", "inventory", "procurement"), ("procurement", "inventory", "party")],
)
def test_an_application_of_buying_and_stock_takes_goods_in(
    codes: tuple[str, ...],
) -> None:
    """A process of its own: what is connected stays for the whole process."""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _CONNECTED, *codes],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.split()[-5:] == [
        "_StockIntake",
        "_short",
        "_level_short",
        "_asker",
        "_on_todays",
    ]
