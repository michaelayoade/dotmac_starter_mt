"""A code a newcomer typed (not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_referrals import definitions, reward


@pytest.mark.parametrize("holder,earlier", [(None, None), ("self", None), ("x", "y")])
def test_nothing_is_recorded_for_a_bad_own_or_second_code(
    monkeypatch: pytest.MonkeyPatch, holder: str | None, earlier: str | None
) -> None:
    person = uuid4()
    answers = iter([str(person) if holder == "self" else holder, earlier])
    monkeypatch.setattr(
        definitions.service,
        "capture_referral",
        lambda *a, **k: pytest.fail("recorded"),
    )
    db = SimpleNamespace(scalar=lambda *a: next(answers))
    definitions.capture_by_code(db, uuid4(), "abc", person, uuid4())


def test_with_nobody_to_credit_it_a_reward_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reward, "active_contributions", lambda _point: ())
    with pytest.raises(definitions.ActionRefused) as refused:
        reward.rewards()
    assert refused.value.word == reward.NO_CREDIT
