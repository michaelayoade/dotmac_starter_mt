"""The tax on a supplier bill line: what goes to the register, what is cost."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import tax_link, tax_on_bills
from dotmac_payables.contracts import InvalidTransition
from dotmac_payables.with_tax import TaxRefused
from dotmac_tax import TaxRuleViolation
from dotmac_tax.service import Refused as TaxSays

CODE = uuid.uuid4()
DAY = date(2026, 12, 27)


def _line(**over):
    said = {
        "line": 1,
        "tax": Decimal("75.00"),
        "tax_code": CODE,
        "tax_not_deductible": False,
        "tax_account": "tax",
        "expense_account": "cost",
        "order_line": None,
        "asset_category_id": None,
    }
    return SimpleNamespace(**(said | over))


def _tax(monkeypatch: pytest.MonkeyPatch, **answers: Callable[..., object]) -> None:
    """Tax answering only these; each refuses what the link's own call would."""
    real = tax_link._Tax()
    told = SimpleNamespace(
        **{name: stand_in(getattr(real, name), said) for name, said in answers.items()}
    )
    monkeypatch.setattr(tax_on_bills, "supplier_tax", lambda: told)


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tax_on_bills, "_deferred", lambda ctx: frozenset({"later"}))
    # half of the tax may be deducted
    _tax(
        monkeypatch,
        deductible=lambda db, *, tax, **_: SimpleNamespace(amount=tax.amount / 2),
    )
    return SimpleNamespace(db=None, tenant_id=uuid.uuid4())


def test_a_taxed_line_says_its_code_or_that_it_is_not_deductible() -> None:
    with pytest.raises(InvalidTransition, match="line 1"):
        tax_on_bills.refuse_unsaid(None, None, [_line(tax_code=None)])
    tax_on_bills.refuse_unsaid(
        None, None, [_line(tax_code=None, tax_not_deductible=True)]
    )
    tax_on_bills.refuse_unsaid(None, None, [_line(tax_code=None, tax=None)])


def test_the_deductible_part_stays_on_the_tax_account(ctx) -> None:
    kept = tax_on_bills.said_on_line(ctx, _line(), DAY, "NGN")

    assert kept["tax_account_ref"] == "tax"
    assert kept["deductible_tax"] == Decimal("37.50")


def test_tax_that_is_not_deductible_is_cost(ctx) -> None:
    kept = tax_on_bills.said_on_line(ctx, _line(tax_not_deductible=True), DAY, "NGN")

    assert kept["tax_account_ref"] == "cost"
    assert kept["deductible_tax"] == 0


def test_partly_deductible_tax_cannot_be_deferred(ctx) -> None:
    with pytest.raises(InvalidTransition, match="deferred"):
        tax_on_bills.said_on_line(ctx, _line(tax_account="later"), DAY, "NGN")


def test_cost_tax_is_refused_on_goods_and_assets(ctx) -> None:
    for line in (
        _line(asset_category_id=uuid.uuid4()),
        _line(tax_not_deductible=True, asset_category_id=uuid.uuid4()),
    ):
        with pytest.raises(InvalidTransition, match="goods or an asset"):
            tax_on_bills.said_on_line(ctx, line, DAY, "NGN")


def test_a_taxed_credit_that_names_no_bill_is_refused(ctx) -> None:
    command = SimpleNamespace(
        lines=(SimpleNamespace(tax_amount=Decimal(30)),), original_invoice_id=None
    )
    with pytest.raises(InvalidTransition, match="names no bill"):
        tax_on_bills.take_off_credit(ctx, command, {})


def test_a_taxed_line_of_a_credit_names_its_bill_line(
    ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        tax_on_bills.service,
        "_invoice_lines",
        stand_in(
            tax_on_bills.service._invoice_lines,
            lambda *_: [SimpleNamespace(line_number=1, deductible_tax=Decimal(75))],
        ),
    )
    command = SimpleNamespace(
        lines=(SimpleNamespace(tax_amount=Decimal(30)),),
        original_invoice_id=uuid.uuid4(),
    )
    with pytest.raises(InvalidTransition, match="which bill line"):
        tax_on_bills.take_off_credit(ctx, command, {})


