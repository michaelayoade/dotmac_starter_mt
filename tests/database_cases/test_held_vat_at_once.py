"""VAT held until paid, with two people pressing at once. Written, never run.

- the same payment paid twice at once is paid once and claimed once;
- D-1290. The two saves: a supplier payment that claims held VAT (payables
  ``bills._record``) and the filing of that month's tax return
  (``file_tax_return``, which then books on the account the VAT is claimed on,
  ``clearing.book_at_filing``). The order of locks of both: payables rows, then
  every tax filing period, then ledger accounts. Filing takes no payables row.
  Before, the payment locked the VAT account and then asked for the period
  while filing held the period and asked for the account.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.contracts import SavePostingRules
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_config import save_posting_rules
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_tax import returns
from dotmac_tax.books import (
    RETURN_KEY,
    TAX_INPUT,
    TAX_OWED,
    TAX_TO_RECEIVE,
    catalogue_data,
)
from dotmac_tax.models import TaxReturn
from dotmac_tax.service import TaxConflict
from dotmac_tax.settings import RETURN_NEEDS_APPROVAL, RETURN_SECOND_PERSON
from sqlalchemy import event, select

from tests.database_cases.shared import Press, at_once, every_right, needs
from tests.scenarios import roles
from tests.scenarios.books import _NoTaxKeys
from tests.scenarios.held_vat import (
    agrees,
    back,
    books_say,
    claims,
    hold_tax,
    june_bill,
    on,
    pay,
    prepare_payment,
    set_up,
    vat_period,
)
from tests.scenarios.journey import Held, act, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP, TAX_OFFICER
from tests.scenarios.supplying import by_hand
from tests.scenarios.test_held_supplier_vat import (
    AHEAD,
    CREDIT_UNDOER,
    _credit,
    paid_ahead,
)


def _ready(cast: Cast) -> tuple[Held, str]:
    needs("payables", "tax", "accounting")
    every_right(cast)
    held = Held()
    key = f"walk:{held.run}"
    set_up(cast, held, key)
    hold_tax(cast, held, key)
    june_bill(cast, held, key)
    return held, key


def _paying(held: Held, key: str, name: str, payment: str = "first") -> Press:
    def work(ctx: object) -> None:
        said = by_hand(ctx, held, payment)  # type: ignore[arg-type]
        act(ctx, held, key, payment, "supplier_payment", "pay", values=said)  # type: ignore[arg-type]

    return Press(name, frozenset(roles.PAY_SUPPLIER), work)


def test_one_payment_pressed_twice_at_once_claims_once(cast: Cast) -> None:
    held, key = _ready(cast)
    prepare_payment(cast, held, key, "first", "53.75", on(7, 10))
    first, second, waited = at_once(
        cast,
        _paying(held, f"{key}:pay:one", "payer"),
        _paying(held, f"{key}:pay:two", "other payer"),
    )
    assert waited
    assert first.error is None
    assert second.error is not None
    agrees(cast, held, "3.75", "3.75")
    assert claims(cast, held) == [(on(7, 10), Decimal("3.75"))]


def _july_return(cast: Cast, held: Held, key: str) -> UUID:
    """July's return, prepared, with a claim of 3.75 in it: filing it books on
    the account the VAT is claimed on. A second payment waits to be paid."""
    pay(cast, held, key, "first", "53.75", on(7, 5))
    prepare_payment(cast, held, key, "second", "53.75", on(7, 10))
    with cast.staff("setup", SETUP) as ctx:
        for spec in (RETURN_SECOND_PERSON, RETURN_NEEDS_APPROVAL):
            upsert_by_key(
                ctx.db, spec.domain, spec.key, "false", tenant_id=ctx.tenant_id
            )
        catalogues = RoleCatalogueRegistry()
        catalogues.register(RoleCatalogue.from_data(catalogue_data()))
        rules = {
            role: {RETURN_KEY: {"*": held.ids[f"own:{name}"]}}
            for role, name in (
                (TAX_INPUT, "vat_in"),
                (TAX_TO_RECEIVE, "ahead"),
                (TAX_OWED, "owed"),
            )
        }
        save_posting_rules(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=SavePostingRules("tax", rules, "walk", ctx.actor_id),
            catalogues=catalogues,
            tax_keys=_NoTaxKeys(),
            idempotency_key=f"{key}:tax-rules",
            idempotency_expires_at=None,
        )
    period = vat_period(cast, held, 7, 31)
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        returns.make_return(ctx, period, {})
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        made = ctx.db.scalars(
            select(TaxReturn.id).where(TaxReturn.obligation_id == period)
        ).one()
        carry_out(ctx, TaxReturn, "prepare", made, key=f"{key}:prepare")
    return made


def _filing(made: UUID, key: str) -> Press:
    def file(ctx: object) -> None:
        carry_out(ctx, TaxReturn, "file", made, key=f"{key}:file")  # type: ignore[arg-type]

    return Press("tax officer", TAX_OFFICER, file)


def _claimed(cast: Cast, held: Held, second_on: date) -> None:
    assert claims(cast, held) == [
        (on(7, 5), Decimal("3.75")),
        (second_on, Decimal("3.75")),
    ]


def test_the_filing_first_and_the_payment_waits(cast: Cast) -> None:
    held, key = _ready(cast)
    made = _july_return(cast, held, key)
    filing, paying, waited = at_once(
        cast,
        _filing(made, key),
        _paying(held, f"{key}:pay", "payer", "second"),
    )
    assert waited, "the payment did not wait for the filing"
    assert filing.error is None and paying.error is None
    # filed: 3.75 left the claim account; the second claim is August's
    assert books_say(cast, held) == (Decimal(0), Decimal("3.75"))
    _claimed(cast, held, on(8, 1))


def test_the_payment_first_and_the_filing_waits(cast: Cast) -> None:
    held, key = _ready(cast)
    made = _july_return(cast, held, key)
    paying, filing, waited = at_once(
        cast,
        _paying(held, f"{key}:pay", "payer", "second"),
        _filing(made, key),
    )
    assert waited, "the filing did not wait for the payment"
    assert paying.error is None
    assert "arrived since the report was made" in str(filing.error)
    agrees(cast, held, "0", "7.50")
    _claimed(cast, held, on(7, 10))


def test_a_claim_older_than_the_report_but_not_in_it_stops_the_filing(
    cast: Cast,
) -> None:
    """D-1293: the payment is saved after the report was made and carries an
    earlier moment; only the report's lines tell."""
    held, key = _ready(cast)
    made = _july_return(cast, held, key)
    with cast.staff("payer", frozenset(roles.PAY_SUPPLIER)) as ctx:
        ctx = replace(ctx, now=ctx.now - timedelta(hours=1))
        said = by_hand(ctx, held, "second")
        act(ctx, held, f"{key}:pay", "second", "supplier_payment", "pay", values=said)
    with pytest.raises(TaxConflict, match="arrived since the report was made"):
        _filed(cast, made, key)


