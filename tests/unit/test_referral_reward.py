"""A referral's reward is refused unless approved, paid for and in limit."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_referrals import reward
from dotmac_referrals.models import RewardState


class _Partner:
    def __init__(self, paid: bool) -> None:
        self.paid, self.given = paid, []

    def has_paid(self, ctx, party_ref, since):
        return self.paid

    def give(self, ctx, **said):
        self.given.append(said)


def _ctx():
    db = SimpleNamespace(scalar=lambda *_: "referrer", flush=lambda: None)
    return SimpleNamespace(db=db, tenant_id=uuid4(), now=datetime.now(UTC))


def _row(state=RewardState.APPROVED):
    return SimpleNamespace(
        id=uuid4(),
        code_id=uuid4(),
        referred_subject_ref="newcomer",
        reward_state=state,
        reward_amount=Decimal(500),
        reward_currency="NGN",
        status="qualified",
        attributed_at=datetime.now(UTC),
    )


@pytest.mark.parametrize(
    ("state", "paid", "limit", "word"),
    [
        (RewardState.NONE, True, 0, reward.NONE_SET),
        (RewardState.WAITING, True, 0, reward.NOT_APPROVED),
        (RewardState.APPROVED, False, 0, reward.NOT_PAID),
        (RewardState.APPROVED, True, 900, reward.OVER_LIMIT),
    ],
)
def test_refused(monkeypatch, state, paid, limit, word) -> None:
    partner = _Partner(paid)
    monkeypatch.setattr(reward, "rewards", lambda: partner)
    monkeypatch.setattr(reward, "resolve", lambda *a, **k: limit)
    monkeypatch.setattr(reward, "_given_in_a_year", lambda *a: Decimal(500))
    with pytest.raises(ActionRefused) as refused:
        reward.give(_ctx(), _row(state), "", "key")
    assert refused.value.word == word
    assert not partner.given


def test_given_once_and_marked(monkeypatch) -> None:
    partner = _Partner(True)
    monkeypatch.setattr(reward, "rewards", lambda: partner)
    monkeypatch.setattr(reward, "resolve", lambda *a, **k: 0)
    row = _row()
    reward.give(_ctx(), row, "", "key")
    assert [one["amount"] for one in partner.given] == [Decimal(500)]
    assert row.reward_state == RewardState.GIVEN
    assert row.status == "rewarded"


@pytest.mark.parametrize(
    ("state", "word"),
    [
        (RewardState.APPROVED, reward.NOT_GIVEN),
        (RewardState.CANCELLED, reward.NOT_GIVEN),
    ],
)
def test_nothing_to_take_back(monkeypatch, state, word) -> None:
    monkeypatch.setattr(reward, "rewards", lambda: _Partner(True))
    with pytest.raises(ActionRefused) as refused:
        reward.take_back(_ctx(), _row(state), "wrong", "key")
    assert refused.value.word == word


def test_taken_back_is_never_given_again(monkeypatch) -> None:
    partner = _Partner(True)
    partner.take_back = lambda ctx, **said: None
    monkeypatch.setattr(reward, "rewards", lambda: partner)
    row = _row(RewardState.GIVEN)
    reward.take_back(_ctx(), row, "the payment bounced", "key")
    assert (row.status, row.reward_state) == ("qualified", RewardState.CANCELLED)
    with pytest.raises(ActionRefused) as refused:
        reward.give(_ctx(), row, "", "key")
    assert refused.value.word == reward.TAKEN_BACK
    assert not partner.given


@pytest.mark.parametrize(
    ("on_invoices", "unused", "reduced", "word"),
    [
        (Decimal(0), Decimal(500), [Decimal(500)], None),
        (Decimal(200), Decimal(300), [], reward.USED),
        (Decimal(0), Decimal(0), [], None),
    ],
)
def test_only_unused_credit_is_reduced(
    monkeypatch, on_invoices, unused, reduced, word
) -> None:
    from dotmac_referrals import billing_link

    asked = []
    held = SimpleNamespace(
        grant_id=uuid4(),
        unused=unused,
        on_invoices=on_invoices,
        currency="NGN",
        minor_units=2,
    )
    monkeypatch.setattr(
        billing_link,
        "goodwill_of_source",
        stand_in(billing_link.goodwill_of_source, lambda *a, **k: held),
    )
    monkeypatch.setattr(
        billing_link,
        "run_command",
        lambda ctx, command, value, key: asked.append(value.amount.amount),
    )
    ctx = _ctx()
    ctx.actor_id = uuid4()

    def press() -> None:
        billing_link.BillingRewards().take_back(
            ctx, referral_id=uuid4(), reason="wrong", key="key"
        )

    if word is None:
        press()
    else:
        with pytest.raises(ActionRefused) as refused:
            press()
        assert refused.value.word == word
    assert asked == reduced


def test_taking_back_locks_the_account_the_credit_stands_on(monkeypatch) -> None:
    from dotmac_referrals import billing_link

    then = uuid4()
    monkeypatch.setattr(
        billing_link,
        "goodwill_of_source",
        stand_in(
            billing_link.goodwill_of_source,
            lambda *a, **k: SimpleNamespace(billing_account_id=then),
        ),
    )
    locked = billing_link.BillingRewards().credit_locks(None, uuid4(), uuid4())
    assert list(locked.values()) == [[then]]
