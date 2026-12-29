"""Billing's part of a device that stays away: what a price needs, and what
taking a charge back does for each way it was raised. Written new, not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing.invoice_draft import InvoiceDraft, InvoiceDraftLine
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in

from app.example import device_charge


class _Db:
    def __init__(self, line: object = None, draft: object = None):
        self._by = {InvoiceDraftLine: line, InvoiceDraft: draft}

    def get(self, model: type, key: object) -> object:
        return self._by.get(model)


@pytest.fixture(autouse=True)
def _no_locks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(device_charge, "lock_account", lambda db, tenant, account: None)
    # billing knows of no invoice unless a case says so
    monkeypatch.setattr(device_charge, "_billed", lambda db, tenant, row: None)


def _ctx(db: object) -> SimpleNamespace:
    return SimpleNamespace(db=db, tenant_id=uuid4())


def _credited(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    made: list[object] = []
    monkeypatch.setattr(
        device_charge.CHARGING,
        "_credit",
        lambda ctx, billed, left, row: made.append((billed.invoice_id, left)),
    )
    return made


def _drafted() -> SimpleNamespace:
    return SimpleNamespace(
        charge_ref=f"draft:{uuid4()}:{uuid4()}", charge_account=uuid4()
    )


def _invoiced(monkeypatch: pytest.MonkeyPatch, left: str) -> object:
    """Billing has the charge on an invoice; its line carries ``left``."""
    invoice = uuid4()
    billed = SimpleNamespace(invoice_id=invoice, line_id=uuid4(), voided=False)
    monkeypatch.setattr(device_charge, "_billed", lambda db, tenant, row: billed)
    monkeypatch.setattr(
        device_charge,
        "line_still_carries",
        stand_in(device_charge.line_still_carries, lambda db, **named: Decimal(left)),
    )
    return invoice


def test_a_line_still_on_a_draft_is_removed_by_hand_first(monkeypatch) -> None:
    made = _credited(monkeypatch)
    draft = SimpleNamespace(invoice_id=None, id=uuid4(), status="draft")
    db = _Db(line=object(), draft=draft)
    with pytest.raises(ActionRefused):
        device_charge.CHARGING.take_back(_ctx(db), _drafted())
    assert made == []


def test_a_removed_draft_line_needs_nothing(monkeypatch) -> None:
    made = _credited(monkeypatch)
    device_charge.CHARGING.take_back(_ctx(_Db()), _drafted())
    assert made == []


@pytest.mark.parametrize("left", ["21500.00", "16500.00", "0"])
def test_only_what_the_devices_line_still_carries_is_credited(
    monkeypatch, left: str
) -> None:
    made = _credited(monkeypatch)
    invoice = _invoiced(monkeypatch, left)
    device_charge.CHARGING.take_back(_ctx(_Db()), _drafted())
    assert made == ([(invoice, Decimal(left))] if Decimal(left) else [])


@pytest.mark.parametrize("left", ["21500.00", "0"])
def test_a_line_with_nothing_left_no_longer_stands(monkeypatch, left: str) -> None:
    _invoiced(monkeypatch, left)
    stands = device_charge.CHARGING.stands(_ctx(_Db()), _drafted())
    assert stands is bool(Decimal(left))


def test_an_issued_draft_billing_knows_nothing_of_is_left_to_a_person(
    monkeypatch,
) -> None:
    made = _credited(monkeypatch)
    draft = SimpleNamespace(invoice_id=uuid4(), id=uuid4(), status="issued")
    db = _Db(line=object(), draft=draft)
    with pytest.raises(ActionRefused):
        device_charge.CHARGING.take_back(_ctx(db), _drafted())
    assert made == []


def test_a_prepaid_charge_not_yet_invoiced_needs_no_credit(monkeypatch) -> None:
    made = _credited(monkeypatch)
    monkeypatch.setattr(
        device_charge,
        "charge_state",
        lambda db, tenant, key: SimpleNamespace(state="waiting"),
    )
    monkeypatch.setattr(device_charge, "_key", lambda row: None)
    row = SimpleNamespace(charge_ref="charge", charge_account=uuid4())
    device_charge.CHARGING.take_back(_ctx(_Db()), row)
    assert made == []


@pytest.mark.parametrize(
    "said",
    [
        {},  # nothing set, and no cost on the item
        {"amount": "100"},  # no currency
        {"amount": "100", "currency": "NGN"},  # no tax category
        {"amount": "-1", "currency": "NGN", "tax": "standard"},
    ],
)
def test_no_price_without_amount_currency_and_tax(monkeypatch, said) -> None:
    by_key = {
        device_charge.DEVICE_CHARGE.key: said.get("amount", ""),
        device_charge.DEVICE_CHARGE_CURRENCY.key: said.get("currency", ""),
        device_charge.DEVICE_CHARGE_TAX.key: said.get("tax", ""),
    }
    monkeypatch.setattr(
        device_charge, "_said", lambda db, tenant, spec: by_key.get(spec.key)
    )
    monkeypatch.setattr(device_charge, "_cost", lambda db, tenant, serial: None)
    with pytest.raises(ActionRefused):
        device_charge.CHARGING.price(_ctx(_Db()), "SN1", str(uuid4()))


@pytest.mark.parametrize(
    ("state", "stands"),
    [("waiting", True), ("paid", True), ("withdrawn", False), ("taken_back", False)],
)
def test_a_charge_taken_back_elsewhere_no_longer_stands(
    monkeypatch, state: str, stands: bool
) -> None:
    monkeypatch.setattr(
        device_charge,
        "charge_state",
        lambda db, tenant, key: SimpleNamespace(state=state),
    )
    monkeypatch.setattr(device_charge, "_key", lambda row: None)
    row = SimpleNamespace(charge_ref="charge", charge_account=uuid4())
    assert device_charge.CHARGING.stands(_ctx(_Db()), row) is stands


@pytest.mark.parametrize("status", ["draft", "withdrawn"])
def test_a_draft_given_up_no_longer_stands(status: str) -> None:
    draft = SimpleNamespace(invoice_id=None, id=uuid4(), status=status)
    db = _Db(line=object(), draft=draft)
    stands = device_charge.CHARGING.stands(_ctx(db), _drafted())
    assert stands is (status == "draft")
