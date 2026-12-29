"""A customer with two accounts is one customer to a referral (not run)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_referrals import billing_link, reward


def test_a_payment_on_either_account_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, paid_on = uuid4(), uuid4(), uuid4()
    asked: list = []
    monkeypatch.setattr(billing_link, "_customers", lambda *a: (first, second))
    monkeypatch.setattr(
        billing_link,
        "accounts_of_customer",
        lambda _db, *, scope, customer_id: (paid_on,) if customer_id == second else (),
    )
    monkeypatch.setattr(
        billing_link,
        "has_paid",
        stand_in(billing_link.has_paid, lambda _db, **k: bool(asked.append(k)) or True),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    assert billing_link.BillingRewards().has_paid(ctx, "newcomer", None)
    assert asked[0]["billing_account_ids"] == (paid_on,)


@pytest.mark.parametrize(
    ("held", "choose", "word"),
    [(2, False, reward.CHOOSE), (2, True, None), (0, False, reward.NO_ACCOUNT)],
)
def test_several_accounts_to_credit_are_a_persons_choice(
    monkeypatch: pytest.MonkeyPatch, held: int, choose: bool, word: object
) -> None:
    accounts = [(uuid4(), 2) for _ in range(held)]
    monkeypatch.setattr(billing_link, "_accounts", lambda *a: accounts)
    monkeypatch.setattr(billing_link, "_reference", lambda _db, one: str(one))

    class _Reached(Exception):
        pass

    def terms(_db: object, **k: object) -> None:
        assert k["account_id"] == accounts[1][0]
        raise _Reached

    monkeypatch.setattr(billing_link, "get_effective_account_terms", terms)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), now=None)
    said = {
        "referral_id": uuid4(),
        "referrer_ref": "referrer",
        "amount": Decimal(500),
        "currency": "NGN",
        "reason": "",
        "key": "k",
        "chosen": str(accounts[1][0]) if choose else "",
    }
    with pytest.raises(_Reached if word is None else ActionRefused) as raised:
        billing_link.BillingRewards().give(ctx, **said)
    if word is not None:
        assert raised.value.word == word


@pytest.mark.parametrize(
    ("newcomer", "word"),
    [("old record", reward.SAME_PERSON), ("somebody", reward.OVER_LIMIT)],
)
def test_nobody_is_rewarded_for_bringing_themselves_and_one_person_has_one_limit(
    monkeypatch: pytest.MonkeyPatch, newcomer: str, word: object
) -> None:
    counted: list = []
    partner = SimpleNamespace(
        has_paid=lambda *a: True,
        of_person=lambda *a: ("kept record", "old record"),
    )
    monkeypatch.setattr(reward, "rewards", lambda: partner)
    monkeypatch.setattr(reward, "resolve", lambda *a, **k: 500)
    monkeypatch.setattr(
        reward,
        "_given_in_a_year",
        lambda _ctx, refs: counted.append(refs) or Decimal(500),
    )
    row = SimpleNamespace(
        reward_state=reward.RewardState.APPROVED,
        reward_amount=Decimal(100),
        referred_subject_ref=newcomer,
        attributed_at=None,
        code_id=uuid4(),
    )
    db = SimpleNamespace(scalar=lambda _q: "kept record")
    ctx = SimpleNamespace(db=db, tenant_id=uuid4())
    with pytest.raises(ActionRefused) as raised:
        reward.give(ctx, row, "", "k")
    assert raised.value.word == word
    assert counted == (
        [] if newcomer == "old record" else [("kept record", "old record")]
    )


@pytest.mark.parametrize(("held", "offered"), [(1, 0), (2, 2)])
def test_the_accounts_are_offered_only_where_there_is_a_choice(
    monkeypatch: pytest.MonkeyPatch, held: int, offered: int
) -> None:
    accounts = [(uuid4(), 2) for _ in range(held)]
    monkeypatch.setattr(billing_link, "_accounts", lambda *a: accounts)
    monkeypatch.setattr(billing_link, "_reference", lambda _db, one: str(one))
    asked: list = []

    def words(_db: object, _tenant: object, ids: list, *, holder: bool) -> dict:
        asked.append(holder)
        return {one: f"NGN, account {n}" for n, one in enumerate(ids, start=1)}

    monkeypatch.setattr(billing_link, "accounts_in_words", words)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), can=lambda _right: False)
    found = billing_link.BillingRewards().choices(ctx, "referrer", "NGN")
    assert [one for one, _ in found] == [str(a) for a, _ in accounts][:offered]
    # D-1759: billing's words without the holder, never the reference
    assert [label for _, label in found] == ["NGN, account 1", "NGN, account 2"][
        :offered
    ]
    assert asked == [False][: offered // 2]


def test_two_accounts_that_read_the_same_end_with_their_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two records of one referrer may each have an "account 1"."""
    accounts = [(uuid4(), 2), (uuid4(), 2)]
    monkeypatch.setattr(billing_link, "_accounts", lambda *a: accounts)
    monkeypatch.setattr(billing_link, "_reference", lambda _db, one: str(one))
    monkeypatch.setattr(
        billing_link,
        "accounts_in_words",
        lambda _db, _tenant, ids, *, holder: dict.fromkeys(ids, "NGN, account 1"),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), can=lambda _right: False)
    found = billing_link.BillingRewards().choices(ctx, "referrer", "NGN")
    assert [label for _, label in found] == [
        f"NGN, account 1, {str(one)[-4:]}" for one, _ in accounts
    ]
