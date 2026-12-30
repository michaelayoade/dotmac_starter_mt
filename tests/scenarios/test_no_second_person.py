"""A second person is never compulsory, in any module: every setting that asks
for one starts off, and nothing refuses its maker except by such a setting.

A failure names the file, whose first folder is the owning module. There is no
list of exceptions. Expense claims and advances have a rule of their own, the
owner's decision of 27 December ("expense should have secondary approver"): an
approver and a secondary approver, asked at the start, and a setting switches
the secondary one off.
"""

from __future__ import annotations

import re

from dotmac_approvals.contracts import PolicyRevision
from dotmac_approvals.process_contracts import ProcessSettings
from dotmac_billing.opening_window_contracts import OpeningWindowV1
from dotmac_kernel.settings_resolver import all_specs

import app.example.main  # noqa: F401  (every module declares its settings)
from tests.scenarios.second_person import (
    processes_that_start_refusing_their_own,
    refusals_of_the_maker,
)

_ASKS = re.compile(
    r"second.?person|separat\w* (of duties|publisher)|separate_publisher|four.?eye"
    r"|two.?person|maker.?checker|sign_not_maker|somebody else|another person"
    r"|different person",
    re.I,
)


#: Whose processes the decision of its own covers.
_DECIDED = "dotmac-expenses/"


def test_expenses_have_a_secondary_approver_that_can_be_switched_off() -> None:
    found = [s for s in all_specs() if s.key == "secondary_approver"]
    assert [str(s.domain) for s in found] == ["expenses"], "[expenses] no setting"
    assert found[0].default is True, "[expenses] it does not start on"
    assert found[0].value_type.value == "boolean", "[expenses] not a switch"


def test_every_second_person_setting_starts_off() -> None:
    asking = [
        spec
        for spec in all_specs()
        if isinstance(spec.default, bool) and _ASKS.search(f"{spec.key} {spec.label}")
    ]
    assert len(asking) >= 10, "the settings were not found, so nothing was checked"
    on = [f"{s.domain}.{s.key}" for s in asking if s.default]
    assert not on, f"a second person starts on: {on}"


def test_approvals_start_by_allowing_the_maker() -> None:
    assert ProcessSettings().allow_own_approval
    assert ProcessSettings().allow_repeat_approver
    assert PolicyRevision.__dataclass_fields__["allow_self_approval"].default
    assert OpeningWindowV1.__dataclass_fields__["dual_control"].default == "off"
    refusing = [
        line
        for line in processes_that_start_refusing_their_own()
        if not line.startswith(_DECIDED)
    ]
    assert not refusing, "\n".join(refusing)


def test_no_action_refuses_its_maker_without_a_setting() -> None:
    refusing = refusals_of_the_maker()
    assert not refusing, "\n".join(refusing)
