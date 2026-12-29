"""Item, warehouse and serial on purchasing documents, with stock on or off.
Written from the rules; not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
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
