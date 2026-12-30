"""A switched-off person's address, a staff message sent again, "Did not start"
beside a running employment, and a visit sent back to the planner."""

from __future__ import annotations

import inspect
from uuid import uuid4

from dotmac_kernel.exceptions import DomainError
from dotmac_people import work
from dotmac_people.handover import HANDOVER
from dotmac_template_studio import notice_service, notices
from dotmac_ticketing import people_care_link as care_ticketing
from dotmac_work_orders import people_care_link as care_work_orders
from dotmac_work_orders.field import give_back
from dotmac_work_orders.models import WorkOrder


def test_a_switched_off_person_is_written_to_on_their_contacts_first() -> None:
    assert "not on and one.value == own" in inspect.getsource(notices.reach_address)


def test_a_staff_message_is_not_sent_again_to_somebody_switched_off() -> None:
    assert "not row.for_customer" in inspect.getsource(notice_service.send_again)


def test_did_not_start_waits_for_the_earlier_employment() -> None:
    assert "_earlier_runs_until" in inspect.getsource(work.end_employment)


def test_a_visit_sent_back_is_on_nobody_and_not_under_way() -> None:
    row = WorkOrder(status="dispatched", installer_id=uuid4())
    give_back(row)
    assert row.installer_id is None
    assert row.status == "scheduled"


def test_work_that_started_is_not_sent_back() -> None:
    row = WorkOrder(status="in_progress", installer_id=uuid4())
    try:
        give_back(row)
    except DomainError:
        pass
    else:
        raise AssertionError("sent back")
    assert row.installer_id is not None


def test_only_visits_can_go_back_to_the_planner() -> None:
    def entry(bridge: object) -> object:
        given = bridge.module.contributions  # type: ignore[attr-defined]
        return next(c.entry for c in given if c.point == HANDOVER)

    assert entry(care_work_orders).back is not None  # type: ignore[attr-defined]
    assert entry(care_ticketing).back is None  # type: ignore[attr-defined]


def test_only_a_confirmed_or_staff_written_address_of_the_switched_off() -> None:
    said = inspect.getsource(notices.reach_address)
    assert "on or one.proved or one.noted" in said
    assert "held[0].value if held else None" in said
