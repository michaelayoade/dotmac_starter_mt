"""Which bank a customer's payment came into (D-608). Written with the change;
not yet run."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import roles
from dotmac_billing import payment_banks
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.testing.stand_ins import stand_in


def test_a_named_bank_is_never_answered_by_the_any_rule(monkeypatch) -> None:
    rules = {"cash": {"destination": {"GTB": "rule-account", "*": "any-account"}}}
    monkeypatch.setattr(roles, "active_contributions", lambda point: ())
    assert roles._named_bank(None, uuid4(), rules, "cash", "GTB") == "rule-account"
    assert roles._named_bank(None, uuid4(), rules, "cash", "ZEN") is None


def test_the_bank_account_banking_holds_answers_for_its_code(monkeypatch) -> None:
    banking = SimpleNamespace(
        target=lambda db, tenant, code: "zen-ledger" if code == "ZEN" else ""
    )
    monkeypatch.setattr(roles, "active_contributions", lambda point: (banking,))
    assert roles._named_bank(None, uuid4(), {}, "cash", "ZEN") == "zen-ledger"


def _paid(**more):
    return SimpleNamespace(
        **{
            "id": uuid4(),
            "tenant_id": None,
            "billing_account_id": uuid4(),
            "source_system": "by_hand",
            "passed_from_settlement_id": None,
            "amount": Decimal("40000"),
            "currency": "NGN",
            "occurred_at": datetime(2026, 3, 10, 12, tzinfo=UTC),
            **more,
        }
    )


class _Db:
    def __init__(self, paid):
        self.paid, self.added = paid, []

    def get(self, model, ident):
        return self.paid

    def add(self, row):
        self.added.append(row)

    def flush(self):
        pass


def _name(
    monkeypatch,
    paid,
    *,
    now_at="",
    to="GTB",
    noted="",
    given=False,
    stands="",
    opening=False,
    last=None,
):
    tenant = uuid4()
    paid.tenant_id = tenant
    monkeypatch.setattr(
        payment_banks, "bank_of", stand_in(payment_banks.bank_of, lambda *a: now_at)
    )
    monkeypatch.setattr(
        payment_banks,
        "noted_bank",
        stand_in(payment_banks.noted_bank, lambda *a: noted),
    )
    monkeypatch.setattr(
        payment_banks,
        "given_back",
        stand_in(payment_banks.given_back, lambda *a: given),
    )
    monkeypatch.setattr(
        payment_banks, "_latest", stand_in(payment_banks._latest, lambda *a: last)
    )
    monkeypatch.setattr(
        payment_banks,
        "_stands_on",
        stand_in(payment_banks._stands_on, lambda *a: stands),
    )
    monkeypatch.setattr(
        payment_banks,
        "_opening_only",
        stand_in(payment_banks._opening_only, lambda *a: opening),
    )
    monkeypatch.setattr(payment_banks, "company_zone", lambda *a: UTC)
    monkeypatch.setattr(
        payment_banks,
        "_partner",
        lambda: SimpleNamespace(known=lambda *a: True),
    )
    return payment_banks.name_bank(
        _Db(paid),
        SimpleNamespace(tenant_id=tenant),
        payment_banks.NameBank(
            paid.billing_account_id, paid.id, to, "said wrong", "person"
        ),
    )


def test_naming_moves_the_payment_from_where_it_stood(monkeypatch) -> None:
    made = _name(monkeypatch, _paid())
    assert made.lines == [
        ["", "cash", "40000", "0", [["destination", "GTB"]]],
        ["", "cash", "0", "40000", [["source", "by_hand"]]],
    ]
    assert made.number == 1


@pytest.mark.parametrize(
    ("paid", "said", "code"),
    [
        ({"source_system": "payments:PAYSTACK"}, {}, "not_by_hand"),
        ({"passed_from_settlement_id": uuid4()}, {}, "passed"),
        ({}, {"now_at": "GTB"}, "same"),
        ({}, {"given": True}, "given_back"),
        ({}, {"noted": "ZEN"}, "matched"),
    ],
)
def test_what_is_not_named(monkeypatch, paid, said, code) -> None:
    with pytest.raises(BillingRuleViolation) as refused:
        _name(monkeypatch, _paid(**paid), **said)
    assert refused.value.code == f"billing.paid_into_{code}"


def test_the_money_leaves_the_account_it_stands_on(monkeypatch) -> None:
    """D-975: not the account set for the source today."""
    account = str(uuid4())
    made = _name(monkeypatch, _paid(), stands=account)
    assert made.lines[1] == [account, "", "0", "40000", []]


def test_taking_a_naming_back_swaps_the_same_accounts(monkeypatch) -> None:
    # no entry of the naming stands here: the lines as they were asked
    monkeypatch.setattr(
        payment_banks,
        "booked_debit_account",
        stand_in(payment_banks.booked_debit_account, lambda *a: None),
    )
    monkeypatch.setattr(
        payment_banks,
        "booked_credit_account",
        stand_in(payment_banks.booked_credit_account, lambda *a: None),
    )
    account = str(uuid4())
    bank = ["", "cash", "40000", "0", [["destination", "GTB"]]]
    last = SimpleNamespace(
        id=uuid4(),
        number=1,
        from_ref="",
        lines=[bank, [account, "", "0", "40000", []]],
    )
    made = _name(monkeypatch, _paid(), now_at="GTB", to="", last=last)
    assert made.lines == [
        ["", "cash", "0", "40000", [["destination", "GTB"]]],
        [account, "", "40000", "0", []],
    ]


def test_a_naming_is_taken_back_on_the_account_it_was_booked_on(monkeypatch) -> None:
    """D-1018: the bank's rule changed between the match and Undo."""
    booked_on, source = str(uuid4()), str(uuid4())
    monkeypatch.setattr(
        payment_banks,
        "booked_debit_account",
        stand_in(payment_banks.booked_debit_account, lambda *a: booked_on),
    )
    monkeypatch.setattr(
        payment_banks,
        "booked_credit_account",
        stand_in(payment_banks.booked_credit_account, lambda *a: source),
    )
    bank = ["", "cash", "40000", "0", [["destination", "GTB"]]]
    last = SimpleNamespace(
        id=uuid4(),
        number=1,
        from_ref="",
        lines=[bank, [source, "", "0", "40000", []]],
    )
    made = _name(monkeypatch, _paid(), now_at="GTB", to="", last=last)
    assert [line[0] for line in made.lines] == [booked_on, source]


