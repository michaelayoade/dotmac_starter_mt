"""Which record actions a rule may carry out, and no others."""

from __future__ import annotations

from dotmac_campaigns.models import Campaign
from dotmac_forms.openings import OPENINGS
from dotmac_kernel.doctype import action
from dotmac_network_control.definitions import DeviceRollout
from dotmac_people.records import RotaShift
from dotmac_projects.definitions import Milestone
from dotmac_projects.models import Project


def _by_rule(model: type) -> set[str]:
    return {a.code for a in model.__kind__.lifecycle.actions if a.by_rule}


def test_each_marked_action_and_no_other_of_its_kind() -> None:
    assert _by_rule(Project) == {"hold"}
    assert _by_rule(Milestone) == {"miss"}
    assert _by_rule(RotaShift) == {"publish"}
    assert _by_rule(DeviceRollout) == {"stop"}
    assert _by_rule(OPENINGS.model) == {"close"}
    assert _by_rule(Campaign) == {"pause"}


def test_an_approval_is_never_marked() -> None:
    try:
        action(
            "approve", "Approve", right="x.y.approve", from_states=("a",), by_rule=True
        )
    except Exception:
        return
    raise AssertionError("a rule was allowed to approve")
