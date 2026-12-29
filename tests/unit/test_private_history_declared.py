"""Private staff and pay fields are never held by the history."""

from __future__ import annotations

import pytest
from dotmac_banking import models as banking
from dotmac_kernel.audit_columns import is_private, withheld
from dotmac_money_flows import pay_back as _pay_back  # noqa: F401 - declares the kind
from dotmac_money_flows.pay_back_models import CreditPayBack
from dotmac_payables import records as payables
from dotmac_payroll import models as pay_models
from dotmac_payroll import records as pay_records
from dotmac_people import records as staff


@pytest.mark.parametrize(
    ("model", "columns"),
    [
        (staff.Dependant, ("name", "relation", "phone", "born_on")),
        (staff.EmployeePrivate, ("nationality", "tax_secret_sealed")),
        (staff.Suspension, ("explanation",)),
        (pay_records.AgreedAmount, ("amount",)),
        (pay_records.PayAccount, ("account_name", "bank_code")),
        (pay_records.Loan, ("principal", "purpose", "written_off")),
        (pay_records.PayPart, ("amount",)),
        (pay_models.PayrollPayment, ("amount", "unused")),
        (staff.HourRate, ("rate",)),
        (payables.SupplierBankAccount, ("account_name", "bank_code")),
        (banking.BankFileLine, ("bank_code",)),
        (banking.AccountConfirmation, ("bank_code", "number_end")),
        (CreditPayBack, ("bank_code", "number_end")),
    ],
)
def test_private_columns_are_withheld(model: type, columns: tuple[str, ...]) -> None:
    table = model.__table__  # type: ignore[attr-defined]
    assert all(is_private(table.c[name]) for name in columns)


def test_an_older_line_is_withheld_by_the_declaration_of_today() -> None:
    # the reader asks what is declared now, not what was so when the line was written
    table = pay_models.PayrollPayment.__table__
    name = table.fullname  # type: ignore[attr-defined]
    assert withheld(name, "amount", unknown=False)
