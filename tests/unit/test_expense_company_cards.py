"""What must hold for company cards: each line is booked to the waiting account
on its day; a card claim, private spending and money back take it from there;
what is owed to staff never holds card money; private spending is never paid
out; a second approver for any amount; only the last four digits are kept."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_approvals import DecisionAction, get_run
from dotmac_banking.cash_accounts import why_refused
from dotmac_expenses import (
    advance_approval,
    approval,
    bank_pay,
    booking_claims,
    cards,
    cards_banking_link,
    money,
    month,
    proof,
    second,
    service,
)
from dotmac_expenses.card_settings import (
    CARD_CATEGORIES,
    CARD_RATE_ACCOUNT,
    CARD_WAITING_ACCOUNT,
    SAME_AMOUNT_DAYS,
)
from dotmac_expenses.contracts import (
    ClaimLineDraft,
    Conflict,
    CreateClaim,
    InvalidCommand,
    InvalidLifecycle,
    NotPermitted,
    ReviseClaim,
)
from dotmac_expenses.liability import claim_liability_outstanding
from dotmac_expenses.models import (
    AdvanceKind,
    AdvanceUse,
    CardHolding,
    CardLine,
    CardLineState,
    CashAdvance,
    ClaimLiability,
    CompanyCard,
    ExpenseCategory,
    ExpenseClaim,
    PaidBy,
)
from dotmac_expenses.money_settings import ADVANCE_ACCOUNT, OWED_ACCOUNT
from dotmac_kernel.booking import unrevalued_accounts
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype import OWN_ACTIONS, OWN_KINDS
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy.orm import Session

from tests.expense_flow import (
    APPROVAL_TABLES,
    APPROVER,
    OneApprover,
    arranged,
    install_approvals,
    sign_in,
    submit,
)
from tests.unit.test_expenses_money import (
    ACCOUNTS,
    BANK,
    FUEL,
    ME,
    NOW,
    OTHER,
    TENANT,
    _as,
    _Books,
    books,
    db,
)

__all__ = ["books", "db"]  # the fixtures, used by name

WAITING, CARD_ACCOUNT = uuid.uuid4(), uuid.uuid4()
SPENT = date(2026, 3, 2)


@pytest.fixture
def card(db: Session, books: _Books, monkeypatch: pytest.MonkeyPatch) -> uuid.UUID:
    monkeypatch.setitem(ACCOUNTS, CARD_WAITING_ACCOUNT.key, WAITING)
    monkeypatch.setattr(cards, "account_of", lambda db, t, s: ACCOUNTS[s.key])
    monkeypatch.setitem(ACCOUNTS, CARD_RATE_ACCOUNT.key, uuid.uuid4())
    said = {
        SAME_AMOUNT_DAYS.key: 0,
        CARD_CATEGORIES.key: "",
        CARD_WAITING_ACCOUNT.key: str(WAITING),
    }
    monkeypatch.setattr(
        cards, "resolve", lambda _db, spec, **_: said.get(spec.key, "warn")
    )
    # the approval tables aren't here: somebody may approve
    monkeypatch.setattr(
        cards, "_needs_approver", stand_in(cards._needs_approver, lambda *a: None)
    )
    # people isn't here: nobody is said to have left
    monkeypatch.setattr(cards, "employment_road", lambda: None)
    monkeypatch.setattr(booking_claims, "_TAX", [])
    monkeypatch.setattr(
        money,
        "_next_advance_number",
        stand_in(money._next_advance_number, lambda *a: "ADV-C"),
    )
    monkeypatch.setattr(
        service,
        "_next_number",
        stand_in(service._next_number, lambda *a, **k: "C-CARD"),
    )
    made = cards.add_card(
        db,
        TENANT,
        cards.NewCard(
            name="Travel",
            card_kind="pay_later",
            issuer="Bank",
            last_four="4321",
            currency_code="NGN",
            starts_on=date(2026, 1, 1),
            account_id=CARD_ACCOUNT,
        ),
    )
    cards.hand_out(_as(db, OTHER), made.id, ME, date(2026, 1, 1))
    return made.id


def _said(amount: str, source: str, direction: str = "out") -> cards.Said:
    return cards.Said(SPENT, Decimal(amount), direction, source=source)


def _line(db: Session, card: uuid.UUID, amount: str = "10750") -> CardLine:
    return cards.add_lines(_as(db, OTHER), card, [_said(amount, f"t:{amount}")])[0]


def _category(db: Session) -> uuid.UUID:
    row = ExpenseCategory(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        code="travel",
        name="Travel",
        expense_account_id=FUEL,
    )
    db.add(row)
    db.flush()
    return row.id


def _approved(db: Session, claim_id: uuid.UUID) -> ExpenseClaim:
    """The approval is the approvals module's; this is its result."""
    claim = db.get(ExpenseClaim, claim_id)
    with arranged(db, ExpenseClaim):
        claim.status = "approved"
        claim.total_approved_amount = claim.total_claimed_amount
        for line in claim.lines:
            line.approved_amount = line.claimed_amount
    return claim


