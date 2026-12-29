"""A kind says which votes it takes; only those are offered and taken (D-964)."""

from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace

import pytest
from dotmac_approvals import DecisionAction, RunRefused, registry
from dotmac_approvals.lists import ITEM_LIST
from dotmac_expenses import CLAIM_PROCESS

_VOTES = (DecisionAction.APPROVE, DecisionAction.REJECT)


def _handler(*_: object) -> None:
    raise AssertionError("not reached")


def _stands(*_: object) -> str | None:
    return None


def _registered(**said: object) -> registry.RegisteredProcess:
    said.setdefault("stands", _stands)
    said.setdefault("watched", ((object, "id"),))
    return registry.RegisteredProcess(
        CLAIM_PROCESS.code,
        CLAIM_PROCESS,
        _handler,
        **said,  # type: ignore[arg-type]
    )


def test_a_send_back_nobody_handles_stops_the_start() -> None:
    with pytest.raises(ValueError, match="send-back"):
        _registered(votes=tuple(DecisionAction))
    with pytest.raises(ValueError, match="send-back"):
        _registered(send_back=_handler)
    with pytest.raises(ValueError, match="approval"):
        _registered(votes=(DecisionAction.REJECT,))
    assert _registered().votes == _VOTES


def test_a_kind_that_does_not_say_what_it_waits_with_stops_the_start() -> None:
    with pytest.raises(TypeError):
        registry.RegisteredProcess(CLAIM_PROCESS.code, CLAIM_PROCESS, _handler)
    with pytest.raises(ValueError, match="waits with"):
        _registered(watched=())


def test_a_vote_a_kind_does_not_take_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = _registered()
    monkeypatch.setattr(
        registry, "registered_processes", lambda: {CLAIM_PROCESS.code: held}
    )
    ballot = SimpleNamespace(vote=DecisionAction.SEND_BACK)
    with pytest.raises(RunRefused):
        registry.decide(
            None,  # type: ignore[arg-type]
            ballot=ballot,  # type: ignore[arg-type]
            people=None,  # type: ignore[arg-type]
            code=CLAIM_PROCESS.code,
        )


def test_send_back_is_offered_only_where_the_row_takes_it() -> None:
    action = ITEM_LIST.action("send_back")
    waiting = {"waiting_kind": "approval"}
    assert not action.applies(waiting)
    assert not action.applies({**waiting, "takes_send_back": False})
    assert action.applies({**waiting, "takes_send_back": True})


@pytest.mark.parametrize(
    ("where", "taken"),
    [
        ("dotmac_campaigns.approval_link", True),
        ("dotmac_content.approval_link", True),
        ("dotmac_fiber_plant.approval_link", False),
    ],
)
def test_each_kind_says_it(where: str, taken: bool) -> None:
    held = import_module(where).REGISTERED
    assert (DecisionAction.SEND_BACK in held.votes) is taken


def test_purchasing_takes_it_where_the_record_can_go_back() -> None:
    from dotmac_procurement.approvals_link import ASKED, module

    assert {subject: asked.back for subject, asked in ASKED.items()} == {
        "requisition": "send_back",
        "purchase_order": "send_back",
        "award": "send_back",
        "award_above_estimate": "send_back",
        "change_order": None,
    }
    for contribution, asked in zip(module.contributions, ASKED.values(), strict=True):
        held = contribution.entry
        assert (DecisionAction.SEND_BACK in held.votes) is (asked.back is not None)


def test_claims_and_advances_take_it() -> None:
    from dotmac_expenses.inbox import PROCESSES

    assert all(DecisionAction.SEND_BACK in held.votes for held in PROCESSES)
