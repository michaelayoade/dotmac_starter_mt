"""A process that names a person stands on the hand-over list (W5)."""

from __future__ import annotations

from dotmac_people import approval_managers, handover


def test_being_named_is_a_sort_to_hand_over() -> None:
    codes = [
        c.entry.code
        for c in approval_managers.module.contributions
        if c.point == handover.HANDOVER
    ]
    assert codes == ["approval", "approval_named"]
    action = handover.HANDOVER_LIST.actions[0]
    assert handover.NAMED_THERE in action.refusals
