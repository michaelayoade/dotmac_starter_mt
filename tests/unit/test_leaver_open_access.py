"""A leaver whose access could not be closed is on somebody's list."""

from __future__ import annotations

from dotmac_kernel.waiting import WORK_POINT
from dotmac_people.manifest import module
from dotmac_people.open_access import OPEN_ACCESS


def test_the_open_access_list_is_part_of_what_waits() -> None:
    given = [c.entry for c in module.contributions if c.point == WORK_POINT]
    assert OPEN_ACCESS in given
    assert OPEN_ACCESS.right == "people.employee.end"
