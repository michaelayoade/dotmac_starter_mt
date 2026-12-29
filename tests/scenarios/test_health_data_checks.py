"""The daily data checks: what is left in draft past its time is counted on the
health page and listed with what solves it, and leaves both once it is dealt
with. A journal entry after its day; a typed sales invoice and a supplier's
bill after the days the company set.

The accountant and the head of finance hold their roles of the pack; the books
are set up first, as the company would by its pages. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_accounting.exception_page import visible_lines
from dotmac_accounting.models import JournalEntry
from dotmac_kernel.app_health import NOT_WORKING, WORKING, read_sections
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

from app.example.main import app
from tests.scenarios.books import open_account, open_books
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import BOOK_BILL, BY_HAND, SETUP, TYPE_BILL, of
from tests.scenarios.supplying import new_supplier
from tests.scenarios.test_invoice_by_hand import _draft
from tests.scenarios.test_supplier_is_paid import _bill

_CHECK = "ledger.journal_not_posted"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E85")
def test_a_draft_left_behind_shows_until_it_is_voided(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        cost = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    with cast.acting("accountant", "accountant") as ctx:
        make(
            ctx,
            held,
            f"{key}:journal",
            "left",
            "journal",
            given={
                "posting_date": (ctx.now.date() - timedelta(days=1)).isoformat(),
                "description": "Made-up accrual left behind",
                "currency_code": "NGN",
            },
            lines={
                "journal_line": [
                    {"account_id": cost, "debit": "40.00", "credit": ""},
                    {"account_id": owed, "debit": "", "credit": "40.00"},
                ]
            },
        )

    def state() -> str:
        for item in read_sections(app, cast.organisation):
            if item.section.code == "accounting.money_checks":
                return {line.name: line.state for line in item.lines}[_CHECK]
        raise AssertionError("the money checks are not on the health page")

    def listed() -> list[str]:
        """What the money exceptions page lists for this person."""
        with cast.acting("accountant", "accountant") as ctx:
            seen, _ = visible_lines(ctx.db, ctx.tenant_id, ctx.can)
            return [line.record_id for line in seen]

    cast.run_job("accounting", "accounting.money_checks")
    assert state() == NOT_WORKING
    assert held.ids["left"] in listed()

    with cast.acting("head of finance", "head_of_finance") as ctx:
        carry_out(
            ctx,
            JournalEntry,
            "void",
            UUID(held.ids["left"]),
            key=f"{key}:void",
            reason="Entered twice",
        )
    cast.run_job("accounting", "accounting.money_checks")
    assert state() == WORKING
    assert held.ids["left"] not in listed()


_DRAFTS = ("billing.draft_not_issued", "payables.draft_bill_not_booked")
#: What the desk that writes invoices and bills holds, and may cancel.
_DESK = BY_HAND | frozenset({*TYPE_BILL, *BOOK_BILL, "payables.supplier_bill.cancel"})


@pytest.mark.journey("E85")
def test_an_old_draft_of_an_invoice_and_of_a_bill_show(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    _draft(cast, held, key)
    held.ids["supplier"] = new_supplier(cast, held, f"{key}:supplier")
    with cast.staff("desk", of(SETUP) | _DESK) as ctx:
        _bill(ctx, held, f"{key}:bill")

    def states() -> set[str]:
        for item in read_sections(app, cast.organisation):
            if item.section.code == "accounting.money_checks":
                found = {line.name: line.state for line in item.lines}
                return {found[code] for code in _DRAFTS}
        raise AssertionError("the money checks are not on the health page")

    def listed() -> set[str]:
        with cast.staff("desk", _DESK) as ctx:
            seen, _ = visible_lines(ctx.db, ctx.tenant_id, ctx.can)
            return {line.record_id for line in seen}

    mine = {held.ids["draft"], held.ids["bill"]}
    # drafts of today: the company's days have not passed
    cast.run_job("accounting", "accounting.money_checks")
    assert states() == {WORKING}
    assert not mine & listed()

    with cast.staff("setup", SETUP) as ctx:
        for area, setting in (
            ("billing", "draft_invoice_days"),
            ("payables", "draft_bill_days"),
        ):
            upsert_by_key(
                ctx.db, SettingDomain(area), setting, "0", tenant_id=ctx.tenant_id
            )
    cast.run_job("accounting", "accounting.money_checks")
    assert states() == {NOT_WORKING}
    assert mine <= listed()

    with cast.staff("desk", _DESK) as ctx:
        act(
            ctx,
            held,
            f"{key}:withdraw",
            "draft",
            "invoice_draft",
            "withdraw",
            values={"why": "Typed twice"},
        )
        act(
            ctx,
            held,
            f"{key}:cancel",
            "bill",
            "supplier_bill",
            "cancel",
        )
    cast.run_job("accounting", "accounting.money_checks")
    assert states() == {WORKING}
    assert not mine & listed()
