"""An account that holds what is owed on a company card is no cash account:
nothing is paid from it, moved out of it or received into it."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import (
    cash_accounts,
    commands,
    customer_accounts,
    service,
    statement_import,
)
from dotmac_banking.accounts import _card_accounts, _ledger_accounts
from dotmac_banking.models import TENANT_MODELS
from dotmac_banking.statement_import import _signed
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Currency
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

NGN = Currency("NGN", 2)


class _Books:
    def cash_accounts(self, db, *, tenant_id, refs):
        return {ref for ref in refs if ref == "cash"}

    def liability_accounts(self, db, *, tenant_id, refs):
        return {ref for ref in refs if ref == "card-owed"}


@pytest.fixture(autouse=True)
def books(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cash_accounts, "has_books", lambda: True)
    monkeypatch.setattr(cash_accounts, "bound_ledger", _Books)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_banking": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__, *(model.__table__ for model in TENANT_MODELS)],
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture
def held(db):
    tenant = Tenant(slug=f"t-{uuid4().hex[:8]}", name="T")
    db.add(tenant)
    db.flush()
    bank = service.create_bank_institution(
        db,
        tenant_id=tenant.id,
        command=service.BankInstitutionInput(
            code="made-up", name="Made-up Bank", country_code="NG"
        ),
    )

    def make(code: str, ledger: str | None, holds: str = "our_money"):
        return service.add_bank_account(
            db,
            tenant_id=tenant.id,
            institution_id=bank.id,
            account_code=code,
            account_name=code,
            account_type_code="current",
            currency=NGN,
            cash_account_ref=ledger,
            number=None,
            holds=holds,
        )

    return tenant.id, make


def test_each_kind_takes_only_its_own_ledger_account(held) -> None:
    _, make = held
    make("main", "cash")
    make("card", "card-owed", "owed_on_a_card")
    with pytest.raises(service.BankingConflict):
        make("main-2", "card-owed")
    with pytest.raises(service.BankingConflict):
        make("card-2", "cash", "owed_on_a_card")


def test_a_card_is_in_none_of_the_cash_lists(db, held) -> None:
    tenant_id, make = held
    make("main", "cash")
    make("card", "card-owed", "owed_on_a_card")
    assert _ledger_accounts(db, tenant_id) == {"main main": "cash"}
    assert _card_accounts(db, tenant_id) == {"card card": "card-owed"}
    assert cash_accounts.not_cash(db, tenant_id) == []


def test_what_an_account_holds_never_changes(db, held) -> None:
    _, make = held
    card = make("card", "card-owed", "owed_on_a_card")
    card.holds = "our_money"
    with pytest.raises(ConflictError):
        db.flush()


def test_customers_are_never_told_to_pay_into_a_card(db, held) -> None:
    tenant_id, make = held
    card = make("card", "card-owed", "owed_on_a_card")
    with pytest.raises(ConflictError, match="card account"):
        customer_accounts.offer_to_customers(
            db,
            tenant_id=tenant_id,
            account_id=card.id,
            account_name="Made-up",
            bank_name="Made-up Bank",
            routing_code="",
            reason="asked",
            actor_id=str(uuid4()),
        )


def test_a_card_file_may_show_spending_as_plus() -> None:
    assert _signed({"charged": "10750"}) == -10750
    assert _signed({"charged": "-2150"}) == 2150
    assert _signed({"charged": "1", "amount": "1"}) is None


@pytest.mark.parametrize(("holds", "sign"), [("owed_on_a_card", -1), ("our_money", 1)])
def test_a_statements_balances_are_typed_as_on_paper(holds: str, sign: int) -> None:
    account = SimpleNamespace(holds=holds)
    context = SimpleNamespace(
        choices={"account": str(uuid4())},
        db=SimpleNamespace(get=lambda *a: account),
    )
    assert statement_import._ours(context) == sign


@pytest.mark.parametrize(("holder", "refused"), [({}, False), ({"c": True}, True)])
def test_a_card_line_is_refused_only_while_somebody_books_it(
    monkeypatch: pytest.MonkeyPatch, holder: dict[str, bool], refused: bool
) -> None:
    line = SimpleNamespace(
        statement_id=uuid4(), is_matched=False, check_state="", direction="debit"
    )
    account = SimpleNamespace(holds="owed_on_a_card")
    statement = SimpleNamespace(account_id=uuid4())
    found = {
        commands.BankStatementLine: line,
        commands.BankStatement: statement,
        commands.BankAccount: account,
    }
    monkeypatch.setattr(commands, "_one", lambda _locked, model, _id: found[model])
    monkeypatch.setattr(commands, "object_session", lambda _row: object())
    monkeypatch.setattr(
        commands,
        "_may_name_account",
        stand_in(commands._may_name_account, lambda *a: True),
    )
    monkeypatch.setattr(commands, "_ledger_account", lambda _account: uuid4())
    monkeypatch.setattr(
        commands,
        "_other_account",
        stand_in(commands._other_account, lambda *a: uuid4()),
    )
    monkeypatch.setattr(commands, "_may_change_matches", lambda _statement: None)
    monkeypatch.setattr(
        commands.ledger_accounts,
        "refusal",
        stand_in(commands.ledger_accounts.refusal, lambda *a: None),
    )
    monkeypatch.setattr(
        commands,
        "_CARD_BOOKERS",
        {name: (lambda *a, said=said: said) for name, said in holder.items()},
    )
    value = SimpleNamespace(statement_line_id=None, rule_id=None, reason="why")
    found_refusal = commands._book_blocked(SimpleNamespace(tenant_id=uuid4()), value)
    assert (found_refusal is not None) is refused
