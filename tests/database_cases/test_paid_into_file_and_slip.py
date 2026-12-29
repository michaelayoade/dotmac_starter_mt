"""D-608 on the two roads not yet covered: a payments file and a transfer slip.
Written, never run.

Rules, and what must stand in the tables:
- a row of foreign money naming a bank of its own currency keeps that bank and
  books nothing in the company's ledger (no rate is said);
- a row naming a bank of another currency refuses the file: nothing is saved;
- a file applied once and tried again saves the payment once;
- a transfer slip found on a line of a bank with its own ledger account puts the
  money on that bank, not on the account typed money stands on.

Modules: billing, banking, imports, money flows, payments, accounting.
Stand-ins: the file's bytes are handed to the engine as the worker would; the
dollar account is opened while the company's currency is set to dollars; the
bank's statement lines are made up. A foreign transfer slip is not written: it
needs an invoice in foreign money.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_billing.models import ConfirmedSettlement, PaymentBankNaming
from dotmac_customers.models import CustomerAccount
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ColumnMapping, SourceDocument
from dotmac_imports.kinds import get_kind
from dotmac_imports.models import ImportRun, ImportRunRow
from dotmac_imports.service import (
    PromotionRefused,
    create_dry_run,
    promote,
    run_atomic_apply,
    validate_next_chunk,
)
from dotmac_kernel import deps
from dotmac_kernel.display import COMPANY_CURRENCY
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.signed_in import STAFF, SignedInPerson
from dotmac_kernel.testing.commands import planted, tenant_session
from sqlalchemy import select

from tests.database_cases.paid_into import (
    Company,
    company_with_banks,
    journal_lines,
    ledger_account,
)
from tests.database_cases.shared import needs
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    OPEN_ACCOUNT,
    OPEN_CUSTOMER,
    SETUP,
    TREASURY,
)
from tests.scenarios.selling import _account, _customer
from tests.scenarios.test_transfer_proof import pay_by_slip, statement_line


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("billing", "banking", "imports", "money_flows", "payments", "accounting")


def _currency(cast: Cast, code: str) -> None:
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain.display,
            COMPANY_CURRENCY.key,
            code,
            tenant_id=ctx.tenant_id,
        )


def _dollars(cast: Cast) -> tuple[Company, str]:
    """A company keeping naira with one naira bank, a dollar bank and a customer
    whose account is in dollars. Gives the customer's number."""
    company = company_with_banks(cast, "naira")
    theirs = Held()
    _currency(cast, "USD")
    with cast.staff("setup", SETUP) as ctx:
        dollars = ledger_account(company, ctx, "ledger:dollar")
    with cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            company.held,
            f"{company.key}:dollar",
            "dollar",
            "bank_account",
            given={"currency_code": "USD", "cash_account_ref": dollars},
        )
    for step, rights in ((_customer, OPEN_CUSTOMER), (_account, OPEN_ACCOUNT)):
        with cast.staff("setup", frozenset(rights)) as ctx:
            step(ctx, theirs, f"{company.key}:dollar:{step.__name__}")
    _currency(cast, "NGN")
    with cast.staff("setup", SETUP) as ctx:
        row = ctx.db.get(CustomerAccount, UUID(theirs.ids["customer"]))
        assert row is not None
        return company, str(row.account_number)


