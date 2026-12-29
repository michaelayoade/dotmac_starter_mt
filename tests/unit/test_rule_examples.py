"""Ready examples of rules, and looking back without doing."""

from __future__ import annotations

import dotmac_expenses.manifest  # noqa: F401
import dotmac_people.manifest  # noqa: F401
import dotmac_work_orders.manifest  # noqa: F401 -- they offer their examples
from dotmac_kernel.automation_port import rule_examples
from dotmac_workflow_runtime import automations


def test_each_example_fills_a_status_rule_with_starting_texts() -> None:
    mine = {e.code: e for e in rule_examples()}
    assert {
        "people.leave_cover",
        "work_orders.visit_done",
        "expenses.claim_approved",
    } <= set(mine)
    assert all(
        e.event == "status" and e.event_value and e.values for e in mine.values()
    )


def test_a_look_back_reads_a_bounded_number_of_saves() -> None:
    assert automations.LOOK_BACK_EVENTS == 500
