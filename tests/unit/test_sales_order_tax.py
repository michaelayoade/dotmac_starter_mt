"""Quotes and orders ask tax with the customer; a person agrees a changed total."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_billing import DocumentsRefused
from dotmac_kernel.doctype_resource import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import billed, definitions


def _asked(monkeypatch: pytest.MonkeyPatch, refusal: str | None) -> Decimal | None:
    def tax_on(db: object, **given: object) -> tuple[object, object, object]:
        if refusal:
            raise DocumentsRefused(refusal, "no")
        return None, SimpleNamespace(amount=Decimal("0.00")), None

    monkeypatch.setattr(billed, "tax_on", tax_on)
    monkeypatch.setattr(billed, "resolve", lambda *a, **k: "goods")
    return billed._tax_of(
        None, UUID(int=1), Decimal("10000.00"), "NGN", date(2026, 12, 27), None
    )


def test_an_exempt_customer_is_quoted_no_tax(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _asked(monkeypatch, None) == Decimal("0.00")


def test_tax_not_set_up_leaves_the_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _asked(monkeypatch, "tax_category_unmapped") is None


def test_a_treatment_that_cannot_apply_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ActionRefused):
        _asked(monkeypatch, "tax_treatment")


#: a charge with no invoice yet takes the new tax; an invoiced line keeps it
_WAITING = SimpleNamespace(invoice_id=None)
_INVOICED = SimpleNamespace(invoice_id=UUID(int=9))


@pytest.mark.parametrize(
    ("now", "held", "changed"),
    [
        (Decimal("0.00"), None, 1),
        (Decimal("750.00"), None, 0),
        (Decimal("0.00"), _WAITING, 1),
        (Decimal("0.00"), _INVOICED, 0),
    ],
)
def test_only_a_line_whose_tax_differs_is_listed(
    monkeypatch: pytest.MonkeyPatch, now: Decimal, held: object, changed: int
) -> None:
    line = SimpleNamespace(amount=Decimal("10750.00"), tax_amount=Decimal("750.00"))
    order = SimpleNamespace(currency="NGN", customer_ref=UUID(int=2))
    monkeypatch.setattr(billed, "_chargeable", lambda *a: [line])
    monkeypatch.setattr(
        billed, "charge_state", stand_in(billed.charge_state, lambda *a: held)
    )
    monkeypatch.setattr(billed, "_tax_of", lambda *a: now)
    found = billed._tax_changes(None, UUID(int=1), order, date(2026, 12, 27))
    assert len(found) == changed


def _line(position: int, tax: Decimal) -> SimpleNamespace:
    return SimpleNamespace(
        id=UUID(int=10 + position),
        status="open",
        tax_amount=tax,
        amount=Decimal("10000.00") + tax,
    )


@pytest.mark.parametrize(
    ("was", "now", "invoiced", "wrote", "waits", "total"),
    [
        (Decimal("750.00"), Decimal("0.00"), 0, True, None, "20000.00"),
        (Decimal("0.00"), Decimal("750.00"), 0, False, "raised", "20000.00"),
        # one line invoiced keeps its tax, the open one takes the new one
        (Decimal("750.00"), Decimal("0.00"), 1, True, None, "20750.00"),
        (Decimal("750.00"), Decimal("0.00"), 2, False, "invoiced", "21500.00"),
    ],
)
def test_a_lower_total_is_written_and_a_higher_one_waits(
    monkeypatch: pytest.MonkeyPatch,
    was: Decimal,
    now: Decimal,
    invoiced: int,
    wrote: bool,
    waits: str | None,
    total: str,
) -> None:
    lines = [_line(1, was), _line(2, was)]
    done = {str(line.id) for line in lines[:invoiced]}
    order = SimpleNamespace(
        id=UUID(int=4),
        status="confirmed",
        currency="NGN",
        customer_ref=UUID(int=2),
        lines=lines,
        tax_total=was * 2,
        total=sum(line.amount for line in lines),
        tax_waits=None,
    )
    ctx = SimpleNamespace(tenant_id=UUID(int=1), now=None)
    monkeypatch.setattr(billed, "company_day", lambda *a: date(2026, 12, 27))
    monkeypatch.setattr(billed, "bills_itself", lambda *a: False)
    monkeypatch.setattr(billed, "_charge_key", lambda line: str(line.id))
    monkeypatch.setattr(
        billed,
        "charge_state",
        lambda _db, _tenant, key: _INVOICED if key in done else None,
    )
    monkeypatch.setattr(billed, "_tax_of", lambda *a: now)
    monkeypatch.setattr(definitions, "TOTAL_CHANGED", [])
    monkeypatch.setattr(billed, "write_audit_event", lambda *a, **k: None)
    db = SimpleNamespace(flush=lambda: None)
    assert billed._check_tax(db, ctx, order) is wrote
    assert order.tax_waits == waits
    assert order.total == Decimal(total)


@pytest.mark.parametrize(("raised", "refused"), [(True, True), (False, False)])
def test_a_total_that_rises_needs_how_the_customer_agreed(
    monkeypatch: pytest.MonkeyPatch, raised: bool, refused: bool
) -> None:
    now = Decimal("750.00") if raised else Decimal("0.00")
    was = Decimal("0.00") if raised else Decimal("750.00")
    line = SimpleNamespace(tax_amount=was, amount=Decimal("10000.00") + was)
    order = SimpleNamespace(
        id=UUID(int=4),
        status="confirmed",
        tax_total=was,
        total=line.amount,
        tax_waits="raised",
    )
    db = SimpleNamespace(scalar=lambda _q: order, flush=lambda: None)
    ctx = SimpleNamespace(
        db=db, tenant_id=UUID(int=1), now=None, actor=SimpleNamespace(id=UUID(int=3))
    )
    monkeypatch.setattr(definitions, "write_audit_event", lambda *a, **k: None)
    monkeypatch.setattr(definitions, "TAX_CHANGES", [lambda *a: [(line, now)]])
    monkeypatch.setattr(definitions, "company_day", lambda *a: date(2026, 12, 27))
    monkeypatch.setattr(definitions, "confirm_worked", lambda *a: None)
    monkeypatch.setattr(definitions, "TOTAL_CHANGED", [])
    values = {"why": "rate"}
    if refused:
        with pytest.raises(ActionRefused):
            definitions._agree_tax(ctx, order.id, values)
    else:
        definitions._agree_tax(ctx, order.id, values)
    assert (order.tax_total == was) is refused
