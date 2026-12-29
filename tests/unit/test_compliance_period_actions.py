"""The calendar page's buttons are actions on a period and on the duty list."""

from __future__ import annotations

from dotmac_compliance_reporting.duty_actions import (
    DO,
    DUTY_LIST_ACTIONS,
    MANAGE,
    PERIOD_ACTIONS,
)


def test_a_period_is_closed_and_opened_with_the_old_rights() -> None:
    said = {a.code: a for a in PERIOD_ACTIONS}
    assert {code: a.rights for code, a in said.items()} == {
        "done": DO,
        "skip": DO,
        "reopen": MANAGE,
    }
    assert [f.name for f in said["done"].ask] == ["evidence"]
    assert [f.name for f in said["skip"].ask] == ["why"]
    assert said["done"].spec["applies_to"]({"status": "open"})
    assert not said["done"].spec["applies_to"]({"status": "done"})
    assert said["reopen"].spec["applies_to"]({"status": "done"})


def test_a_duty_is_added_from_the_list() -> None:
    said = {a.code: a for a in DUTY_LIST_ACTIONS}
    assert [f.name for f in said["new"].ask] == ["short_code", "duty_name", "authority"]
    assert not said["suggest"].ask
    assert all(a.spec["on"] == "list" and a.rights == MANAGE for a in said.values())