def test_a_line_waits_on_the_waiting_account_from_its_own_day(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card)
    assert (line.booked_day, line.holder_party_id) == (SPENT, ME)
    assert books.balance(WAITING) == Decimal("10750")
    assert books.balance(CARD_ACCOUNT) == Decimal("-10750")
    with pytest.raises(Conflict):
        _line(db, card)  # the same statement line again


def test_the_claim_takes_it_from_there_and_nobody_is_owed(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card)
    item = cards.claim_line(
        _as(db, OTHER), line.id, category_id=_category(db), description="Flight"
    )
    claim = _approved(db, item.claim_id)
    assert claim.paid_by == PaidBy.COMPANY_CARD
    money.book_claim(_as(db, OTHER), claim.id)
    assert books.balance(WAITING) == 0
    assert books.balance(CARD_ACCOUNT) == Decimal("-10750")
    assert books.balance(FUEL) == Decimal("10750")
    assert books.balance(ACCOUNTS[OWED_ACCOUNT.key]) == 0
    owed = db.query(ClaimLiability).filter_by(claim_id=claim.id).one()
    assert claim_liability_outstanding(owed) == 0
    with pytest.raises(InvalidLifecycle):
        money.pay_claim_by_hand(
            _as(db, OTHER),
            claim.id,
            from_account_id=BANK,
            day=SPENT,
            reference="T-9",
        )


def test_private_spending_is_owed_back_and_never_paid_out(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card, "4000")
    sign_in(db, TENANT, ME)  # the holder says it themself
    debt = cards.make_private(_as(db, ME), line.id)
    assert (debt.kind, debt.status) == (AdvanceKind.PRIVATE_CARD, "paid_out")
    assert line.status == CardLineState.PRIVATE
    assert books.balance(ACCOUNTS[ADVANCE_ACCOUNT.key]) == Decimal("4000")
    assert books.balance(WAITING) == 0
    with pytest.raises(InvalidLifecycle):
        money.undo_advance_payment(_as(db, OTHER), debt.id, reason="no", day=SPENT)


def test_money_back_that_repays_it_leaves_nothing(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card, "4000")
    sign_in(db, TENANT, ME)
    debt = cards.make_private(_as(db, ME), line.id)
    sign_in(db, TENANT, OTHER)
    back = cards.add_lines(_as(db, OTHER), card, [_said("4000", "t:back", "in")])[0]
    cards.repayment(_as(db, OTHER), back.id, debt.id)
    assert books.balance(WAITING) == 0
    assert books.balance(ACCOUNTS[ADVANCE_ACCOUNT.key]) == 0
    assert db.get(CashAdvance, debt.id).status == "settled"


