"""The reference transaction as one road of presses: company and clerk,
customer, invoice, receipt, the same receipt again, reversal, credit.

Each step is a button of a person hired from the standard pack. Nothing here
says which modules run: a walk composes its application (FC01, or the
continuous case over Sub and ERP later) and presses the same road.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from dotmac_billing import money_buttons, still_to_pay
from dotmac_billing.models import BillingDocument, ConfirmedSettlement
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from sqlalchemy import func, select

from tests.scenarios.journey import (
    Acting,
    Held,
    act,
    broken_off,
    carry_out,
    kind,
    make,
)
from tests.scenarios.selling import _account, _customer, _terms, an_area

if TYPE_CHECKING:
    from tests.scenarios.people import Cast

CLERK = ("money clerk", "receivables_clerk")
HEAD = ("head of finance", "head_of_finance")
_CARE = ("care", "agent")
_ADMIN = ("administrator", "admin")


REFERENCE_USED = "billing.money.reference_used"


def said(ctx: ListContext, domain: str, key: str, value: str) -> None:
    upsert_by_key(ctx.db, SettingDomain(domain), key, value, tenant_id=ctx.tenant_id)


def company_and_clerk(cast: Cast) -> None:
    """Steps 1 and 2: the company's details and the people. Before anything is
    switched off: the pack gives rights of every module."""
    # it signs in at the example company's browser, which a small application lacks
    from tests.scenarios.invoiced import company_details

    for who in (CLERK, HEAD, _CARE, _ADMIN):
        cast.hired(*who)
    company_details(cast)


def customer_after_use(
    cast: Acting, held: Held, key: str, *, contract: str = "postpaid"
) -> None:
    """Step 3: one customer with a billing account, who pays after use unless
    ``contract`` says "prepaid"."""
    held.ids["contract_type"] = contract
    with cast.acting(*_ADMIN) as ctx:
        said(ctx, "display", "country", "NG")
        an_area(ctx, held, key)
    with cast.acting(*HEAD) as ctx:
        _terms(ctx, held, f"{key}:terms")
    with cast.acting(*_CARE) as ctx:
        _customer(ctx, held, f"{key}:customer", area=held.ids["area"])
    with cast.acting(*CLERK) as ctx:
        _account(ctx, held, f"{key}:account")


def way_to_pay(cast: Acting, held: Held, key: str, number: str = "0123456789") -> None:
    """Typed bank details, where no Banking answers."""
    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:way",
            "way_to_pay",
            "invoice_payment",
            given={"currency_code": "NGN"},
        )
    with cast.acting(*HEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:details",
            "way_to_pay",
            "invoice_payment",
            "set_bank_details",
            values={
                "new_bank": "Made-up Bank",
                "new_name": "Made-up Company",
                "new_number": number,
                "why": "Where customers pay us",
            },
        )


def draft(
    cast: Acting,
    held: Held,
    key: str,
    name: str = "draft",
    *,
    with_vat: bool = False,
) -> None:
    """A draft of 100,000; ``with_vat``: the price holds the VAT."""
    with cast.acting(*CLERK) as ctx:
        make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "invoice_draft",
            given={
                "billing_account_id": held.ids["account_of_customer"],
                "note": "Typed by hand",
                "invoice_date": "",
                "due_date": "",
                "series_code": "",
            },
            lines={
                "invoice_draft_line": [
                    {
                        "what_for": "installation",
                        "description": "Work done",
                        "quantity": "1",
                        "price": "100000.00",
                        "discount": "",
                        "tax_category": "std",
                        "price_includes_tax": "true" if with_vat else "false",
                        "period_from": "",
                        "period_to": "",
                    }
                ]
            },
        )


def issue(cast: Acting, held: Held, key: str, name: str = "draft") -> str:
    """Step 4: issues the draft; gives the invoice's id."""
    with cast.acting(*CLERK) as ctx:
        act(ctx, held, f"{key}:issue:{name}", name, "invoice_draft", "issue")
    with cast.acting(*CLERK) as ctx:
        row = ctx.db.get(kind("invoice_draft").model, UUID(held.ids[name]))
        assert row.status == "issued" and row.invoice_id is not None
        return str(row.invoice_id)