def test_a_payment_in_the_opening_balance_books_nothing(monkeypatch) -> None:
    """D-976: the naming is written; the books already hold the money."""
    made = _name(monkeypatch, _paid(), opening=True)
    assert made.to_ref == "GTB" and made.lines == []
    assert payment_banks.entry_of(made) is None


@pytest.mark.parametrize(
    ("now_at", "source_ref", "to", "asks"),
    [
        ("", "", "GTB", False),
        ("ZEN", "", "GTB", True),
        ("ZEN", "match:1", "", False),
        ("ZEN", "match:1", "GTB", True),
    ],
)
def test_only_a_change_of_bank_asks_the_take_back_right(
    monkeypatch, now_at, source_ref, to, asks
) -> None:
    last = SimpleNamespace(source_ref=source_ref, from_ref="")
    monkeypatch.setattr(
        payment_banks, "bank_of", stand_in(payment_banks.bank_of, lambda *a: now_at)
    )
    monkeypatch.setattr(
        payment_banks, "_latest", stand_in(payment_banks._latest, lambda *a: last)
    )
    value = payment_banks.NameBank(uuid4(), uuid4(), to, "why", "person")
    assert payment_banks.changes_a_bank(None, uuid4(), value) is asks


def test_a_payments_page_names_the_bank_only_to_who_may_see_it(monkeypatch) -> None:
    """D-1020."""
    named, hidden, none = uuid4(), uuid4(), uuid4()
    codes = {named: "GTB", hidden: "DIR", none: ""}
    monkeypatch.setattr(payment_banks, "bank_of", lambda db, t, p: codes[p])
    partner = SimpleNamespace(
        shown=lambda db, t, code, holds: "GTB Main" if code == "GTB" else ""
    )
    monkeypatch.setattr(payment_banks, "_partner", lambda: partner)
    said = payment_banks.shown(
        None,
        SimpleNamespace(tenant_id=uuid4()),
        [named, hidden, none],
        SimpleNamespace(holds=lambda right: True),
    )
    assert said == {named: "GTB Main", hidden: "a private account"}


def _bank_with_a_booked_line(monkeypatch, *, booked: bool) -> list:
    asked: list = []
    partner = SimpleNamespace(
        lock=lambda db, t, code: asked.append(("lock", code)),
        booked=lambda db, t, code, money, amount, day: booked,
    )
    monkeypatch.setattr(payment_banks, "_partner", lambda: partner)
    monkeypatch.setattr(payment_banks, "company_zone", lambda *a: UTC)
    return asked


