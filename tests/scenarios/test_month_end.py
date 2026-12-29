"""A month with everything in it is closed. The year after is made on the
year's page and its first month opened. Then last month, which holds dollars, a
laptop, a bank account and a tax period, is refused while its bank is not
reconciled, its write-off not booked, its dollars not revalued and its return
not filed; each is done, the month closes, its report is put on it as a file and
signed for, is reopened (the signature then counts for nothing), closed, signed
again and locked.

Stand-ins: the bank's statement and the report's PDF are made up; the files are
kept on a local disk; the tax return is a nil one (no sale or purchase is dated
in that month) and filing is the officer's own word, no authority is asked.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_accounting import month_end, month_signing
from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_accounting.models import FiscalPeriod, FiscalYear
from dotmac_accounting.posting_settings import MONTH_REVALUATION
from dotmac_assets.month import MONTH_WRITE_OFF
from dotmac_banking import commands
from dotmac_banking.contracts import (
    CashObservationInput,
    StatementLineDirection,
)
from dotmac_banking.matching import match_line
from dotmac_banking.models import BankStatement, BankStatementLine, Reconciliation
from dotmac_banking.month import MONTH_RECONCILIATION
from dotmac_files import LocalDiskStorageProvider, cleanup
from dotmac_kernel.commands import Key
from dotmac_kernel.doctype_resource import add_staff_file, resource_of
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_tax.models import TaxFilingObligation, TaxReturn
from dotmac_tax.returns import make_return
from dotmac_tax.settings import MONTH_RETURN
from sqlalchemy import select

from tests.scenarios.books import open_account
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    ASSET_ACCOUNTANT,
    ASSET_KEEPER,
    CONTROLLER,
    FX_RATES,
    LAYOUT,
    RECONCILER,
    SETUP,
    TAX_OFFICER,
    TREASURY,
)
from tests.scenarios.selling import money
from tests.scenarios.statement_file import statement_loaded
from tests.scenarios.test_currency_revaluation import REVALUES

YEARS = frozenset(
    {
        "accounting.fiscal_year.read",
        "accounting.fiscal_year.change",
        "accounting.period.change",
        "accounting.period.open",
    }
)
SIGNER = frozenset(
    {
        "accounting.fiscal_year.read",
        "accounting.period.change",
        "accounting.period.sign",
    }
)
REPORT = b"%PDF-1.4\n% trial balance\nstartxref\n0\n%%EOF\n"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E4")
def test_last_month_is_closed_with_all_of_its_work(cast: Cast, tmp_path: Path) -> None:
    provider = LocalDiskStorageProvider(tmp_path)
    with planted(cleanup, "_PROVIDERS", {provider.code: provider}):
        _walk(cast)


def _walk(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    last = today.replace(day=1) - timedelta(days=1)
    first, day = last.replace(day=1), last.replace(day=15)
    # company, books of this year, a tax code
    invoiced(cast, held, key)

    def make_year(year: int, month: int) -> UUID:
        """A year by the year's page, and one of its months opened."""
        with cast.staff("years", YEARS) as ctx:
            make(
                ctx,
                held,
                f"{key}:year:{year}",
                f"year {year}",
                "fiscal_year",
                given={
                    "code": f"Y{year}",
                    "name": f"Year {year}",
                    "start_date": f"{year}-01-01",
                    "end_date": f"{year}-12-31",
                },
            )
        with cast.staff("years", YEARS) as ctx:
            made = ctx.db.scalars(
                select(FiscalPeriod).where(
                    FiscalPeriod.tenant_id == ctx.tenant_id,
                    FiscalPeriod.fiscal_year_id == UUID(held.ids[f"year {year}"]),
                )
            ).all()
            assert len(made) == 12, "a year is made with its months"
            chosen = next(m.id for m in made if m.period_number == month)
            carry_out(ctx, FiscalPeriod, "open", chosen, key=f"{key}:open:{year}")
        return chosen

    make_year(today.year + 1, 1)

    # ── what the month holds ────────────────────────────────────────────────
    with cast.staff("setup", SETUP) as ctx:
        sales = open_account(ctx, held, "usd sales", "income")
        difference = open_account(ctx, held, "difference", "cost")
        bank_ledger = open_account(ctx, held, "bank", "asset")
        assets = {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }
        upsert_by_key(
            ctx.db,
            EXCHANGE_DIFFERENCE.domain,
            EXCHANGE_DIFFERENCE.key,
            difference,
            tenant_id=ctx.tenant_id,
        )
        for spec in (
            MONTH_RECONCILIATION,
            MONTH_WRITE_OFF,
            MONTH_REVALUATION,
            MONTH_RETURN,
        ):
            upsert_by_key(
                ctx.db, spec.domain, spec.key, "block", tenant_id=ctx.tenant_id
            )
        cash = held.ids["account:cash"]
    for name, on, rate in (("first", day, "1500"), ("closing", last, "1600")):
        with cast.staff("rates", FX_RATES) as ctx:
            make(
                ctx,
                held,
                f"{key}:rate:{name}",
                name,
                "exchange_rate",
                given={
                    "base_currency": "USD",
                    "quote_currency": "NGN",
                    "rate": rate,
                    "rate_day": on.isoformat(),
                },
            )
    booked(
        cast,
        held,
        f"{key}:dollars",
        "dollars",
        day,
        ((cash, sales, "10.00"),),
        currency="USD",
    )

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "asset_category",
            given={
                "code": f"C{held.run[:6]}",
                "name": "Laptops",
                "months": "12",
                "residual_percent": "0",
                **assets,
            },
        )
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Laptop", "acquired_on": first.isoformat()},
        )
    for action, when, values in (
        (
            "record_cost",
            None,
            {"category": held.ids["category"], "cost": "1200.00", "currency": "NGN"},
        ),
        ("put_in_use", None, {"on": first.isoformat()}),
    ):
        with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
            carry_out(
                ctx,
                kind("asset").model,
                action,
                UUID(held.ids["asset"]),
                key=f"{key}:asset:{action}",
                values=values,
            )

    with cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": bank_ledger},
        )

    # the tax period is made by the day job, from what the layout says
    with cast.staff("setup", LAYOUT) as ctx:
        make(
            ctx,
            held,
            f"{key}:layout",
            "layout",
            "return_layout",
            given={
                "jurisdiction_id": held.ids["jurisdiction"],
                "code": f"vat-{held.run[:8]}",
                "name": "VAT",
                "payable_box_code": "1",
                "taxpayer_ref": "made-up",
                "filing_every": "month",
                "due_after_days": "21",
                "periods_from": first.isoformat(),
            },
        )
        make(
            ctx,
            held,
            f"{key}:box",
            "box",
            "return_box",
            given={
                "definition_id": held.ids["layout"],
                "box_code": "1",
                "label": "Tax on sales",
                "tax_code_id": held.ids["tax_code"],
                "side": "output",
                "adds": "",
                "takes_off": "",
                "value_source": "tax_amount",
                "multiplier": "1",
            },
        )
    cast.run_job("tax", "tax.open_periods")

    # ── the month is refused while its work is not done ─────────────────────
    with cast.staff("controller", CONTROLLER) as ctx:
        month = UUID(
            str(
                ctx.db.scalars(
                    select(FiscalPeriod.id).where(
                        FiscalPeriod.tenant_id == ctx.tenant_id,
                        FiscalPeriod.start_date == first,
                    )
                ).one()
            )
        )

    def still_open() -> set[str]:
        with cast.staff("controller", CONTROLLER) as ctx:
            return {
                x.code for x in month_end.standing(ctx.db, ctx.tenant_id, first, last)
            }

    def refused(step: str) -> None:
        with (
            pytest.raises(ConflictError, match="Still open"),
            cast.staff("controller", CONTROLLER) as ctx,
        ):
            carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:{step}")

    mine = {
        "banking_reconciliation",
        "asset_write_off",
        "accounting_revaluation",
        "tax_return",
    }
    assert mine <= still_open()
    refused("early")
    with cast.staff("controller", CONTROLLER) as ctx:
        assert month_end.section(ctx, str(month), limit=50, offset=0), "no checklist"

    # bank: the statement, matched and reconciled to the month's last day
    _reconcile(cast, held, key, first, day, last)
    assert "banking_reconciliation" not in still_open()

    # write-off of the month
    with cast.staff("asset accountant", ASSET_ACCOUNTANT) as ctx:
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "write_off_run",
            given={"month": first.isoformat(), "currency_code": "NGN"},
        )
        carry_out(
            ctx,
            kind("write_off_run").model,
            "book",
            UUID(held.ids["run"]),
            key=f"{key}:run:book",
        )
    assert "asset_write_off" not in still_open()

    # revaluation at the month's last day
    with cast.staff("finance", REVALUES) as ctx:
        make(
            ctx,
            held,
            f"{key}:revaluation",
            "revaluation",
            "revaluation",
            given={"as_of": last.isoformat()},
        )
        make(
            ctx,
            held,
            f"{key}:usd",
            "usd",
            "revaluation_rate",
            given={
                "revaluation_id": held.ids["revaluation"],
                "currency_code": "USD",
            },
        )
        act(
            ctx,
            held,
            f"{key}:revaluation:book",
            "revaluation",
            "revaluation",
            "book",
        )
    assert "accounting_revaluation" not in still_open()
    refused("before-the-return")

    # the return of the month
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        period = ctx.db.scalars(
            select(TaxFilingObligation.id).where(
                TaxFilingObligation.tenant_id == ctx.tenant_id,
                TaxFilingObligation.period_start == first,
            )
        ).one()
        make_return(ctx, period, {})
    for action in ("prepare", "file"):
        with cast.staff("tax officer", TAX_OFFICER) as ctx:
            made = ctx.db.scalars(
                select(TaxReturn).where(TaxReturn.obligation_id == period)
            ).one()
            filed = {"filing_reference": f"walk-{held.run[:8]}"}
            carry_out(
                ctx,
                TaxReturn,
                action,
                made.id,
                key=f"{key}:return:{action}",
                values=filed if action == "file" else None,
            )
    assert not mine & still_open()

    # ── closed, its report kept and signed for ──────────────────────────────
    with cast.staff("controller", CONTROLLER) as ctx:
        carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:close")
    with cast.staff("controller", CONTROLLER) as ctx:
        assert balance(ctx, assets["expense_account_id"]) > 0, "nothing written off"
    item = resource_of("accounting.fiscal_period")
    assert item is not None

    def sign(step: str) -> None:
        with cast.staff("signer", SIGNER) as ctx:
            carry_out(ctx, FiscalPeriod, "sign", month, key=f"{key}:{step}")

    def signatures() -> list[str]:
        with cast.staff("signer", SIGNER) as ctx:
            return [
                str(x)
                for x in month_signing.section(ctx, str(month), limit=9, offset=0)
            ]

    with pytest.raises(ConflictError, match="as files first"):
        sign("nothing-kept")
    with cast.staff("signer", SIGNER) as ctx:
        add_staff_file(ctx, item, month, [REPORT])
    sign("first")
    assert any("Signed:" in line for line in signatures())

    with cast.staff("controller", CONTROLLER) as ctx:
        carry_out(
            ctx,
            FiscalPeriod,
            "reopen",
            month,
            key=f"{key}:reopen",
            reason="A line was missed",
        )
    assert any("no longer counts" in line for line in signatures())
    with cast.staff("controller", CONTROLLER) as ctx:
        carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:again")
    sign("second")
    with cast.staff("controller", CONTROLLER) as ctx:
        carry_out(ctx, FiscalPeriod, "lock", month, key=f"{key}:lock")
    with cast.staff("controller", CONTROLLER) as ctx:
        assert str(ctx.db.get(FiscalPeriod, month).status).endswith("LOCKED")
        assert ctx.db.scalars(select(FiscalYear.id)).all(), "years"
    # a locked month is final
    with (
        pytest.raises(ConflictError) as said,
        cast.staff("controller", CONTROLLER) as ctx,
    ):
        carry_out(
            ctx,
            FiscalPeriod,
            "reopen",
            month,
            key=f"{key}:after-lock",
            reason="Too late",
        )
    assert said.value.code == "wrong_state"