def invoice_of(cast: Acting, invoice_id: str) -> tuple[str, Decimal, Decimal]:
    """(number, total, VAT)."""
    with cast.acting(*CLERK) as ctx:
        row = ctx.db.get(BillingDocument, UUID(invoice_id))
        return row.document_number, row.grand_total, row.tax_total


def outstanding(cast: Acting, invoice_id: str) -> Decimal:
    with cast.acting(*CLERK) as ctx:
        return still_to_pay(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            document_id=UUID(invoice_id),
        ).amount


def receipts(cast: Acting) -> int:
    with cast.acting(*CLERK) as ctx:
        return ctx.db.scalar(
            select(func.count())
            .select_from(ConfirmedSettlement)
            .where(ConfirmedSettlement.tenant_id == ctx.tenant_id)
        )


def receive(
    cast: Acting,
    held: Held,
    key: str,
    number: str,
    reference: str,
    amount: str = "40000",
    said: dict[str, str] | None = None,
) -> str:
    """Steps 5 and 6: "Record a payment" for one invoice; gives the payment's
    id. The same reference again is refused by the press."""
    with cast.acting(*CLERK) as ctx:
        carry_out(
            ctx,
            kind("billing_account").model,
            "record_payment",
            UUID(held.ids["account_of_customer"]),
            key=key,
            values={
                "amount": amount,
                "paid_on": ctx.now.date().isoformat(),
                "reference": reference,
                "paid_into": "not known",
                "invoice_number": number,
                **(said or {}),
            },
        )
        return str(
            ctx.db.scalar(
                select(ConfirmedSettlement.id).where(
                    ConfirmedSettlement.tenant_id == ctx.tenant_id,
                    ConfirmedSettlement.source_settlement_key == reference,
                )
            )
        )


class ReferenceUsed(ActionRefused):
    """The product refused for `REFERENCE_USED`, and for nothing else."""


@contextmanager
def receipt_broken_off() -> Iterator[None]:
    """The block's one "Record a payment" broken off after every write of its
    save, then kept, then sent once more. That last one the product refuses: the
    payment just kept has its bank reference. Only that refusal is taken, and it
    has to come."""
    real = money_buttons.receive_by_hand
    came: list[str] = []

    def saying_why(*args: Any, **more: Any) -> None:
        try:
            real(*args, **more)
        except ActionRefused as refusal:
            if refusal.reason != REFERENCE_USED:
                raise
            came.append(refusal.reason)
            raise ReferenceUsed(refusal.reason) from refusal

    with (
        planted(money_buttons, "receive_by_hand", saying_why),
        broken_off(
            money_buttons,
            "receive_by_hand",
            lambda args, kwargs: True,
            refused=(ReferenceUsed,),
        ),
    ):
        yield
    assert came == [REFERENCE_USED], came


def pressed_bare(
    ctx: ListContext,
    code: str,
    action: str,
    record_id: str,
    values: dict[str, str],
    *,
    key: str,
) -> None:
    """The action's own road on the record as it stands, without the walk's look
    at what the form draws: for a press the product itself must refuse."""
    spec = kind(code).kind.declared.spec
    version = spec.version
    seen = (
        None
        if version is None or version.read is None
        else version.read(ctx, record_id)
    )
    run_action(ctx, spec, action, record_id, values, seen, key=key)


def reverse(cast: Acting, key: str, payment: str) -> None:
    """Step 7: the bank sent the money back."""
    with cast.acting(*HEAD) as ctx:
        carry_out(
            ctx,
            ConfirmedSettlement,
            "bounced",
            UUID(payment),
            key=key,
            values={"why": "The bank sent it back"},
        )


def credit(cast: Acting, who: tuple[str, str], key: str, invoice_id: str) -> None:
    """A credit of 10,000 linked to the invoice."""
    with cast.acting(*who) as ctx:
        carry_out(
            ctx,
            BillingDocument,
            "credit",
            UUID(invoice_id),
            key=key,
            values={"amount": "10000", "why": "Part of the work was not done"},
        )


def credit_note(cast: Acting, invoice_id: str) -> tuple[Decimal, Decimal]:
    """(total, VAT) of the one credit linked to the invoice."""
    with cast.acting(*CLERK) as ctx:
        note = ctx.db.scalars(
            select(BillingDocument).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.credits_document_id == UUID(invoice_id),
            )
        ).one()
        return note.grand_total, note.tax_total
