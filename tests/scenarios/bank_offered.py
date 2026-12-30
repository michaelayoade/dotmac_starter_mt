"""The company's bank account, shown to customers who pay by transfer, and a
statement line arriving on it. Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from dotmac_banking.customer_accounts import RIGHT as CUSTOMER_DETAILS
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FINANCE, RECONCILER, TREASURY
from tests.scenarios.selling import money
from tests.scenarios.statement_file import statement_loaded

#: Changing the account's number and showing it to customers.
OFFERS = TREASURY | {"banking.account.change_number", CUSTOMER_DETAILS}


def offer_the_bank(cast: Cast, held: Held, key: str) -> UUID:
    """Staff keep the bank account, offer it, and let customers pay in the
    portal."""
    with cast.staff("treasury", OFFERS) as ctx:
        given = {
            "currency_code": "NGN",
            "cash_account_ref": held.ids["account:cash"],
        }
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    bank = UUID(held.ids["bank"])
    model = kind("bank_account").model
    for step, values in (
        ("change_number", {"new_number": "0000000001", "reason": "Made up"}),
        (
            "offer_to_customers",
            {
                "name_read": "Made-up Company",
                "bank_read": "Made-up Bank",
                "code_read": "000",
                "why": "Made up",
            },
        ),
    ):
        with cast.staff("treasury", OFFERS) as ctx:
            carry_out(ctx, model, step, bank, key=f"{key}:{step}", values=values)
    with cast.staff("finance", FINANCE) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("money_flows"),
            "customers_pay_in_portal",
            "true",
            tenant_id=ctx.tenant_id,
        )
    return bank


def line_arrives(
    cast: Cast, held: Held, key: str, bank: UUID, reference: str, total: str
) -> UUID:
    """One credit on the statement, loaded from a file by an accountant."""
    today = datetime.now(UTC).date()
    statement_loaded(
        cast,
        bank,
        f"S-{held.run[:8]}",
        [(today, reference, f"Transfer {reference}", money(total).amount)],
        opening=money("0.00").amount,
        closing=money(total).amount,
    )
    with cast.staff("reconciler", RECONCILER) as ctx:
        return ctx.db.scalars(
            select(BankStatementLine.id)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(BankStatement.account_id == bank)
        ).one()
