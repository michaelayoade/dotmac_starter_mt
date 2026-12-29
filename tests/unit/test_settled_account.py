"""The account a settled document used: read by what each line was for, and asked
for on a line. The real ledger; made-up data; written, not yet run."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from dotmac_accounting import ledger as port
from dotmac_accounting import roles, used_accounts
from dotmac_accounting.contracts import (
    AccountClass,
    CreateAccountCategory,
    NormalBalance,
)
from dotmac_accounting.models import Account, JournalEntry, JournalLine, metadata_table
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.refused_entry import entry_from, kept_form
from dotmac_accounting.service import create_account_category
from dotmac_kernel import booking
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.booking import (
    Entry,
    LedgerRefusal,
    Line,
    OrderKeeper,
    RoleAccount,
    booked_accounts,
    declare_role_account,
    kept_lines,
)
from dotmac_kernel.models import BookingOrderSent
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_kept_taken_back import _account
from tests.unit.test_accounting_service import (  # noqa: F401
    TENANT,
    _chart_and_period,
    db,
)

OWNER = "case_expenses"
_new_account: Callable[..., Account] = _account
DAY = date(2026, 8, 5)
TEN = Decimal(10)


def _role(role: str, kind: str, *keys: str) -> dict[str, object]:
    return {
        "role": role,
        "mapping_keys": list(keys),
        "required_keys": [],
        "allowed_classes": [kind],
        "wildcard_allowed": False,
        "meaning": role,
        "tax_phase": None,
    }


class Books:
    """Costs by category, two debts and a bank; ``held`` is where each role is set
    today, and a case moves it."""

    def __init__(self, db: Any) -> None:
        self.db = db
        scope, bank, _, _ = _chart_and_period(db)
        debts = create_account_category(
            db,
            scope=scope,
            command=CreateAccountCategory("debt", "Debts", AccountClass.LIABILITY),
        )
        costs = create_account_category(
            db,
            scope=scope,
            command=CreateAccountCategory("cost", "Costs", AccountClass.EXPENSE),
        )
        self.ids: dict[str, uuid.UUID] = {"bank": bank.id}
        for code, group, side in (
            ("2100", debts, NormalBalance.CREDIT),
            ("2200", debts, NormalBalance.CREDIT),
            ("2300", debts, NormalBalance.CREDIT),
            ("6100", costs, NormalBalance.DEBIT),
            ("6200", costs, NormalBalance.DEBIT),
        ):
            self.ids[code] = _new_account(db, scope, code, group, side).id
        self.held = {
            "owed": "2100",
            "withheld": "2200",
            "T-12": "6100",
            "T-13": "6200",
        }
        catalogue = RoleCatalogue.from_data(
            {
                "owner": OWNER,
                "version": "1",
                "roles": [
                    _role("cost", "EXPENSE", "expense_category"),
                    _role("owed", "LIABILITY"),
                    _role("withheld", "LIABILITY"),
                ],
            }
        )
        catalogues = RoleCatalogueRegistry()
        catalogues.register(catalogue)
        self.ledger = port.AccountingLedger(catalogues)
        for role in ("owed", "withheld"):
            declare_role_account(OWNER, role, self._set_to(role))
        declare_role_account(
            OWNER,
            "cost",
            lambda db, t, keys: self.ids[self.held[keys["expense_category"]]],
        )

    def _set_to(self, role: str) -> RoleAccount:
        def answer(db: Any, t: uuid.UUID, keys: Mapping[str, str]) -> uuid.UUID:
            return self.ids[self.held[role]]

        return answer

    def book(self, kind: str, *lines: Line) -> uuid.UUID:
        document = uuid.uuid4()
        self.ledger.book(
            self.db,
            tenant_id=TENANT,
            owner=OWNER,
            kind=kind,
            document_id=document,
            entry=Entry(DAY, "NGN", lines),
            actor_id="made up",
        )
        return document

    def accounts(self, document: uuid.UUID) -> list[str]:
        codes = {one: code for code, one in self.ids.items()}
        rows = self.db.scalars(
            select(JournalLine.account_id)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_id)
            .where(JournalEntry.source_document_id == str(document))
            .order_by(JournalLine.line_number)
        )
        return [codes[one] for one in rows]

    def used(
        self, document: uuid.UUID, *lines: Line
    ) -> dict[tuple[str, str], str] | None:
        """`booked_accounts`, by role and the value of its key."""
        codes = {one: code for code, one in self.ids.items()}
        found = booked_accounts(self.db, TENANT, OWNER, "claim", document, lines)
        if found is None:
            return None
        return {
            (role, keys[0][1] if keys else ""): codes[one]
            for (role, keys), one in found.items()
        }


@pytest.fixture
def books(db: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Books]:
    monkeypatch.setattr(booking, "_role_accounts", {})
    monkeypatch.setattr(roles, "_rules", stand_in(roles._rules, lambda *a: {}))
    monkeypatch.setattr(
        port,
        "_functional_currency",
        stand_in(port._functional_currency, lambda *_: "NGN"),
    )
    made = Books(db)
    monkeypatch.setattr(booking, "_ledger", made.ledger)
    months = metadata_table("fiscal_periods")
    with _steps_by_action([metadata_table("journal_entries"), months], [months]):
        yield made


def _cost(category: str, amount: Decimal = TEN) -> Line:
    return Line(role="cost", keys=(("expense_category", category),), debit=amount)


OWED = Line(role="owed", credit=TEN)


def _pays(claim: uuid.UUID, *, asks: bool) -> Line:
    return Line(
        role="owed", debit=TEN, settles=(OWNER, "claim", claim), as_settled=asks
    )


@pytest.mark.parametrize("taken_back", [False, True])
def test_a_line_asks_for_the_account_of_what_it_pays(
    books: Books, taken_back: bool
) -> None:
    claim = books.book("claim", _cost("T-12"), OWED)
    if taken_back:
        books.ledger.reverse(
            books.db,
            tenant_id=TENANT,
            owner=OWNER,
            kind="claim",
            document_id=claim,
            day=DAY,
            reason="made up",
            actor_id="made up",
        )
    books.held["owed"] = "2300"
    bank = Line(books.ids["bank"], credit=TEN)
    # a line that names an account stands first in the entry
    asked = books.book("payment", _pays(claim, asks=True), bank)
    assert books.accounts(asked) == ["bank", "2100"]
    # not asked for: the ledger doesn't take it by itself
    plain = books.book("payment", _pays(claim, asks=False), bank)
    assert books.accounts(plain) == ["bank", "2300"]
    # a named account stays
    named = replace(_pays(claim, asks=False), account_id=books.ids["2200"], role="")
    assert books.accounts(books.book("payment", named, bank)) == ["2200", "bank"]


def test_two_accounts_it_could_be_are_refused_in_words(books: Books) -> None:
    five = Decimal(5)
    claim = books.book(
        "claim",
        _cost("T-12"),
        replace(OWED, credit=five),
        Line(role="withheld", credit=five),
    )
    bank = Line(books.ids["bank"], credit=TEN)
    with pytest.raises(LedgerRefusal, match="more than one account .*2100, 2200"):
        books.book("payment", _pays(claim, asks=True), bank)


def _keep(books: Books, *lines: Line) -> uuid.UUID:
    """Kept while there were no books, then booked from what was kept."""
    document = uuid.uuid4()
    about: dict[str, Any] = {
        "tenant_id": TENANT,
        "owner": OWNER,
        "kind": "claim",
        "document_id": document,
        "actor_id": "made up",
    }
    entry = Entry(DAY, "NGN", lines)
    OrderKeeper().book(books.db, **about, entry=entry)
    kept = kept_lines(booking._as_said(entry))
    books.ledger.book(books.db, **about, entry=replace(entry, lines=kept))
    # as the press does in the same save (`commands._book_from_kept`)
    used_accounts.note_made_from_kept(books.db, TENANT, (OWNER, "claim", document))
    return document


def test_what_was_kept_answers_by_its_role_also_with_two(books: Books) -> None:
    five = Decimal(5)
    claim = _keep(
        books,
        _cost("T-12"),
        replace(OWED, credit=five),
        Line(role="withheld", credit=five),
    )
    books.held |= {"owed": "2300", "withheld": "2300"}
    bank = Line(books.ids["bank"], credit=TEN)
    assert books.accounts(books.book("payment", _pays(claim, asks=True), bank)) == [
        "bank",
        "2100",
    ]


def test_only_a_claim_in_the_opening_balances_takes_todays_account(
    books: Books,
) -> None:
    """One that has no entry because it waits, or was refused, is booked first."""
    bank = Line(books.ids["bank"], credit=TEN)
    claim = uuid.uuid4()
    with pytest.raises(LedgerRefusal, match=f"claim {claim} is not in the books yet"):
        books.book("payment", _pays(claim, asks=True), bank)
    books.db.add(
        BookingOrderSent(tenant_id=TENANT, owner=OWNER, order_id=claim, part="odoc")
    )
    books.db.flush()
    paid = books.book("payment", _pays(claim, asks=True), bank)
    assert books.accounts(paid) == ["bank", "2100"]


@pytest.mark.parametrize("kept", [False, True])
def test_the_accounts_used_are_read_by_purpose(books: Books, kept: bool) -> None:
    """Whatever order the lines are given in: their amounts tell them apart."""
    lines = (_cost("T-13", TEN + 1), _cost("T-12"), replace(OWED, credit=TEN * 2 + 1))
    claim = _keep(books, *lines) if kept else books.book("claim", *lines)
    books.held |= {"owed": "2300", "T-12": "6200", "T-13": "6100"}
    said = {("cost", "T-12"): "6100", ("cost", "T-13"): "6200", ("owed", ""): "2100"}
    assert books.used(claim, *lines) == said
    assert books.used(claim, *reversed(lines)) == said
    # another amount, or another line: it is not that entry
    other = (_cost("T-13", TEN - 1), _cost("T-12", TEN + 2), lines[2])
    assert books.used(claim, *other) is None
    assert books.used(claim, *lines[1:]) is None
    assert books.used(uuid.uuid4(), *lines) is None


@pytest.mark.parametrize("turned", [False, True])
def test_two_equal_amounts_are_told_apart_only_where_they_were_kept(
    books: Books, turned: bool
) -> None:
    """D-2557. Booked at once, nothing says which was which: refused in words, in
    whatever order they are given."""
    lines = (_cost("T-13"), _cost("T-12"), replace(OWED, credit=TEN * 2))
    asked = lines[::-1] if turned else lines
    kept = _keep(books, *lines)
    at_once = books.book("claim", *lines)
    books.held |= {"owed": "2300", "T-12": "6200", "T-13": "6100"}
    assert books.used(kept, *asked) == {
        ("cost", "T-12"): "6100",
        ("cost", "T-13"): "6200",
        ("owed", ""): "2100",
    }
    with pytest.raises(
        LedgerRefusal, match="cost T-12 and cost T-13, on 6100 and 6200: nobody"
    ):
        books.used(at_once, *asked)
    # what was kept is held to its own lines: no other amount, and none missing
    other = (_cost("T-13", TEN - 1), _cost("T-12", TEN + 1), lines[2])
    assert books.used(kept, *other) is None
    assert books.used(kept, *lines[1:]) is None
    # on one account there is nothing to tell apart
    books.held |= {"T-12": "6100"}
    same = books.book("claim", *lines)
    assert books.used(same, *asked) == {
        ("cost", "T-12"): "6100",
        ("cost", "T-13"): "6100",
        ("owed", ""): "2300",
    }


def test_a_kept_order_says_nothing_of_an_entry_made_at_once(books: Books) -> None:
    """Kept in one order; with Accounting on again booked in the other, before
    anybody pressed. The kept order would exchange the two accounts."""
    lines = (_cost("T-13"), _cost("T-12"), replace(OWED, credit=TEN * 2))
    document = uuid.uuid4()
    about: dict[str, Any] = {
        "tenant_id": TENANT,
        "owner": OWNER,
        "kind": "claim",
        "document_id": document,
        "actor_id": "made up",
    }
    OrderKeeper().book(books.db, **about, entry=Entry(DAY, "NGN", lines))
    turned = (lines[1], lines[0], lines[2])
    books.ledger.book(books.db, **about, entry=Entry(DAY, "NGN", turned))
    assert books.accounts(document) == ["6100", "6200", "2100"]
    with pytest.raises(LedgerRefusal, match="nobody can say which is whose"):
        books.used(document, *lines)
    # what is owed stands alone on its side: it is still paid where it stands
    books.held["owed"] = "2300"
    bank = Line(books.ids["bank"], credit=TEN * 2)
    owed = replace(_pays(document, asks=True), debit=TEN * 2)
    assert books.accounts(books.book("payment", owed, bank)) == ["bank", "2100"]


@pytest.mark.parametrize("kept", [False, True])
def test_a_line_with_a_code_stands_before_those_with_a_role(
    books: Books, kept: bool
) -> None:
    """D-2557: the cost is said first, the code of the same amount is written
    first."""
    by_code = Line(role="account_code", keys=(("code", "6200"),), debit=TEN)
    lines = (_cost("T-12"), by_code, replace(OWED, credit=TEN * 2))
    claim = _keep(books, *lines) if kept else books.book("claim", *lines)
    assert books.accounts(claim) == ["6200", "6100", "2100"]
    assert books.used(claim, *lines) == {
        ("account_code", "6200"): "6200",
        ("cost", "T-12"): "6100",
        ("owed", ""): "2100",
    }


def test_nobody_answers_without_books(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    claim = books.book("claim", _cost("T-12"), OWED)
    for ledger in (None, OrderKeeper()):
        monkeypatch.setattr(booking, "_ledger", ledger)
        assert books.used(claim, _cost("T-12"), OWED) is None


def test_tax_that_may_stand_last_is_never_guessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tax due at once stands last in the entry. With the tax as large as the sale
    nobody can tell the two apart."""
    owed, sale, tax = (uuid.uuid4() for _ in range(3))
    catalogue = RoleCatalogue.from_data(
        {
            "owner": OWNER,
            "version": "1",
            "roles": [
                _role("owed", "ASSET"),
                _role("sale", "REVENUE"),
                {
                    **_role("tax", "LIABILITY", "tax_code_id"),
                    "required_keys": ["document_issued_on"],
                    "tax_phase": "due",
                },
            ],
        }
    )

    def ask(amount: Decimal) -> object:
        lines = (
            Line(role="owed", debit=TEN + amount),
            Line(role="tax", keys=(("tax_code_id", "V"),), credit=amount),
            Line(role="sale", credit=TEN),
        )
        written = [
            used_accounts._Booked(owed, TEN + amount, Decimal(0)),
            used_accounts._Booked(sale, Decimal(0), TEN),
            used_accounts._Booked(tax, Decimal(0), amount),
        ]
        for name, answer in (
            ("booked_entry", object()),
            ("_kept_as", None),
            ("_booked_lines", written),
            ("_codes", ["2300", "4000"]),
        ):
            real = getattr(used_accounts, name)
            monkeypatch.setattr(
                used_accounts, name, stand_in(real, lambda *a, answer=answer: answer)
            )
        db: Any = None
        return used_accounts.accounts_used(
            db, TENANT, catalogue, (OWNER, "claim", uuid.uuid4()), lines
        )

    assert ask(Decimal(1)) == {("owed", ()): owed, ("sale", ()): sale}
    with pytest.raises(LedgerRefusal, match="sale and tax V, on 2300 and 4000"):
        ask(TEN)


# ── the word on the line, wherever an entry is kept ──────────────────────────


def test_the_word_is_kept_and_is_part_of_what_was_asked() -> None:
    claim, bank = uuid.uuid4(), Line(uuid.uuid4(), credit=TEN)
    asks = Entry(DAY, "NGN", (_pays(claim, asks=True), bank))
    plain = Entry(DAY, "NGN", (_pays(claim, asks=False), bank))
    for entry in (asks, plain):
        assert set(kept_lines(booking._as_said(entry))) == set(entry.lines)
        assert entry_from(kept_form(entry)) == entry
    assert port.content_of(asks) != port.content_of(plain)
    # an entry without the word reads and is kept as it always was
    assert "as_settled" not in str((booking._as_said(plain), kept_form(plain)))


def test_the_word_needs_a_role_and_a_settled_document() -> None:
    with pytest.raises(ValueError, match="settled document"):
        Line(role="owed", debit=TEN, as_settled=True)
    with pytest.raises(ValueError, match="settled document"):
        Line(uuid.uuid4(), debit=TEN, settles=("a", "b", uuid.uuid4()), as_settled=True)