def test_parts_come_back_up_to_the_purchase_and_leave_nothing(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    bought = _line(db, card, "2150")
    first, second, too_much = cards.add_lines(
        _as(db, OTHER),
        card,
        [
            _said("100", "t:first", "in"),
            _said("2050", "t:second", "in"),
            _said("2150", "t:whole", "in"),
        ],
    )
    cards.refund(_as(db, OTHER), first.id, bought.id)
    assert bought.status == "to_explain"
    assert cards.unexplained(db, bought) == Decimal("2050")
    with pytest.raises(InvalidLifecycle, match="more than is left"):
        cards.refund(_as(db, OTHER), too_much.id, bought.id)
    cards.refund(_as(db, OTHER), second.id, bought.id)
    assert bought.status == "matched"
    # the money of the third still waits
    assert books.balance(WAITING) == Decimal("-2150")


def test_a_line_taken_in_twice_is_counter_booked(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    first, line = cards.add_lines(
        _as(db, OTHER), card, [_said("10750", "t:a"), _said("10750", "t:b")]
    )
    with pytest.raises(NotPermitted):  # never on your own line
        cards.mark_double(_as(db, ME), line.id, first.id, "mine")
    cards.mark_double(_as(db, OTHER), line.id, first.id, "same file twice")
    assert (line.status, line.matched_line_id) == (CardLineState.DOUBLE, first.id)
    assert books.balance(WAITING) == Decimal("10750")
    assert books.balance(CARD_ACCOUNT) == Decimal("-10750")


def test_a_second_approver_for_card_money_whatever_the_amount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = {"secondary_approver": True, "secondary_approver_from": 50_000}
    monkeypatch.setattr(second, "resolve", lambda _db, spec, **_: asked[spec.key])
    monkeypatch.setattr(second, "company_currency", lambda *a: "NGN")
    said = (None, TENANT, Decimal("10000"), "NGN", SPENT)
    assert second.needed(*said) is False
    assert second.needed(*said, card=True) is True
    asked["secondary_approver"] = False
    assert second.needed(*said, card=True) is False


@pytest.mark.parametrize("number", ["5399 8311 2233 4455", "539983112233"])
def test_no_longer_card_number_is_kept(number: str) -> None:
    with pytest.raises(InvalidCommand):
        cards.no_card_number(f"POS {number}")
    with pytest.raises(InvalidCommand):
        cards.parse_statement(uuid.uuid4(), f"2026-03-02,10,out,r,{number}")


def test_the_same_line_twice_on_one_statement_is_two_lines() -> None:
    card_id = uuid.uuid4()
    row = "2026-03-02,500,out,r1,Toll,gate"
    found = cards.parse_statement(card_id, f"{row}\n{row}")
    assert len({x.source for x in found}) == 2
    # and the same statement again makes the same sources, so it is refused
    again = cards.parse_statement(card_id, f"{row}\n{row}")
    assert [x.source for x in found] == [x.source for x in again]


def test_a_closed_month_is_booked_on_the_first_open_day() -> None:
    assert cards._booking_days(date(2026, 1, 20), date(2026, 3, 11)) == [
        date(2026, 1, 20),
        date(2026, 2, 1),
        date(2026, 3, 1),
        date(2026, 3, 11),
    ]


def test_a_holder_does_only_three_things_on_their_line() -> None:
    assert OWN_KINDS["expenses.card_line"] == "holder_party_id"
    assert OWN_ACTIONS["expenses.card_line"] == {"explain", "private", "dispute"}


def test_the_card_rights_start_with_administrators() -> None:
    from dotmac_expenses.manifest import module

    found = {
        spec.code: spec.default_roles
        for spec in module.permissions
        if spec.code.startswith("expenses.cards.")
    }
    assert found == {
        f"expenses.cards.{name}": ("admin",) for name in ("read", "manage", "statement")
    }


def test_private_spending_is_never_offered_to_a_bank_file(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card, "4000")
    sign_in(db, TENANT, ME)
    debt = cards.make_private(_as(db, ME), line.id)
    # even were it to stand approved
    with arranged(db, CashAdvance):
        db.get(CashAdvance, debt.id).status = "approved"
    assert debt.id not in bank_pay._advances_waiting(db, TENANT)


def test_two_days_and_two_rates_leave_nothing_waiting(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    charged = {date(2026, 3, 2): 150000, date(2026, 3, 3): 155000}
    abroad = cards.add_card(
        db,
        TENANT,
        cards.NewCard(
            name="Dollars",
            card_kind="pay_later",
            issuer="Bank",
            last_four="9999",
            currency_code="USD",
            starts_on=date(2026, 1, 1),
            account_id=CARD_ACCOUNT,
        ),
    )
    cards.hand_out(_as(db, OTHER), abroad.id, ME, date(2026, 1, 1))
    lines = cards.add_lines(
        _as(db, OTHER),
        abroad.id,
        [
            cards.Said(
                day,
                Decimal(100),
                "out",
                source=f"usd:{day}",
                home_amount=Decimal(amount),
            )
            for day, amount in charged.items()
        ],
    )
    assert [x.booked_amount for x in lines] == [Decimal(150000), Decimal(155000)]
    category = _category(db)
    items = [
        cards.claim_line(
            _as(db, OTHER), x.id, category_id=category, description="Hosting"
        )
        for x in lines
    ]
    claim = _approved(db, items[0].claim_id)
    assert claim.currency_code == "NGN"
    money.book_claim(_as(db, OTHER), claim.id)
    assert books.balance(WAITING) == 0
    assert books.balance(CARD_ACCOUNT) == Decimal(-305000)


def test_a_refund_in_the_next_month_takes_the_cost_back(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    bought = cards.add_lines(
        _as(db, OTHER),
        card,
        [cards.Said(date(2026, 2, 10), Decimal("2150"), "out", source="t:feb")],
    )[0]
    item = cards.claim_line(
        _as(db, OTHER), bought.id, category_id=_category(db), description="Parts"
    )
    money.book_claim(_as(db, OTHER), _approved(db, item.claim_id).id)
    back = cards.add_lines(_as(db, OTHER), card, [_said("2150", "t:mar", "in")])[0]
    cards.refund(_as(db, OTHER), back.id, bought.id)
    assert books.balance(WAITING) == 0
    assert books.balance(FUEL) == 0
    assert books.balance(CARD_ACCOUNT) == 0


def test_below_the_threshold_a_card_claim_still_has_a_second_approver(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_approvals(monkeypatch)
    for table in APPROVAL_TABLES:
        table.create(db.get_bind(), checkfirst=True)
    asked = {"secondary_approver": True, "secondary_approver_from": 50_000}
    monkeypatch.setattr(second, "resolve", lambda _db, spec, **_: asked[spec.key])
    line = _line(db, card, "10000")
    item = cards.claim_line(
        _as(db, OTHER), line.id, category_id=_category(db), description="Fees"
    )
    claim = db.get(ExpenseClaim, item.claim_id)
    sign_in(db, TENANT, ME)
    submit(db, TenantScope(TENANT), claim, NOW)
    assert claim.status == "submitted"
    assert second.asked_at_hand_in(db, TENANT, claim.approval_run_id) is True


def test_a_leavers_card_ends_on_their_last_day_and_lines_keep_their_name(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = _line(db, card)
    monkeypatch.setattr(
        cards,
        "left_before",
        lambda _db, _t, day: {ME} if day > date(2026, 3, 5) else set(),
    )
    assert cards.end_leavers(db, TENANT, date(2026, 3, 10)) == 1
    held = db.query(CardHolding).filter_by(card_id=card).one()
    assert held.to_day == date(2026, 3, 5)
    assert line.holder_party_id == ME
    later = cards.add_lines(
        _as(db, OTHER),
        card,
        [cards.Said(date(2026, 3, 8), Decimal(10), "out", source="t:later")],
    )[0]
    assert later.holder_party_id is None
    with pytest.raises(InvalidLifecycle):
        cards.hand_out(_as(db, OTHER), card, ME, date(2026, 3, 9))


def test_a_category_cards_are_not_used_for_is_refused(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = _line(db, card)
    monkeypatch.setattr(
        cards, "card_categories", stand_in(cards.card_categories, lambda *a: {"FUEL"})
    )
    with pytest.raises(InvalidCommand):
        cards.claim_line(
            _as(db, OTHER), line.id, category_id=_category(db), description="x"
        )


def test_pasted_or_imported_the_same_statement_is_the_same_lines(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    pasted = cards.parse_statement(card, "2026-03-02,500.00,out,r1,Toll,gate")
    imported = cards.said_lines(
        card, [(SPENT, Decimal("500"), "out", "r1", "Toll", "gate")]
    )
    assert pasted[0].source == imported[0].source
    cards.add_lines(_as(db, OTHER), card, pasted)
    with pytest.raises(Conflict):
        cards.add_lines(_as(db, OTHER), card, imported)


def test_an_ordinary_advance_is_rejected(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_approvals(monkeypatch)
    for table in APPROVAL_TABLES:
        table.create(db.get_bind(), checkfirst=True)
    monkeypatch.setattr(second, "resolve", lambda _db, spec, **_: False)
    sign_in(db, TENANT, ME)
    advance = money.request_advance(
        _as(db, ME),
        person_party_id=ME,
        purpose="Trip",
        amount=Decimal(100),
        currency_code="NGN",
    )
    advance_approval.submit(
        db, tenant_id=TENANT, advance_id=advance.id, actor=ME, people=OneApprover()
    )
    sign_in(db, TENANT, APPROVER)
    advance_approval.vote(
        db,
        tenant_id=TENANT,
        advance_id=advance.id,
        shown=get_run(db, tenant_id=TENANT, run_id=advance.approval_run_id).shown,
        vote=DecisionAction.REJECT,
        actor=APPROVER,
        people=OneApprover(),
        reason="No",
    )
    assert advance.status == "rejected"


def _own_claim(db: Session, amount: str) -> ExpenseClaim:
    """A claim of the holder's own money for the same day."""
    claim = service.create_claim(
        db,
        scope=TenantScope(TENANT),
        command=CreateClaim(
            reference=None,
            claimant_party_id=ME,
            purpose="Cash",
            claim_date=SPENT,
            currency_code="NGN",
            lines=(),
        ),
        actor_reference=str(ME),
        recorded_at=NOW,
    )
    service.add_own_line(
        db,
        scope=TenantScope(TENANT),
        claim_id=claim.id,
        line_id=uuid.uuid4(),
        draft=ClaimLineDraft(
            category_id=db.query(ExpenseCategory).one().id,
            description="Same thing",
            claimed_amount=Decimal(amount),
            expense_date=SPENT,
        ),
    )
    return claim


def test_the_same_purchase_is_seen_whichever_is_handed_in(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = {SAME_AMOUNT_DAYS.key: 3, CARD_CATEGORIES.key: ""}
    monkeypatch.setattr(
        cards, "resolve", lambda _db, spec, **_: said.get(spec.key, "warn")
    )
    line = _line(db, card)
    item = cards.claim_line(
        _as(db, OTHER),
        line.id,
        category_id=_category(db),
        description="Fuel",
        private_part=Decimal(0),
    )
    on_card = db.get(ExpenseClaim, item.claim_id)
    own = _own_claim(db, "10750")
    cards.same_purchase(db, TENANT, own)
    assert on_card.reference in own.lines[0].same_amount_note
    assert own.reference in item.same_amount_note
    assert cards.same_purchase(db, TENANT, on_card) is True
    assert own.reference in item.same_amount_note
    beside = cards.side_by_side(db, TENANT, on_card)
    assert [name for name, _ in beside] == ["Same amount: this claim", "Also claimed"]
    assert "company card" in beside[0][1] and "own money" in beside[1][1]


def test_a_line_on_a_draft_claim_still_holds_the_month(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card)
    item = cards.claim_line(
        _as(db, OTHER), line.id, category_id=_category(db), description="Fuel"
    )
    listed = month._CardLines().open_in(db, TENANT, SPENT, date(2026, 3, 31))
    assert [x[2] for x in listed] == [str(line.id)]
    _approved(db, item.claim_id)
    assert month._CardLines().open_in(db, TENANT, SPENT, date(2026, 3, 31)) == []


def test_a_private_part_taken_back_can_be_claimed_beside_the_first(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card)
    category = _category(db)
    sign_in(db, TENANT, ME)
    cards.claim_line(
        _as(db, ME),
        line.id,
        category_id=category,
        description="Fuel",
        private_part=Decimal(4000),
    )
    assert line.status == CardLineState.IN_CLAIM
    sign_in(db, TENANT, OTHER)
    cards.not_private(_as(db, OTHER), line.id, "it was work")
    assert line.status == CardLineState.TO_EXPLAIN
    cards.claim_line(
        _as(db, OTHER), line.id, category_id=category, description="The rest"
    )
    assert line.status == CardLineState.IN_CLAIM
    assert cards.unexplained(db, line) == 0


@pytest.mark.parametrize("actor", ["first", "second"])
def test_nobody_who_explained_a_line_approves(actor: str) -> None:
    people = {"first": uuid.uuid4(), "second": uuid.uuid4()}
    claim = SimpleNamespace(
        explained_by_party_id=people["second"],
        lines=[SimpleNamespace(explained_by_party_id=x) for x in people.values()],
    )
    with pytest.raises(InvalidLifecycle):
        second.check_vote(
            SimpleNamespace(steps=()),
            True,
            owner=ME,
            actor=people[actor],
            on_behalf_of=None,
            noun="claim",
            said_by=approval._said_by(claim),
        )


def test_a_refunded_claim_is_not_cancelled(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    bought = _line(db, card, "2150")
    item = cards.claim_line(
        _as(db, OTHER), bought.id, category_id=_category(db), description="Parts"
    )
    claim = _approved(db, item.claim_id)
    money.book_claim(_as(db, OTHER), claim.id)
    back = cards.add_lines(_as(db, OTHER), card, [_said("2150", "t:r", "in")])[0]
    cards.refund(_as(db, OTHER), back.id, bought.id)
    with pytest.raises(InvalidLifecycle):
        money.cancel_approved_claim(_as(db, OTHER), claim.id, reason="no", day=SPENT)


def test_a_repayment_taken_back_waits_again(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card, "4000")
    sign_in(db, TENANT, ME)
    debt = cards.make_private(_as(db, ME), line.id)
    sign_in(db, TENANT, OTHER)
    back = cards.add_lines(_as(db, OTHER), card, [_said("4000", "t:back", "in")])[0]
    cards.repayment(_as(db, OTHER), back.id, debt.id)
    use = db.query(AdvanceUse).filter_by(advance_id=debt.id).one()
    money.undo_advance_use(_as(db, OTHER), use.id, reason="wrong", day=SPENT)
    assert back.status == CardLineState.TO_EXPLAIN
    assert books.balance(WAITING) == Decimal("-4000")


def _abroad(db: Session) -> uuid.UUID:
    """A card in dollars, held by ME."""
    card = cards.add_card(
        db,
        TENANT,
        cards.NewCard(
            name="Abroad",
            card_kind="pay_later",
            issuer="Bank",
            last_four="7777",
            currency_code="USD",
            starts_on=date(2026, 1, 1),
            account_id=CARD_ACCOUNT,
        ),
    )
    cards.hand_out(_as(db, OTHER), card.id, ME, date(2026, 1, 1))
    return card.id


def _dollars(amount: int, source: str, direction: str = "out") -> cards.Said:
    return cards.Said(
        SPENT,
        Decimal(100),
        direction,
        source=source,
        home_amount=Decimal(amount),
    )


def test_a_refund_at_another_rate_books_the_difference(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    difference = uuid.uuid4()
    monkeypatch.setitem(ACCOUNTS, CARD_RATE_ACCOUNT.key, difference)
    bought, back = cards.add_lines(
        _as(db, OTHER),
        _abroad(db),
        [_dollars(150000, "u:out"), _dollars(155000, "u:in", "in")],
    )
    cards.refund(_as(db, OTHER), back.id, bought.id)
    assert books.balance(WAITING) == 0
    assert books.balance(difference) == Decimal(-5000)


def test_the_waiting_account_is_never_revalued(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    _line(db, card, "2150")
    assert unrevalued_accounts(db, TENANT) == {str(WAITING)}


def test_a_card_claim_is_not_rewritten_without_its_card_lines(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    bought = _line(db, card, "2150")
    item = cards.claim_line(
        _as(db, OTHER), bought.id, category_id=_category(db), description="Parts"
    )
    with pytest.raises(InvalidLifecycle, match="line by line"):
        service.revise_claim(
            db,
            scope=TenantScope(TENANT),
            claim_id=item.claim_id,
            command=ReviseClaim(
                purpose="Parts",
                claim_date=SPENT,
                expense_period_start=None,
                expense_period_end=None,
                notes=None,
                lines=(),
            ),
        )


def test_a_line_from_before_the_books_is_booked_before_anything_takes_it(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card, "2150")
    line.booked_day = None
    books.standing.pop(("card_line", line.id))
    with pytest.raises(InvalidLifecycle, match="never booked"):
        cards.make_private(_as(db, OTHER), line.id)
    cards.book_line(_as(db, OTHER), line.id)
    assert books.balance(WAITING) == Decimal(2150)
    with pytest.raises(InvalidLifecycle):
        cards.book_line(_as(db, OTHER), line.id)


@pytest.mark.parametrize("free", [True, False])
def test_no_card_where_nobody_would_approve(
    monkeypatch: pytest.MonkeyPatch, free: bool
) -> None:
    routes = (((), True),) if free else ((("step",), False),)
    monkeypatch.setattr(
        cards,
        "get_definition",
        stand_in(
            cards.get_definition, lambda *a, **k: (None, SimpleNamespace(routes=routes))
        ),
    )
    nobody = SimpleNamespace(holders=lambda _code: frozenset())
    with pytest.raises(InvalidCommand, match="asks nobody" if free else "nobody may"):
        cards._needs_approver(None, TENANT, nobody)


def test_what_rounding_leaves_goes_to_the_exchange_difference(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    difference = uuid.uuid4()
    monkeypatch.setitem(ACCOUNTS, CARD_RATE_ACCOUNT.key, difference)
    # 24,999.99 at 38,000,000.00: the ledger carries 37,999,999.999999
    said = cards.Said(
        SPENT,
        Decimal("24999.99"),
        "out",
        source="u:big",
        home_amount=Decimal("38000000.00"),
    )
    card_id = _abroad(db)
    line = cards.add_lines(_as(db, OTHER), card_id, [said])[0]
    entry = books.standing[("card_rounding", line.id)]
    assert entry.lines[0].debit + entry.lines[0].credit == Decimal("0.000001")
    again = replace(said, source="u:big-again")
    second_line = cards.add_lines(_as(db, OTHER), card_id, [again])[0]
    cards.mark_double(_as(db, OTHER), second_line.id, line.id, "twice")
    assert ("card_rounding", second_line.id) not in books.standing


def test_no_card_on_a_waiting_account_kept_in_one_currency(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    books.clearing_refusal = lambda db, *, tenant_id, ref: "takes only NGN"
    with pytest.raises(InvalidCommand, match="must be its own"):
        _abroad(db)


def test_a_wrong_refund_of_a_claimed_purchase_is_undone(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    bought = _line(db, card, "2150")
    item = cards.claim_line(
        _as(db, OTHER), bought.id, category_id=_category(db), description="Parts"
    )
    money.book_claim(_as(db, OTHER), _approved(db, item.claim_id).id)
    back = cards.add_lines(_as(db, OTHER), card, [_said("2150", "t:r", "in")])[0]
    cards.refund(_as(db, OTHER), back.id, bought.id)
    assert books.balance(FUEL) == 0
    cards.not_a_refund(_as(db, OTHER), back.id)
    assert books.balance(FUEL) == Decimal(2150)
    assert (bought.status, back.status) == (
        CardLineState.IN_CLAIM,
        CardLineState.TO_EXPLAIN,
    )


def test_ending_a_holding_frees_later_lines(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card)
    cards.end_holding(_as(db, OTHER), card, date(2026, 3, 1))
    assert line.holder_party_id is None


def test_our_own_payment_on_the_statement_is_counter_booked(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    paid = cards.add_lines(_as(db, OTHER), card, [_said("500", "t:pay", "in")])[0]
    cards.our_payment(_as(db, OTHER), paid.id, "transfer of 1 March")
    assert paid.status == CardLineState.MATCHED
    assert books.balance(WAITING) == 0
    assert books.balance(CARD_ACCOUNT) == 0


def test_a_long_number_from_the_bank_is_masked() -> None:
    assert cards.masked("POS 5399 1234 5678 4821 lagos") == "POS ****4821 lagos"


def test_a_card_in_dollars_is_booked_in_dollars(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = cards.add_lines(_as(db, OTHER), _abroad(db), [_dollars(150000, "u:one")])[0]
    entry = books.standing[("card_line", line.id)]
    assert (entry.currency, entry.rate) == ("USD", Decimal(1500))
    assert [x.debit + x.credit for x in entry.lines] == [Decimal(100)] * 2


def test_the_cards_ledger_account_is_its_bank_accounts(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = uuid.uuid4()
    feed = SimpleNamespace(account=lambda *a: (str(ledger), "owed_on_a_card", "NGN"))
    monkeypatch.setattr(cards.card_feed, "giver", lambda: feed)
    said = {
        "name": "Fed",
        "card_kind": "pay_later",
        "issuer": "Bank",
        "last_four": "1111",
        "currency_code": "NGN",
        "starts_on": date(2026, 1, 1),
        "account_id": CARD_ACCOUNT,
        "bank_account_id": uuid.uuid4(),
    }
    made = cards.add_card(db, TENANT, cards.NewCard(**said))
    assert made.account_id == ledger
    with pytest.raises(InvalidCommand):
        cards.add_card(
            db, TENANT, cards.NewCard(**{**said, "name": "B", "card_kind": "debit"})
        )


def test_a_line_in_the_opening_balance_books_nothing_and_says_who(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as before_books:
        before_books.setattr(cards, "ledger_if_any", lambda: None)
        line = _line(db, card, "500")
    cards.in_opening(_as(db, OTHER), line.id, "opening journal, line 4")
    assert line.booked_day == line.day and line.opening_by_party_id is not None
    assert "opening journal, line 4" in line.note
    assert books.balance(WAITING) == 0
    with pytest.raises(InvalidLifecycle, match="no entry to make"):
        cards.book_line(_as(db, OTHER), line.id)
    with pytest.raises(InvalidLifecycle, match="opening balance"):
        cards.mark_double(_as(db, OTHER), line.id, line.id, "twice")


def test_the_waiting_account_must_be_its_own(db: Session, card: uuid.UUID) -> None:
    held = db.get(CompanyCard, card)
    why = cards.waiting_refusal(db, held.tenant_id, str(held.account_id))
    assert why is not None and "must be its own" in why


@pytest.mark.parametrize(
    ("holds", "words", "taken"),
    [
        ("owed_on_a_card", "Anything", True),
        ("our_money", "POS 4321 Fuel", True),
        ("our_money", "Transfer to a supplier", False),
    ],
)
def test_a_line_of_an_account_tied_to_a_card_is_the_cards(
    db: Session, card: uuid.UUID, holds: str, words: str, taken: bool
) -> None:
    """Nobody asks whether the link is switched on."""
    held = db.get(CompanyCard, card)
    account = SimpleNamespace(
        id=uuid.uuid4(), holds=holds, cash_account_ref=str(held.account_id)
    )
    line = SimpleNamespace(
        description=words, reference="", counterparty="", transaction_date=SPENT
    )
    assert cards_banking_link._a_cards_line(db, held.tenant_id, account, line) is taken


def test_accepted_without_proof_is_proven_at_both_ends(db: Session) -> None:
    line = SimpleNamespace(no_proof_reason="the shop closed", receipts=[])
    assert proof.is_proven(line)
    assert not proof.is_proven(SimpleNamespace(no_proof_reason=None, receipts=[]))


def test_a_typed_card_number_is_refused(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    line = _line(db, card, "700")
    with pytest.raises(InvalidCommand, match="last four"):
        cards.dispute(_as(db, OTHER), line.id, "card 4111 1111 1111 4321")


def test_a_fee_or_an_older_line_of_a_shared_card_account_stays_bookable(
    db: Session, card: uuid.UUID
) -> None:
    held = db.get(CompanyCard, card)
    account = SimpleNamespace(
        id=uuid.uuid4(), holds="our_money", cash_account_ref=str(held.account_id)
    )
    older = SimpleNamespace(
        description="POS 4321 Fuel",
        reference="",
        counterparty="",
        transaction_date=date(2025, 12, 31),
    )
    assert not cards_banking_link._a_cards_line(db, held.tenant_id, account, older)


@pytest.mark.parametrize(
    ("before", "took", "expected"), [("0", "0", "0.33"), ("0.66", "0.34", "0.66")]
)
def test_the_last_part_takes_what_the_standing_refunds_left(
    before: str, took: str, expected: str
) -> None:
    tax, of, share = Decimal("1.00"), Decimal("1.00"), Decimal("0.33")
    if Decimal(before):
        share = Decimal("0.34")
    got = cards._part_of(
        tax, share, of, Decimal(before), Decimal(took), Decimal("0.01")
    )
    assert got == Decimal(expected)


def test_a_purchase_with_several_parts_asks_which_came_back(
    db: Session, books: _Books, card: uuid.UUID
) -> None:
    bought = _line(db, card, "900")
    cards.make_private(_as(db, ME), bought.id, Decimal("300"))
    (back,) = cards.add_lines(_as(db, OTHER), card, [_said("600", "t:some", "in")])
    with pytest.raises(InvalidCommand, match="which part"):
        cards.refund(_as(db, OTHER), back.id, bought.id)
    cards.refund(_as(db, OTHER), back.id, bought.id, "unclaimed")
    assert back.status == "matched" and cards.unexplained(db, bought) == 0
    assert bought.status == "private", "nothing is left to explain"
    cards.not_a_refund(_as(db, OTHER), back.id)
    assert back.status == "to_explain"
    assert cards.unexplained(db, bought) == Decimal("600")


def test_the_waiting_account_is_never_a_banks(db: Session, card: uuid.UUID) -> None:
    held = db.get(CompanyCard, card)
    why = why_refused(db, held.tenant_id, str(WAITING), "our_money")
    assert why is not None and "waits on" in why


def test_a_parts_share_that_rounds_up_takes_what_is_left(
    db: Session, books: _Books, card: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(ACCOUNTS, CARD_RATE_ACCOUNT.key, uuid.uuid4())
    bought, back = cards.add_lines(
        _as(db, OTHER),
        _abroad(db),
        [
            cards.Said(
                SPENT,
                Decimal(amount),
                direction,
                source=source,
                home_amount=Decimal(home),
            )
            for amount, direction, source, home in (
                ("100", "out", "v:out", "1000.05"),
                ("50", "in", "v:in", "500.03"),
            )
        ],
    )
    cards.make_private(_as(db, ME), bought.id, Decimal("500.03"))
    # half of 1000.05 rounds to 500.03; only 500.02 is unclaimed
    cards.refund(_as(db, OTHER), back.id, bought.id, "unclaimed")
    assert cards.unexplained(db, bought) == 0
    assert bought.status == "private"