def _filed(cast: Cast, made: UUID, key: str) -> None:
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        _filing(made, key).work(ctx)


def _periods_first(cast: Cast, work: object) -> None:
    """``work()`` asks for the filing periods before it asks for an account."""
    said: list[str] = []

    def heard(_c: object, _cur: object, statement: str, *_rest: object) -> None:
        said.append(statement)

    event.listen(cast.engine, "before_cursor_execute", heard)
    try:
        work()  # type: ignore[operator]
    finally:
        event.remove(cast.engine, "before_cursor_execute", heard)

    def first_lock(table: str) -> int:
        return next(
            n for n, text in enumerate(said) if table in text and " FOR " in text
        )

    assert first_lock("tax_filing_obligations") < first_lock("mod_accounting.accounts")


def test_a_payment_holds_the_periods_before_it_locks_an_account(cast: Cast) -> None:
    held, key = _ready(cast)
    prepare_payment(cast, held, key, "first", "53.75", on(7, 10))
    vat_period(cast, held, 7, 31)

    def work() -> None:
        with cast.staff("payer", frozenset(roles.PAY_SUPPLIER)) as ctx:
            said = by_hand(ctx, held, "first")
            act(
                ctx, held, f"{key}:pay", "first", "supplier_payment", "pay", values=said
            )

    _periods_first(cast, work)


BILL_UNDOER = frozenset(
    {"payables.supplier_bill.read", "payables.supplier_bill.reverse"}
)


def _use(held: Held, key: str, action: str, name: str = "buyer") -> Press:
    def work(ctx: object) -> None:
        act(
            ctx,  # type: ignore[arg-type]
            held,
            key,
            "use",
            "supplier_advance_use",
            action,
            values=back("Wrong bill") if action == "reverse" else None,
        )

    return Press(name, AHEAD, work)


def _bill_reversal(held: Held, key: str) -> Press:
    def work(ctx: object) -> None:
        act(
            ctx,  # type: ignore[arg-type]
            held,
            key,
            "bill",
            "supplier_bill",
            "reverse",
            values=back("Wrong bill"),
        )

    return Press("bill undoer", BILL_UNDOER, work)


def _pressed(cast: Cast, press: Press) -> None:
    with cast.staff(press.name, press.rights) as ctx:
        press.work(ctx)


def test_an_advance_taken_off_and_put_back_hold_the_periods_first(cast: Cast) -> None:
    """D-1315."""
    held, key = _ready(cast)
    paid_ahead(cast, held, key)
    vat_period(cast, held, 7, 31)
    _periods_first(cast, lambda: _pressed(cast, _use(held, f"{key}:apply", "apply")))
    _periods_first(cast, lambda: _pressed(cast, _use(held, f"{key}:back", "reverse")))
    agrees(cast, held, "7.50", "0")


def test_a_bill_taken_back_holds_the_periods_first(cast: Cast) -> None:
    held, key = _ready(cast)
    vat_period(cast, held, 7, 31)
    _periods_first(
        cast, lambda: _pressed(cast, _bill_reversal(held, f"{key}:bill:reverse"))
    )
    agrees(cast, held, "0", "0")


def test_a_credit_taken_back_holds_the_periods_first(cast: Cast) -> None:
    held, key = _ready(cast)
    pay(cast, held, key, "first", "107.50", on(7, 10))
    _credit(cast, held, key, "credit", on(10, 5))
    vat_period(cast, held, 10, 31)

    def work() -> None:
        with cast.staff("credit undoer", CREDIT_UNDOER) as ctx:
            act(
                ctx,
                held,
                f"{key}:credit:reverse",
                "credit",
                "supplier_credit",
                "reverse",
                values=back("Wrong bill"),
            )

    _periods_first(cast, work)


def test_an_advance_and_a_cancellation_of_one_bill_at_once(cast: Cast) -> None:
    """D-1315: the second waits for the first and is told, not stopped."""
    held, key = _ready(cast)
    paid_ahead(cast, held, key)
    applying, cancelling, waited = at_once(
        cast,
        _use(held, f"{key}:apply", "apply"),
        _bill_reversal(held, f"{key}:bill:reverse"),
    )
    assert waited
    assert applying.error is None
    assert "reverse what paid or settled this bill first" in str(cancelling.error)
    agrees(cast, held, "3.75", "3.75")