def _reconcile(
    cast: Cast, held: Held, key: str, first: date, day: date, last: date
) -> None:
    bank = UUID(held.ids["bank"])
    with cast.staff("reconciler", RECONCILER) as ctx:
        commands.record_cash_observation(
            ctx,
            CashObservationInput(
                account_id=bank,
                effective_on=day,
                direction=StatementLineDirection.CREDIT,
                amount=money(),
                source_ref=f"walk:{held.run}",
                source_version="1",
                evidence_ref="walk",
                description="Money received",
            ),
            key=Key("message", f"{key}:moved"),
        )
    statement_loaded(
        cast,
        bank,
        f"S-{held.run[:8]}",
        [(day, f"L-{held.run[:8]}", "Money received", money().amount)],
        opening=money("0.00").amount,
        closing=money().amount,
        period=(first, last),
    )
    with cast.staff("reconciler", RECONCILER) as ctx:
        statement = ctx.db.scalars(
            select(BankStatement).where(BankStatement.account_id == bank)
        ).one()
        line = ctx.db.scalars(
            select(BankStatementLine).where(
                BankStatementLine.statement_id == statement.id
            )
        ).one()
        match_line(ctx, line.id)
        statement_id = statement.id
    with cast.staff("reconciler", RECONCILER) as ctx:
        carry_out(ctx, BankStatement, "prepare", statement_id, key=f"{key}:prepare")
    with cast.staff("reconciler", RECONCILER) as ctx:
        found = ctx.db.scalars(
            select(Reconciliation).where(Reconciliation.statement_id == statement_id)
        ).one()
        carry_out(ctx, Reconciliation, "approve", found.id, key=f"{key}:approve")