def test_what_the_register_refuses_is_said_as_the_bill(
    ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise TaxRefused("this tax needs one published rate")

    _tax(monkeypatch, deductible=refuse)
    with pytest.raises(InvalidTransition, match="Line 1: this tax needs"):
        tax_on_bills.said_on_line(ctx, _line(), DAY, "NGN")


def test_a_refusal_of_tax_is_said_and_its_fault_is_not() -> None:
    with pytest.raises(TaxRefused, match="no rate for this day"):
        with tax_link._said():
            raise TaxSays("no rate for this day")
    with pytest.raises(TaxRuleViolation, match="fault: ") as kept:
        with tax_link._said():
            raise TaxRuleViolation("fault: a line without a source")
    assert not isinstance(kept.value, TaxRefused)


def test_a_foreign_bill_is_registered_at_its_rate(
    ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    put: list = []
    monkeypatch.setattr(tax_on_bills, "company_currency", lambda *_: "NGN")
    _tax(monkeypatch, record=lambda db, **kw: put.append(kw["charged"]))
    ctx.now = None

    tax_on_bills._record(
        ctx,
        source_ref="payables.supplier_bill_line:x",
        tax_code_id=CODE,
        day=DAY,
        code="USD",
        base=Decimal("100.00"),
        tax=Decimal("7.50"),
        rate=Decimal("1500.000000"),
        evidence="SB-1",
        counterparty=None,
    )

    assert put[0].base.amount == Decimal("150000.00")
    assert put[0].tax.amount == Decimal("11250.00")
    assert put[0].tax.currency.code == "NGN"


@dataclass(frozen=True)
class _CreditLine:
    tax_amount: Decimal
    quantity: Decimal = Decimal(1)
    unit_price: Decimal = Decimal(100)
    tax_account_ref: str | None = None
    deductible_tax: Decimal | None = None


@dataclass(frozen=True)
class _Credit:
    lines: tuple[_CreditLine, ...]
    original_invoice_id: uuid.UUID
    number: str = "CN-1"
    currency_code: str = "NGN"
    credit_date: date = DAY


def test_two_credit_lines_on_one_bill_line_are_taken_out_once(
    ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    of = SimpleNamespace(
        id=uuid.uuid4(),
        line_number=1,
        deductible_tax=Decimal(50),
        tax_account_ref="tax",
    )
    monkeypatch.setattr(
        tax_on_bills.service,
        "_invoice_lines",
        stand_in(tax_on_bills.service._invoice_lines, lambda *_: [of]),
    )
    monkeypatch.setattr(tax_on_bills, "company_currency", lambda *_: "NGN")
    asked: list[Decimal] = []

    def take(db, *, tax, **_: object):
        asked.append(tax.amount)
        return SimpleNamespace(amount=tax.amount / 2)

    _tax(monkeypatch, take_back_part=take)
    ctx.now = None
    credit = _Credit(
        (_CreditLine(Decimal("30.00")), _CreditLine(Decimal("10.00"))), uuid.uuid4()
    )

    said = tax_on_bills.take_off_credit(ctx, credit, {1: 1, 2: 1})

    assert asked == [Decimal("40.00")]
    assert [x.deductible_tax for x in said.lines] == [Decimal(15), Decimal(5)]


def test_a_held_line_without_a_tax_code_is_not_booked(
    ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No page can make such a line: the register's own refusal."""
    line = SimpleNamespace(
        line_number=1,
        deductible_tax=None,
        tax_account_ref="later",
        tax_amount=Decimal("7.50"),
        tax_code_id=None,
    )
    monkeypatch.setattr(
        tax_on_bills.service,
        "_invoice_lines",
        stand_in(tax_on_bills.service._invoice_lines, lambda *_: [line]),
    )
    with pytest.raises(InvalidTransition, match="Say the tax code of line 1"):
        tax_on_bills.register(ctx, SimpleNamespace(id=uuid.uuid4()))
