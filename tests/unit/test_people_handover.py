"""What stands on a leaver is handed over by each owner's right. Not run."""

from __future__ import annotations

from dotmac_people import handover, handover_own


def test_each_sort_asks_its_owners_right() -> None:
    assert {s.code: s.right for s in handover_own.SOURCES} == {
        "leave": "people.leave.grant",
        "post": "people.employee.change",
    }


def test_the_list_is_hung_on_the_staff_record_and_takes_many() -> None:
    assert handover.HANDOVER_RELATION.of == "employee"
    assert handover.HANDOVER_RELATION.filter == "employee"
    (action,) = handover.HANDOVER_LIST.actions
    assert action.bulk
    assert handover.HANDOVER_LIST.read == "people.employee.end"


def test_a_row_names_the_person_the_sort_and_the_thing() -> None:
    assert handover._parts("e:approval:run:2") == ("e", "approval", "run:2")


def test_ending_an_employment_is_told_and_not_refused() -> None:
    from dotmac_people import staff_forms

    ending = next(a for a in staff_forms.EMPLOYEE_ACTIONS if a.code == "end_employment")
    assert ending.shows is handover.still_held


def test_every_word_a_source_refuses_with_is_declared() -> None:
    (action,) = handover.HANDOVER_LIST.actions
    for word in (handover.OWN_LEAVE, handover.NO_POST, handover.NO_DAY):
        assert word in action.refusals


def test_a_post_without_a_last_day_is_not_handed_over() -> None:
    class Db:
        def scalar(self, *_):
            return None

    assert handover_own._notice_day(Db(), None, None) is None