def _file(cast: Cast, row: dict[str, str], *, refused_for: str = "") -> None:
    """One payments file of one row, tried and applied as the page does.
    ``refused_for``: the file is refused, and its words hold this."""
    declared = get_kind("billing.payments")
    rights = frozenset({declared.permission, *declared.also, "billing.account.read"})
    headings = {f.name: f.heading for f in declared.fields.fields}
    me = cast.person("importer")

    def people(db, tenant_id, person_id):  # type: ignore[no-untyped-def]
        return SignedInPerson(
            id=person_id,
            tenant_id=tenant_id,
            display_name="Made-up importer",
            email=None,
            audience=STAFF,
            permissions=rights,
        )

    def may(db, *, tenant, party, code):  # type: ignore[no-untyped-def]
        return code in rights

    caller = ImportCaller(cast.organisation, me, people)

    def tx():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    data = (
        ",".join(headings[name] for name in row) + "\n" + ",".join(row.values()) + "\n"
    ).encode()
    source = SourceDocument(
        file_id=uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
    )
    with planted(deps, "authorize_party", may):
        with cast.staff("importer", rights) as ctx:
            run = create_dry_run(
                ctx.db,
                caller,
                kind=declared.code,
                source=source,
                mapping=ColumnMapping(tuple((n, headings[n]) for n in row)),
            ).id
        while True:
            with cast.staff("importer", rights) as ctx:
                progress = validate_next_chunk(ctx.db, caller, run_id=run, data=data)
            if progress.is_complete:
                break
        if refused_for:
            with cast.staff("importer", rights) as ctx:
                words = [ctx.db.get_one(ImportRun, run).error_message]
                words += ctx.db.scalars(
                    select(ImportRunRow.error_message).where(
                        ImportRunRow.tenant_id == ctx.tenant_id,
                        ImportRunRow.run_id == run,
                    )
                ).all()
            said = " ".join(word for word in words if word)
            assert refused_for in said, said or "the file was not refused"
            with cast.staff("importer", rights) as ctx, pytest.raises(PromotionRefused):
                promote(ctx.db, caller, run_id=run, source=source)
            return
        with cast.staff("importer", rights) as ctx:
            apply = promote(ctx.db, caller, run_id=run, source=source).run.id
        run_atomic_apply(tx, caller, run_id=apply, data=data)


def _row(number: str, paid_into: str, reference: str) -> dict[str, str]:
    return {
        "account_number": number,
        "date": datetime.now(UTC).date().isoformat(),
        "amount": "40.00",
        "reference": reference,
        "currency": "USD",
        "paid_into": paid_into,
    }


def _imported(cast: Cast) -> list[tuple[str, str, Decimal]]:
    """(reference, currency, amount) of every imported payment."""
    with cast.staff("setup", SETUP) as ctx:
        row = ConfirmedSettlement
        return [
            (made.source_settlement_key, made.currency, Decimal(made.amount))
            for made in ctx.db.scalars(
                select(row).where(
                    row.tenant_id == ctx.tenant_id, row.source_system == "import"
                )
            )
        ]


def test_foreign_money_in_its_own_bank_books_nothing(cast: Cast) -> None:
    company, number = _dollars(cast)
    before = journal_lines(company)
    _file(cast, _row(number, company.code("dollar"), "file-1"))
    assert _imported(cast) == [("file-1", "USD", Decimal("40.00"))]
    assert journal_lines(company) == before, "booked without a rate"
    assert set(company.stands("source", "ledger:dollar").values()) == {Decimal(0)}
    with cast.staff("setup", SETUP) as ctx:
        named = ctx.db.scalars(
            select(PaymentBankNaming.to_ref).where(
                PaymentBankNaming.tenant_id == ctx.tenant_id
            )
        ).all()
    assert named in ([], [company.code("dollar")]), named


def test_foreign_money_into_a_naira_bank_refuses_the_file(cast: Cast) -> None:
    company, number = _dollars(cast)
    row = _row(number, company.code("naira"), "file-1")
    _file(cast, row, refused_for="there is no bank account")
    assert _imported(cast) == []


def test_the_same_file_again_saves_the_payment_once(cast: Cast) -> None:
    company, number = _dollars(cast)
    row = _row(number, company.code("dollar"), "file-1")
    _file(cast, row)
    _file(cast, row)
    assert _imported(cast) == [("file-1", "USD", Decimal("40.00"))]


def test_a_slip_puts_the_money_on_the_lines_own_bank(cast: Cast) -> None:
    held = Held()
    key = f"case:{held.run}"
    invoiced(cast, held, key, "postpaid")
    company = Company(cast, held, key)
    with cast.staff("setup", SETUP) as ctx:
        own = ledger_account(company, ctx, "ledger:own")
    source = held.ids["account:cash"]
    held.ids["account:cash"] = own  # the ledger account the new bank stands on
    line = statement_line(cast, held, key)
    held.ids["account:cash"] = source
    pay_by_slip(cast, held, key, line)
    with cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
        assert balance(ctx, own) == Decimal(TOTAL), "not on its own bank"
        assert balance(ctx, source) == 0, "on the account of typed money"
