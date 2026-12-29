"""What finance sets for invoices: the number series, what the tax rules call a
charge and when they see it, and how a customer is told to pay."""

from __future__ import annotations

from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    Use,
    currency,
    flag,
    kept,
    kind,
    none,
    text,
)
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_billing.models import SCHEMA

SETUP_READ: Final = "billing.invoice_setup.read"
SETUP_CHANGE: Final = "billing.invoice_setup.change"
#: Where customers are told to send money (``typed_bank``).
DETAILS_CHANGE: Final = "billing.invoice_bank_details.change"
#: One table: which account an invoice in a currency is paid into.
INVOICE_SETUP_TABLES: Final = ("invoice_payment_choices",)


def _setting(key: str, default: str, label: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=SettingDomain("billing"),
        key=key,
        value_type=SettingValueType("string"),
        default=default,
        label=label,
    )


INVOICE_SERIES: Final = _setting(
    "invoice_series", "billing.invoice", "Number series of invoices"
)
FACT_KIND: Final = _setting(
    "invoice_fact_kind", "sale", "What the tax rules call a charge"
)
BASIS: Final = _setting("invoice_tax_basis", "invoice", "When the tax rules see it")
SPECS: Final = (INVOICE_SERIES, FACT_KIND, BASIS)


def _off_only_without_tax(db: Any, tenant_id: Any, value: object) -> None:
    from dotmac_billing.documents import taxes  # it imports this

    if value is False and taxes() is not None:
        raise ValueError("The tax module answers here: this can't be switched off.")


#: The one VAT switch, read only where no tax module answers
#: (``documents.untaxed``).
CHARGES_VAT: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("billing"),
    key="company_charges_vat",
    value_type=SettingValueType("boolean"),
    default=True,
    label="The company charges VAT: its invoices need its tax number",
    description="Switched off, where no tax module runs, every line is exempt.",
    write_check=_off_only_without_tax,
)
register_specs([*SPECS, CHARGES_VAT])


class InvoicePayment(Record):
    """How a customer is told to pay an invoice in one currency: into an account
    marked to be shown; where no module offers accounts, into the typed one; or
    in cash; with none of these, only online, where a payment can be made.

    The form makes the row with its currency alone and nothing changes it: which
    account or cash is written by ``typed_bank`` only."""

    __tablename__ = "invoice_payment_choices"
    __kind__ = kind(
        "invoice_payment",
        "Way to pay",
        plural="Ways to pay",
        no_own_fields="money on its way",
        read=SETUP_READ,
        change=SETUP_CHANGE,
        lifecycle=none("in use"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="currency_code",
        ends=kept("Money received."),
        never_from_file="It names the account customers are told to pay into.",
        unrecorded=("account_number",),
    )
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "currency_code", name="uq_invoice_payment_choices_currency"
        ),
        {"schema": SCHEMA},
    )

    currency_code: Mapped[str] = currency(
        "Currency", uses=Use.LIST | Use.PAGE | Use.SORT | Use.CREATE
    )
    # this and what follows: the presses of ``typed_bank`` only, no form, no file
    account_code: Mapped[str | None] = text(
        "Bank account (name on our lists)", 60, uses=Use.LIST | Use.PAGE
    )
    cash: Mapped[bool] = flag("Paid in cash", False, uses=Use.LIST | Use.PAGE)
    bank_name: Mapped[str | None] = text("Typed bank", 160, uses=Use.LIST | Use.PAGE)
    account_name: Mapped[str | None] = text(
        "Typed account name", 160, uses=Use.LIST | Use.PAGE
    )
    number_end: Mapped[str | None] = text(
        "Typed number ends in", 4, uses=Use.LIST | Use.PAGE
    )
    #: Printed on the invoices; on no page or list of its own.
    account_number: Mapped[str | None] = mapped_column(sa.String(34))


__all__ = [
    "BASIS",
    "CHARGES_VAT",
    "DETAILS_CHANGE",
    "FACT_KIND",
    "INVOICE_SERIES",
    "INVOICE_SETUP_TABLES",
    "SETUP_CHANGE",
    "SETUP_READ",
    "SPECS",
    "InvoicePayment",
]
