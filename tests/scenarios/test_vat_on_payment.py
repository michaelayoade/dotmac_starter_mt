"""Tax on a sale becomes due when it is paid: set on the month, seen in the two
tax accounts before and after the payment, and taken back by a credit note.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.contracts import SavePostingRules
from dotmac_accounting.models import FiscalPeriod
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_config import save_posting_rules
from dotmac_accounting.posting_settings import rules_spec
from dotmac_accounting.uses import _TaxCodes
from dotmac_billing.models import BillingDocument
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_resolver import SettingScope, resolve
from dotmac_kernel.testing.kind_conformance import World
from dotmac_posting_contracts.billing import catalogue_data
from sqlalchemy import select

from tests.scenarios.books import open_account
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CREDIT, RECEIVE, SETUP, of
from tests.scenarios.selling import _pay
from tests.scenarios.test_transfer_proof import invoice_of


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E31")
def test_vat_is_due_when_the_invoice_is_paid(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"

    def due_when_paid() -> None:
        with cast.staff("setup", SETUP) as ctx:
            scope = TenantScope(ctx.tenant_id)
            rules = dict(
                resolve(
                    ctx.db,
                    rules_spec("billing"),
                    scope=SettingScope.tenant(ctx.tenant_id),
                )
            )
            for role, name in (
                ("output_tax_unsettled", "tax_later"),
                ("output_tax_settled", "tax_due"),
            ):
                account = open_account(ctx, held, name, "owed")
                rules[role] = {"tax_code_id": {"std": account}}
            catalogues = RoleCatalogueRegistry()
            catalogues.register(RoleCatalogue.from_data(catalogue_data()))
            save_posting_rules(
                ctx.db,
                scope=scope,
                command=SavePostingRules("billing", rules, "walk", ctx.actor_id),
                catalogues=catalogues,
                tax_keys=_TaxCodes(ctx),
                idempotency_key=f"{key}:tax-rules",
                idempotency_expires_at=None,
            )
            month = ctx.db.scalars(
                select(FiscalPeriod.id).where(
                    FiscalPeriod.tenant_id == ctx.tenant_id,
                    FiscalPeriod.start_date <= ctx.now.date(),
                    FiscalPeriod.end_date >= ctx.now.date(),
                )
            ).one()
        with cast.acting("head of finance", "head_of_finance") as ctx:
            carry_out(
                ctx,
                FiscalPeriod,
                "tax_timing",
                UUID(str(month)),
                key=f"{key}:timing",
                values={"timing": "on_settlement", "why": "Cash basis"},
            )

    invoiced(cast, held, key, contract="postpaid", before_charge=due_when_paid)
    reader = frozenset({"accounting.account.read"})
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, held.ids["own:tax_later"]) == Decimal("-7.50")
        assert balance(ctx, held.ids["own:tax_due"]) == 0, "due before paid"
    with cast.staff("desk", of(RECEIVE)) as ctx:
        _pay(ctx, held, f"{key}:pay")
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, held.ids["own:tax_later"]) == 0
        assert balance(ctx, held.ids["own:tax_due"]) == Decimal("-7.50")

    # credited in full: the tax on the sale is taken back with it
    with cast.staff("finance", of(CREDIT)) as ctx:
        carry_out(
            ctx,
            BillingDocument,
            "credit",
            invoice_of(ctx, held),
            key=f"{key}:credit",
            values={"line": "", "amount": TOTAL, "ticket": "", "why": "Not delivered"},
        )
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, held.ids["own:tax_due"]) == 0, "tax still owed"
        assert balance(ctx, held.ids["own:tax_later"]) == 0
