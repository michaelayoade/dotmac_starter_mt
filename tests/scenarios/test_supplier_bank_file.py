"""A supplier with a bank account is paid through the bank file: the approved
payment enters the file, the file is downloaded in a published layout, and the
bank's "paid" books it.

Stand-ins: as in the salaries walk (no name check provider). The layout is made
by a hired administrator and the file taken by a hired head of finance. The
company's need for a name check before a bank file is switched off here. Written
new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from uuid import UUID

import pytest
from dotmac_banking import takes
from dotmac_banking.filelines import BANK_FILE_LINES
from dotmac_banking.models import BankFile
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import write_secret
from dotmac_kernel.list_bulk import preview_bulk, run_bulk
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewCompany, make_company
from dotmac_payables.bank_questions import BY_BANK
from dotmac_payables.models import SupplierPayment
from dotmac_reporting import layouts
from dotmac_reporting.access import Viewer
from sqlalchemy import select

from tests.database_cases.shared import refused
from tests.database_cases.supplier_money import CANCELLER
from tests.scenarios import roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.held_vat import back
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP, of
from tests.scenarios.supplying import approve_payment, withholds_nothing

BILL_UNDOER = frozenset(
    {"payables.supplier_bill.read", "payables.supplier_bill.reverse"}
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E24")
def test_a_supplier_is_paid_through_the_bank_file(cast: Cast) -> None:
    _paid_through_the_file(cast, suppliers=1)


@pytest.mark.journey("E24")
def test_two_suppliers_in_one_file_are_both_paid(cast: Cast) -> None:
    """D-579: the file has one reference; payables takes one once."""
    _paid_through_the_file(cast, suppliers=2)


def _paid_through_the_file(cast: Cast, *, suppliers: int) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        withholds_nothing(ctx)
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
        bank = open_account(ctx, held, "bank", "asset")
    names = [f"first{n}" for n in range(suppliers)]
    made_up: dict[str, str] = {}
    for number, name in enumerate(names):
        with cast.staff("buyer", SETUP | of(roles.TYPE_BILL)) as ctx:
            made_up[name] = str(
                make_company(
                    ctx.db,
                    scope=TenantScope(ctx.tenant_id),
                    can=ctx.can,
                    actor=UUID(ctx.actor_id),
                    company=NewCompany(
                        f"Made-up {number} {held.run[:8]}", confirmed_new=True
                    ),
                )
            )
    officer = of(
        roles.PAY_SUPPLIER,
        roles.BANK_FILE_MAKER,
        roles.BANK_CONFIRMER,
        roles.LAYOUT_MAKER,
        roles.TREASURY,
    )
    keeper = frozenset(
        f"payables.{record}.{right}"
        for record in ("supplier", "supplier_bank_account")
        for right in ("read", "change")
    )
    # the file, its finish and "paid" are pressed by somebody who holds the
    # pack's role: banking asks their own right to pay a supplier
    cast.hired("officer", "head_of_finance")
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("banking"),
            "bank_file_needs_name_check",
            "false",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("officer", officer) as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": bank}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    for number, name in enumerate(names):
        supplier = made_up[name]
        for part, record, given in (
            (
                "profile",
                "supplier",
                {
                    "supplier": supplier,
                    "payment_days": "30",
                    "currency_code": "NGN",
                    "expense_account": cost,
                    "liability_account": owed,
                },
            ),
            (
                "paid_to",
                "supplier_bank_account",
                {
                    "supplier": supplier,
                    "account_name": "Made-up",
                    "bank_code": "044",
                },
            ),
        ):
            with cast.staff("keeper", keeper | SETUP) as ctx:
                make(
                    ctx,
                    held,
                    f"{key}:{part}{number}",
                    f"{part}{number}",
                    record,
                    given=given,
                )
        with cast.staff("keeper", keeper) as ctx:
            item = kind("supplier_bank_account")
            record = held.ids[f"paid_to{number}"]
            write_secret(
                ctx,
                item,
                record,
                "number_secret_sealed",
                f"000000000{number + 1}",
                item.kind.declared.spec.version.read(ctx, record),
            )
        with cast.staff("typist", of(roles.TYPE_BILL)) as ctx:
            line = {
                "billed": "1",
                "unit_price": "100.00",
                "tax": "",
                "expense_account": cost,
            }
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "supplier_bill",
                given={"supplier": supplier, "liability_account": owed},
                lines={"supplier_bill_line": [line]},
            )
        with cast.staff("booker", of(roles.BOOK_BILL)) as ctx:
            act(ctx, held, f"{key}:{name}:book", name, "supplier_bill", "book")
    bills = [held.ids[name] for name in names]
    spec = kind("supplier_bill").kind.declared.spec
    preparer = of(roles.PREPARE_PAYMENT, ("payables.supplier_bill.read",))
    today = cast_day()
    with cast.staff("preparer", preparer) as ctx:
        shown = preview_bulk(
            ctx,
            spec,
            "pay_these",
            bills,
            key=held.run.encode(),
            values={
                "value_date": today,
                "paid_from": "Made-up bank",
                "paid_from_account": bank,
            },
        )
        assert not shown.skipped and not shown.refused, shown.skipped
    with cast.staff("preparer", preparer) as ctx:
        run_bulk(ctx, spec, shown.token, key=held.run.encode())
    with cast.staff("preparer", preparer) as ctx:
        sheets = ctx.db.scalars(select(kind("supplier_payment").model.id)).all()
        assert len(sheets) == suppliers
    for number, sheet in enumerate(sheets):
        held.ids[f"payment{number}"] = str(sheet)
        with cast.staff("approver", of(roles.APPROVE_PAYMENT)) as ctx:
            name = f"payment{number}"
            approve_payment(ctx, held, f"{key}:{name}:approve", name, BY_BANK)
    with cast.staff("officer", officer) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "bank_file",
            UUID(held.ids["bank"]),
            key=f"{key}:file",
        )
    with cast.staff("officer", officer) as ctx:
        file = ctx.db.scalars(
            select(BankFile).where(BankFile.tenant_id == ctx.tenant_id)
        ).one()
        file_id, status = file.id, str(file.status)
        if status == "draft":
            carry_out(ctx, BankFile, "finish", file_id, key=f"{key}:finish")
    # from here the bank may pay it: neither the payment nor its bill goes back
    for who, name, record, action, said in (
        (CANCELLER, "payment0", "supplier_payment", "cancel", "a bank file holds this"),
        (BILL_UNDOER, "first0", "supplier_bill", "reverse", "bill is in a file"),
    ):
        why = back("Made-up: too late") if action == "reverse" else {"why": "Too late"}
        refused(
            cast,
            "undoer",
            who,
            partial(_press, held, f"{key}:late", name, record, action, why),
            said,
        )
    code = f"walk-{held.run[:8]}"
    with cast.acting("layout maker", "admin") as ctx:
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        columns = [
            {"heading": name, "sources": [{"field": name}]}
            for name in ("payee_name", "bank_code", "account_number", "amount")
        ]
        layouts.save_draft(
            ctx.db,
            scope=scope,
            viewer=viewer,
            code=code,
            name="Walk bank",
            spec={
                "data": BANK_FILE_LINES.code,
                "name": "Walk bank",
                "file_type": "csv",
                "columns": columns,
            },
        )
        _, seen = layouts.preview(ctx.db, scope=scope, viewer=viewer, code=code)
        layouts.publish(
            ctx.db,
            scope=scope,
            viewer=viewer,
            code=code,
            previewed=seen,
            now=ctx.now,
        )
    with cast.acting("paying officer", "head_of_finance") as ctx:
        given = takes.take_file(
            ctx, file_id, {"layout": f"{code}:1", "accept_warnings": "true"}
        )
        assert given is not None, "no file was given"
    with cast.staff("officer", officer) as ctx:
        carry_out(
            ctx,
            BankFile,
            "paid_all",
            file_id,
            key=f"{key}:paid",
            values={
                "paid_on": company_day(ctx.db, ctx.tenant_id, ctx.now).isoformat(),
                "reference": "walk",
            },
        )
    with cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
        assert balance(ctx, owed) == 0, "the bill is still owed"
        assert balance(ctx, bank) == Decimal("-100.00") * suppliers
    with cast.staff("officer", officer) as ctx:
        references = ctx.db.scalars(
            select(SupplierPayment.bank_reference).where(
                SupplierPayment.tenant_id == ctx.tenant_id
            )
        ).all()
        assert len(set(references)) == suppliers
        assert all(said.startswith("walk · ") for said in references)


def _press(
    held: Held,
    key: str,
    name: str,
    record: str,
    action: str,
    values: dict[str, str],
    ctx: ListContext,
) -> None:
    act(ctx, held, f"{key}:{action}", name, record, action, values=values)


def cast_day() -> str:
    return datetime.now(UTC).date().isoformat()
