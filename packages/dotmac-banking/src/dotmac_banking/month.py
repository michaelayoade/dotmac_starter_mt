"""What banking says is still open before a month closes."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.booking import Compared
from dotmac_kernel.contributions import Partner
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.ledger_compare import banks, others
from dotmac_banking.models import BankAccount, Reconciliation

MONTH_RECONCILIATION: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("banking"),
    key="month_reconciliation",
    value_type=SettingValueType.string,
    default="warn",
    label="A bank reconciliation not approved at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)
MONTH_LEDGER: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("banking"),
    key="month_ledger_differs",
    value_type=SettingValueType.string,
    default="warn",
    label="The ledger and a bank or provider differ at month close",
    description="nothing, warn, or block: the month does not close with it.",
    allowed={"nothing", "warn", "block"},
)
register_specs([MONTH_RECONCILIATION, MONTH_LEDGER])


class _Reconciliations:
    code = "banking_reconciliation"
    label = "Bank reconciliations not approved"
    right = "banking.account.read"
    level = MONTH_RECONCILIATION

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Accounts in use that post to the ledger and have no approved
        reconciliation reaching the month's last day."""
        done = select(Reconciliation.account_id).where(
            Reconciliation.tenant_id == tenant_id,
            Reconciliation.status == "approved",
            Reconciliation.as_of >= last,
        )
        rows = db.scalars(
            select(BankAccount)
            .where(
                BankAccount.tenant_id == tenant_id,
                BankAccount.status == "active",
                BankAccount.cash_account_ref.is_not(None),
                BankAccount.id.not_in(done),
            )
            .order_by(BankAccount.account_name)
        )
        return [
            (
                f"{x.account_name}: not reconciled to {last.isoformat()}",
                "banking.bank_account",
                str(x.id),
            )
            for x in rows
        ]


class _LedgerDiffers:
    code = "banking_ledger_differs"
    label = "Ledger accounts that differ from the bank or the provider"
    right = "banking.account.read"  # words only: no figure is said here
    level = MONTH_LEDGER

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """What differs, or could not be compared up to the month's last day."""

        def said(found: Compared) -> str:
            if found.problem:
                return f"{found.name}: not compared, {found.problem}"
            if found.difference:
                return f"{found.name}: the ledger differs at {found.as_of}"
            if found.as_of is None or found.as_of < last:
                return f"{found.name}: compared only to {found.as_of}"
            return ""

        return [
            (words, "banking.bank_account", str(one.accounts[0]))
            for one in banks(db, tenant_id, last)
            if (words := said(one.found))
        ] + [
            (words, "", "")
            for one in others(db, tenant_id, last)
            if (words := said(one))
        ]


MONTH_ITEMS: Final = Partner("banking_reconciliation", _Reconciliations())

LEDGER_ITEMS: Final = Partner("banking_ledger_differs", _LedgerDiffers())
