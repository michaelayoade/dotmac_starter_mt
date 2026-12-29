"""Banking on the money road: what two matches at once, a stale approval, an
undone match and a transfer do. Made-up data only."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import dotmac_banking as banking
import pytest
from cryptography.fernet import Fernet
from dotmac_banking import bankfile
from dotmac_banking.commands import same_statement_line
from dotmac_banking.models import (
    TENANT_MODELS,
    BankAccount,
    BankStatement,
    BankStatementLine,
    BankTransfer,
    CashAccountObservation,
    Reconciliation,
)
from dotmac_kernel import booking, command_guard, settings_crypto
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.record_actions import LaterFirst, carry_out
from dotmac_kernel.testing.commands import Actor, tenant_session
from sqlalchemy import create_engine, select, text

from tests.record_app_key import record_app_key
from tests.test_command_kit_postgres import (
    _keeper,
    database,  # noqa: F401 -- the fixture
)

NGN = Currency("NGN", 2)
_DAY = date(2026, 12, 1)
_RIGHTS = frozenset(spec.code for spec in banking.module.permissions)


class Orders:
    """A ledger that keeps orders and books nothing: accounting switched off."""

    def book(self, db, **said):
        return None

    def reverse(self, db, **said):
        return None

    def not_booked(self, db, **said):
        pass

    def booked(self, db, **said):
        return None


@pytest.fixture(scope="module")
def tables(database) -> tuple[str, str]:  # noqa: F811
    owner_url, app_url = database
    owner = create_engine(owner_url)
    with owner.begin() as connection:
        connection.execute(text("CREATE SCHEMA mod_banking"))
        connection.execute(text("GRANT USAGE ON SCHEMA mod_banking TO app_user"))
        Base.metadata.create_all(
            connection, tables=[model.__table__ for model in TENANT_MODELS]
        )
        connection.execute(
            text(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "
                "mod_banking TO app_user"
            )
        )
    record_app_key(owner)  # with none, everything outside waits (D-1558)
    owner.dispose()
    return database


@dataclass
class Bank:
    actor: Actor
    one: uuid.UUID
    two: uuid.UUID

    def run(self, work) -> Any:
        with tenant_session(self.actor.engine, self.actor.tenant_id) as db:
            self.actor.sign_in(db)
            return work(self.actor.context(db), db)

    def key(self) -> Key:
        return Key("form", uuid.uuid4().hex)

    def money(self, amount: str) -> Money:
        return Money.of(amount, NGN)

    def statement(self, *amounts: str, reference: str = "A") -> list[uuid.UUID]:
        lines = tuple(
            banking.StatementLineInput(
                line_number=n,
                transaction_date=_DAY,
                direction=banking.StatementLineDirection.CREDIT,
                amount=self.money(amount),
                external_ref=f"x{n}",
                description="Money in",
                reference=reference,
            )
            for n, amount in enumerate(amounts, 1)
        )
        total = sum((Decimal(a) for a in amounts), Decimal(0))
        ref = uuid.uuid4().hex
        value = banking.BankStatementInput(
            account_id=self.two,
            statement_ref=ref,
            period_start=_DAY,
            period_end=_DAY,
            opening_balance=self.money("0"),
            closing_balance=Money.of(total, NGN),
            source_ref=ref,
            source_version="1",
            evidence_ref="made-up",
            lines=lines,
        )
        answer = self.run(
            lambda ctx, _: banking.import_bank_statement(ctx, value, key=self.key())
        )
        return self.run(
            lambda _, db: list(
                db.scalars(
                    select(BankStatementLine.id)
                    .where(BankStatementLine.statement_id == answer.record_id)
                    .order_by(BankStatementLine.line_number)
                )
            )
        )

    def seen(self, amount: str, ref: str | None = None) -> uuid.UUID:
        value = banking.CashObservationInput(
            account_id=self.two,
            effective_on=_DAY,
            direction=banking.StatementLineDirection.CREDIT,
            amount=self.money(amount),
            source_ref=ref or uuid.uuid4().hex,
            source_version="1",
            evidence_ref="made-up",
            description="Receipt",
        )
        return self.run(
            lambda ctx, _: banking.record_cash_observation(ctx, value, key=self.key())
        ).record_id

    def match(self, line: uuid.UUID, seen: uuid.UUID, amount: str) -> uuid.UUID:
        value = banking.MatchInput(line, ((seen, self.money(amount)),))
        return self.run(
            lambda ctx, _: banking.accept_match(ctx, value, key=self.key())
        ).record_id

    def undo(self, match: uuid.UUID) -> None:
        self.run(
            lambda ctx, _: banking.undo_match(
                ctx, match, reason="wrong", key=self.key()
            )
        )

    def header(self, line: uuid.UUID) -> BankStatement:
        def read(_, db):
            found = db.get(BankStatementLine, line)
            header = db.get(BankStatement, found.statement_id)
            db.expunge(header)
            return header

        return self.run(read)

    def prepare(self, line: uuid.UUID) -> uuid.UUID:
        statement = self.header(line).id
        return self.run(
            lambda ctx, _: banking.prepare_reconciliation(
                ctx, statement, self.money("0"), key=self.key()
            )
        ).record_id

    def approve(self, reconciliation: uuid.UUID) -> None:
        self.run(
            lambda ctx, _: banking.approve_reconciliation(
                ctx, reconciliation, key=self.key()
            )
        )

    def transfer(self, reference: str) -> uuid.UUID:
        value = banking.TransferInput(
            reference, self.one, self.two, _DAY, self.money("25")
        )
        return self.run(
            lambda ctx, _: banking.record_transfer(ctx, value, key=self.key())
        ).record_id

    def reverse(self, transfer: uuid.UUID) -> None:
        self.run(
            lambda ctx, _: carry_out(
                ctx,
                BankTransfer,
                "reverse",
                transfer,
                key=self.key(),
                reason="wrong",
                day=_DAY,
            )
        )


@pytest.fixture
def bank(tables, monkeypatch) -> Iterator[Bank]:
    monkeypatch.setenv(settings_crypto.KEY_ENV_VAR, Fernet.generate_key().decode())
    owner_url, app_url = tables
    owner, engine = create_engine(owner_url), create_engine(app_url)
    install_audit_actions(AuditActionRegistry.from_manifests([banking.module]))
    catalogue = active_permissions()
    install_permissions(PermissionCatalogue.from_manifests([banking.module]))
    command_guard.guard([banking.module])
    booking.bind_ledger(Orders())
    tenant_id = uuid.uuid4()
    with owner.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, 'T')"),
            {"i": tenant_id, "s": f"t-{tenant_id.hex[:10]}"},
        )
    person = _keeper(owner, tenant_id, "keeper")
    made = Bank(
        Actor(engine, tenant_id, str(person), _RIGHTS), uuid.uuid4(), uuid.uuid4()
    )

    def accounts(_, db):
        institution = banking.create_bank_institution(
            db,
            tenant_id=tenant_id,
            command=banking.BankInstitutionInput("made-up", "Made-up Bank", "NG"),
        )
        for name in ("one", "two"):
            account = banking.create_bank_account(
                db,
                tenant_id=tenant_id,
                command=banking.BankAccountInput(
                    institution.id, name, name, f"000-{name}", "current", NGN
                ),
            )
            setattr(made, name, account.id)

    made.run(accounts)
    try:
        yield made
    finally:
        booking.bind_ledger(None)
        install_permissions(catalogue)
        engine.dispose()
        owner.dispose()


def test_every_matched_line_is_counted(bank: Bank) -> None:
    first, second = bank.statement("10", "20")
    bank.match(first, bank.seen("10"), "10")
    bank.match(second, bank.seen("20"), "20")
    assert bank.header(first).matched_lines == 2


def test_an_undone_match_can_be_made_again(bank: Bank) -> None:
    (line,) = bank.statement("10")
    seen = bank.seen("10")
    bank.undo(bank.match(line, seen, "10"))
    assert bank.header(line).matched_lines == 0
    bank.match(line, seen, "10")
    assert bank.header(line).matched_lines == 1


def test_money_that_never_came_is_unmatched_first(bank: Bank) -> None:
    (line,) = bank.statement("10")
    seen = bank.seen("10", "payment:1")
    match = bank.match(line, seen, "10")

    def withdraw(ctx, _):
        return banking.withdraw_cash_observation(
            ctx, seen, reason="booked twice", key=bank.key()
        )

    with pytest.raises(LaterFirst):
        bank.run(withdraw)
    assert bank.run(
        lambda _, db: banking.matches_of_source(db, bank.actor.tenant_id, "payment:1")
    )
    bank.undo(match)
    bank.run(withdraw)


def test_money_recorded_after_preparing_is_left_over_not_a_difference(
    bank: Bank,
) -> None:
    (line,) = bank.statement("10")
    bank.match(line, bank.seen("10"), "10")
    reconciliation = bank.prepare(line)
    bank.seen("5")
    bank.approve(reconciliation)

    def left(_, db):
        return db.get(Reconciliation, reconciliation).left_over

    assert [(x["side"], Decimal(x["amount"])) for x in bank.run(left)] == [
        ("ours_only", Decimal(5))
    ]


def test_a_wrong_opening_is_a_difference(bank: Bank) -> None:
    (line,) = bank.statement("10")
    statement = bank.header(line).id
    reconciliation = bank.run(
        lambda ctx, _: banking.prepare_reconciliation(
            ctx, statement, bank.money("1"), key=bank.key()
        )
    ).record_id
    with pytest.raises(ConflictError, match="difference"):
        bank.approve(reconciliation)


def test_an_approved_one_is_corrected_and_done_again(bank: Bank) -> None:
    (line,) = bank.statement("10")
    first = bank.prepare(line)
    bank.approve(first)
    bank.run(
        lambda ctx, _: banking.reopen_reconciliation(
            ctx, first, reason="wrong day", key=bank.key()
        )
    )
    assert bank.header(line).status == "imported"
    bank.approve(bank.prepare(line))


def test_the_same_line_on_a_second_statement_waits_to_be_confirmed(
    bank: Bank,
) -> None:
    bank.statement("10")
    (again,) = bank.statement("10")
    seen = bank.seen("10")
    with pytest.raises(ConflictError, match="twice"):
        bank.match(again, seen, "10")
    bank.run(lambda ctx, _: banking.confirm_statement_line(ctx, again, key=bank.key()))
    bank.match(again, seen, "10")


def test_a_line_that_is_the_same_is_tied_and_counted_once(bank: Bank) -> None:
    (first,) = bank.statement("10")
    (again,) = bank.statement("10")
    bank.run(lambda ctx, _: same_statement_line(ctx, again, key=bank.key()))

    def tied(_, db):
        line = db.get(BankStatementLine, again)
        return line.check_state, line.same_as_id

    assert bank.run(tied) == ("double", first)
    seen = bank.seen("10")
    with pytest.raises(ConflictError, match="other line counts"):
        bank.match(again, seen, "10")
    bank.match(first, seen, "10")


def test_an_account_number_is_sealed_and_held_once(bank: Bank) -> None:
    def held(_, db):
        account = db.get(BankAccount, bank.one)
        return account.number_end, repr(account.number_secret_sealed)

    assert bank.run(held) == ("-one", "Set")

    def again(_, db):
        institution = db.get(BankAccount, bank.one).institution_id
        banking.create_bank_account(
            db,
            tenant_id=bank.actor.tenant_id,
            command=banking.BankAccountInput(
                institution, "three", "three", "000-one", "current", NGN
            ),
        )

    with pytest.raises(ConflictError, match="already has this number"):
        bank.run(again)


def test_one_person_approves_unless_set_otherwise_and_then_nothing_moves(
    bank: Bank,
) -> None:
    (line,) = bank.statement("10")
    match = bank.match(line, bank.seen("10"), "10")
    bank.approve(bank.prepare(line))
    assert bank.header(line).status == "reconciled"
    with pytest.raises(ConflictError):
        bank.undo(match)


def test_a_transfer_is_suggested_only_by_its_reference(bank: Bank) -> None:
    (line,) = bank.statement("25", reference="TR-2")
    bank.transfer("TR-1")
    wanted = bank.transfer("TR-2")

    def suggest(_, db):
        policy = banking.create_match_policy(
            db,
            tenant_id=bank.actor.tenant_id,
            command=banking.MatchPolicyInput(
                uuid.uuid4().hex,
                "Amount and date",
                Decimal(0),
                3,
                "none",
                60,
                40,
                0,
                50,
            ),
        )
        found = banking.suggest_matches(
            db,
            tenant_id=bank.actor.tenant_id,
            statement_line_id=line,
            policy_id=policy.id,
        )
        return [
            db.get(CashAccountObservation, item.observation_id).source_ref
            for item in found
        ]

    assert bank.run(suggest) == [f"banking.transfer:{wanted}"]


def test_a_matched_transfer_is_unmatched_before_it_is_reversed(bank: Bank) -> None:
    (line,) = bank.statement("25", reference="TR-9")
    transfer = bank.transfer("TR-9")
    seen = bank.run(
        lambda _, db: db.scalar(
            select(CashAccountObservation.id).where(
                CashAccountObservation.source_ref == f"banking.transfer:{transfer}",
                CashAccountObservation.direction == "credit",
            )
        )
    )
    match = bank.match(line, seen, "25")
    with pytest.raises(LaterFirst):
        bank.reverse(transfer)
    bank.undo(match)
    bank.reverse(transfer)
    # the reference is free again
    bank.transfer("TR-9")


def _button(bank: Bank, reconciliation: uuid.UUID, code: str, **said) -> None:
    bank.run(
        lambda ctx, _: carry_out(
            ctx, Reconciliation, code, reconciliation, key=bank.key(), **said
        )
    )


def test_only_an_unapproved_reconciliation_is_deleted(bank: Bank) -> None:
    (line,) = bank.statement("10")
    bank.match(line, bank.seen("10"), "10")
    reconciliation = bank.prepare(line)
    _button(bank, reconciliation, "delete")
    assert bank.run(lambda _, db: db.get(Reconciliation, reconciliation)) is None
    again = bank.prepare(line)
    bank.approve(again)
    with pytest.raises(ConflictError):
        _button(bank, again, "delete")
    _button(bank, again, "correct", reason="wrong")
    assert bank.header(line).status == "imported"


def _card(bank: Bank) -> uuid.UUID:
    """A card account beside the two, at the same bank."""

    def make(_, db):
        first = db.get(BankAccount, bank.one)
        return banking.service.add_bank_account(
            db,
            tenant_id=bank.actor.tenant_id,
            institution_id=first.institution_id,
            account_code="card",
            account_name="card",
            account_type_code="card",
            currency=NGN,
            cash_account_ref=None,
            number=None,
            holds="owed_on_a_card",
        ).id

    return bank.run(make)


def test_money_is_not_moved_out_of_a_card_account(bank: Bank) -> None:
    card = _card(bank)
    value = banking.TransferInput("TR-CARD", card, bank.one, _DAY, bank.money("25"))
    with pytest.raises(ConflictError, match="card account"):
        bank.run(lambda ctx, _: banking.record_transfer(ctx, value, key=bank.key()))
    paid = banking.TransferInput("TR-PAY", bank.one, card, _DAY, bank.money("25"))
    bank.run(lambda ctx, _: banking.record_transfer(ctx, paid, key=bank.key()))


def test_no_payment_file_is_paid_from_a_card_account(
    bank: Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = _card(bank)
    # the account is refused before any payment is read
    monkeypatch.setattr(bankfile, "_source", lambda kind: None)
    monkeypatch.setattr(bankfile, "_ask_right", lambda ctx, source: None)
    with pytest.raises(ConflictError, match="card account"):
        bank.run(
            lambda ctx, _: banking.make_bank_file(
                ctx, card, (("made_up", uuid.uuid4()),), key=bank.key()
            )
        )
