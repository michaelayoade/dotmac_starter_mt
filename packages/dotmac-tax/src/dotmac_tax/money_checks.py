"""VAT that no return holds (the exceptions page)."""

from __future__ import annotations

from dotmac_kernel.money_checks import MoneyCheck, register_money_checks

from dotmac_tax.models import SCHEMA
from dotmac_tax.sent import own_vat_without_return

register_money_checks(
    MoneyCheck(
        "tax.own_vat_without_return",
        9,
        "tax",
        "tax.settings.manage",
        "Add it to a return of the sending application, then say in tax's "
        "settings up to which day that was done.",
        rows=own_vat_without_return,
        tables=(
            f"{SCHEMA}.tax_determination_sets",
            f"{SCHEMA}.tax_return_lines",
        ),
    ),
)
