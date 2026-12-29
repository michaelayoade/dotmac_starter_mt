"""A bank line given to a customer: what is refused, with figures by hand.

Made-up data. A line of 150.00 in: parts 100.00 (recorded already) and 50.00
(recorded now as unused money) add up; 100.00 and 49.99 do not. Written, not
run (no tests until phase 13). The road through billing and banking needs
PostgreSQL and both modules composed: named as not covered.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_billing import account_pages  # noqa: F401 - declares the account
from dotmac_kernel.lists import ActionRefused
from dotmac_money_flows import bank_money

D = Decimal
ACCOUNT = SimpleNamespace(minor_units=2)


@pytest.mark.parametrize("value", ["0", "-1.00", "10.005"])
def test_a_part_is_above_zero_and_in_the_currency(value):
    with pytest.raises(ActionRefused):
        bank_money._exact_amount(D(value), ACCOUNT)


def test_a_whole_part_passes():
    assert bank_money._exact_amount(D("50.00"), ACCOUNT) == D("50.00")


def test_only_payments_a_person_noted_are_matched_one_by_one():
    # "sales": the deposit staff recorded on an order (D-574)
    assert bank_money._MATCHED_SOURCES == {"by_hand", "import", "sales"}


def test_banking_rows_are_named_before_the_first_command():
    from uuid import uuid4

    from dotmac_banking import locks_to_match, locks_to_unmatch

    assert [c.name for c, _, _ in locks_to_match(uuid4(), uuid4())] == [
        "banking.observation.record",
        "banking.match.accept",
    ]
    assert [c.name for c, _, _ in locks_to_unmatch(uuid4(), [uuid4()])] == [
        "banking.bank_match.undo",
        "banking.observation.withdraw",
    ]


def test_money_that_seems_to_be_in_is_said_so_and_not_hidden(monkeypatch):
    from dotmac_billing import BillingRuleViolation

    def refuse(*a, **k):
        raise BillingRuleViolation("paid_twice", "seen", other="x")

    monkeypatch.setattr(bank_money, "run_command", refuse)
    with pytest.raises(ActionRefused) as said:
        bank_money._billing(None, "billing.payment.receive", None, None)
    assert said.value.word == bank_money.SEEMS_IN


def test_a_line_waiting_for_a_payout_is_not_a_customers(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    line = SimpleNamespace(credit=True, matched=False, awaited=True, our_money=True)
    banking = SimpleNamespace(line=lambda ctx, line_id, **said: line)
    monkeypatch.setattr(bank_money, "banking", lambda: banking)
    with pytest.raises(ActionRefused) as refused:
        bank_money._line(None, uuid4())
    assert refused.value.word is bank_money.PAYOUT


def test_money_back_on_a_company_card_is_not_a_customers_payment(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    line = SimpleNamespace(credit=True, matched=False, awaited=False, our_money=False)
    banking = SimpleNamespace(line=lambda ctx, line_id, **said: line)
    monkeypatch.setattr(bank_money, "banking", lambda: banking)
    with pytest.raises(ActionRefused) as refused:
        bank_money._line(None, uuid4())
    assert refused.value.word == bank_money.CARD_LINE


def test_without_banking_a_line_is_given_to_nobody(monkeypatch):
    from uuid import uuid4

    monkeypatch.setattr(bank_money, "banking", lambda: None)
    with pytest.raises(ActionRefused) as refused:
        bank_money._line(None, uuid4())
    assert refused.value.word is bank_money.NO_BANKING


@pytest.mark.parametrize(("stops", "raised"), [(1, False), (2, True)])
def test_a_slip_stopped_by_the_database_is_tried_once_more(monkeypatch, stops, raised):
    from contextlib import nullcontext

    from dotmac_kernel.exceptions import ConflictError
    from dotmac_money_flows import provider_money

    tried = []

    def once(self, ctx, proof_id, line_id) -> None:
        tried.append(1)
        if len(tried) <= stops:
            raise ConflictError("busy", code="busy")

    owner = next(
        v
        for v in vars(provider_money).values()
        if isinstance(v, type) and "_approve_slip" in vars(v)
    )
    monkeypatch.setattr(owner, "_approve_slip", once)
    ctx = SimpleNamespace(db=SimpleNamespace(begin_nested=nullcontext))
    press = lambda: owner.approve_slip(None, ctx, None, None)  # noqa: E731
    if raised:
        with pytest.raises(ConflictError):
            press()
    else:
        press()
    assert len(tried) == 2