@pytest.mark.parametrize(
    ("booked", "why", "refused"),
    [(True, "", True), (True, "the second instalment", False), (False, "", False)],
)
def test_a_line_already_booked_asks_why_this_is_other_money(
    monkeypatch, booked, why, refused
) -> None:
    """D-1017; the bank's lock is taken also where a reason is given."""
    asked = _bank_with_a_booked_line(monkeypatch, booked=booked)
    ask = payment_banks.refuse_booked_from_line
    args = (None, uuid4(), "GTB", "NGN", Decimal("40000"), datetime.now(UTC), why)
    if refused:
        with pytest.raises(BillingRuleViolation) as found:
            ask(*args)
        assert found.value.code == "billing.paid_into_booked"
    else:
        ask(*args)
    assert asked == [("lock", "GTB")]


@pytest.mark.parametrize(("source_ref", "to"), [("match:1", "GTB"), ("", "")])
def test_a_matchs_own_naming_and_taking_a_bank_away_are_not_asked(
    monkeypatch, source_ref, to
) -> None:
    asked = _bank_with_a_booked_line(monkeypatch, booked=True)
    value = payment_banks.NameBank(uuid4(), uuid4(), to, "why", "person", source_ref)
    payment_banks.refuse_naming_booked_from_line(None, uuid4(), value)
    assert asked == []


def _receipt(**said):
    money = SimpleNamespace(code="NGN")
    return SimpleNamespace(
        **{
            "source_system": "by_hand",
            "source_settlement_key": "r1",
            "cash_destination_ref": "GTB",
            "amount": SimpleNamespace(amount=Decimal("40000"), currency=money),
            "occurred_at": datetime.now(UTC),
            "another_payment": "",
            "other_money": "",
            **said,
        }
    )


@pytest.mark.parametrize(
    ("said", "refused"),
    [
        ({"another_payment": "second month"}, True),
        ({"other_money": "paid twice on purpose"}, False),
    ],
    ids=["the other question's reason", "its own reason"],
)
def test_a_booked_line_is_answered_by_its_own_reason_only(
    monkeypatch, said, refused
) -> None:
    """D-1081: why it is not an earlier payment says nothing of a bank line."""
    _bank_with_a_booked_line(monkeypatch, booked=True)
    db = SimpleNamespace(scalar=lambda *a: None)
    ask = payment_banks.refuse_receipt_booked_from_line
    if refused:
        with pytest.raises(BillingRuleViolation, match="booked to this bank"):
            ask(db, uuid4(), _receipt(**said))
    else:
        ask(db, uuid4(), _receipt(**said))


@pytest.mark.parametrize(
    ("said", "answer"),
    [("", None), ("not known", ""), ("Not Known", ""), ("GTB", "GTB")],
)
def test_where_a_bank_can_be_chosen_a_typed_payment_answers(
    monkeypatch, said, answer
) -> None:
    """D-1082."""
    partner = SimpleNamespace(offered=lambda db, t: [("GTB", "GTB Main", "NGN")])
    monkeypatch.setattr(payment_banks, "_partner", lambda: partner)
    if answer is None:
        with pytest.raises(BillingRuleViolation) as refused:
            payment_banks.said_bank(None, uuid4(), "NGN", said)
        assert refused.value.code == "billing.paid_into_not_said"
    else:
        assert payment_banks.said_bank(None, uuid4(), "NGN", said) == answer
    # no account of this currency: nothing to choose, nothing asked
    assert payment_banks.said_bank(None, uuid4(), "USD", "") == ""


# To be written on a database (PostgreSQL), D-608: 40,000 into bank A and 60,000
# into bank B stand on the two banks' ledger accounts, by hand, by import and
# from a bank line; a payment recorded without a bank and matched to a line of B
# moves from the source's account to B and back on Undo; its refund credits B;
# two people naming it at once make one naming; B's ledger account is then fixed;
# a transfer proof accepted against a line of B is booked to B and is not counted
# as held by the provider.
#
# And for the repairs, on PostgreSQL with billing, banking and accounting
# composed (no such fixture exists yet, so these are not written as code):
# - match and Undo twice over: the bank and the source's account end as before;
# - a locked month: naming and Undo post on the first open day;
# - D-975: receipt booked, the source's account then changed, then matched: the
#   credit is on the account the receipt stands on, and Undo debits it again;
# - D-976: a receipt left to the opening balance, matched: no entry, no row on
#   the not-booked list, also after Undo;
# - D-977: a named, unmatched payment and a line of its amount near its day:
#   booking the line is refused without a reason; the comparison names the sum;
# - D-978: two slips of one ask into two banks each stand on their own bank;
# - a change of a booked bank without billing.payment.bounce is refused.
# - D-1017: a line booked by a rule, then the payment recorded, imported, taken
#   as an order deposit or named into that bank: refused without a reason; the
#   two at the same moment, either first: the second is refused.
