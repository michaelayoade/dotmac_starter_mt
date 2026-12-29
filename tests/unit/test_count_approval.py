"""A count's approval holds what was counted; asking for it is off at the start."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inventory import actions
from dotmac_inventory.settings import (
    COUNT_APPROVAL,
    COUNT_APPROVAL_ABOVE,
    COUNT_SECOND_PERSON,
    ISSUE_AFTER_HOURS,
)


def _line(quantity: str) -> SimpleNamespace:
    return SimpleNamespace(
        item=uuid4(),
        quantity=Decimal(quantity),
        lot=None,
        lot_code=None,
        serial=None,
        serial_numbers=None,
        unit_cost=None,
    )


def test_off_at_the_start_and_any_difference_once_on() -> None:
    assert COUNT_APPROVAL.default is False
    assert COUNT_APPROVAL_ABOVE.default == 0


def test_a_changed_line_is_another_count() -> None:
    place, line = uuid4(), _line("2")
    before = actions._digest(place, [line])

    line.quantity = Decimal("2.000")
    assert actions._digest(place, [line]) == before
    line.quantity = Decimal("1")
    assert actions._digest(place, [line]) != before


def test_a_second_person_and_issuing_by_itself_are_off_at_the_start() -> None:
    assert COUNT_SECOND_PERSON.default is False
    assert ISSUE_AFTER_HOURS.default == 0


def test_who_counted_is_no_second_person() -> None:
    counter, other = uuid4(), uuid4()
    document = SimpleNamespace(counted_by=str(counter))

    assert actions._not_second(document, counter)
    assert actions._not_second(document, None)
    assert actions._not_second(document, other) is None
    document.counted_by = f"{counter} {other}"
    assert actions._not_second(document, other)
    document.counted_by = None
    assert actions._not_second(document, other)


def test_a_confirmed_transfer_holds_where_it_goes() -> None:
    place, van = uuid4(), uuid4()
    issue = SimpleNamespace(movement="issue", from_warehouse=place, to_warehouse=None)
    assert actions.confirmed_as(issue, []) == actions._digest(place, [])

    moved = SimpleNamespace(movement="transfer", from_warehouse=place, to_warehouse=van)
    held = actions.confirmed_as(moved, [])
    moved.to_warehouse = uuid4()
    assert actions.confirmed_as(moved, []) != held


def test_only_a_prepared_issue_of_a_request_is_confirmed() -> None:
    document = SimpleNamespace(movement="issue", caused_by_kind="material_request")
    assert actions._unconfirmable(None, document) is None  # type: ignore[arg-type]
    moved = SimpleNamespace(movement="transfer", caused_by_kind="material_request")
    assert actions._unconfirmable(None, moved) is None  # type: ignore[arg-type]
    for change in (
        {"movement": "count"},
        {"caused_by_kind": None},
        {"movement": "transfer", "caused_by_kind": "transit"},
    ):
        other = SimpleNamespace(**{**vars(document), **change})
        assert actions._unconfirmable(None, other)  # type: ignore[arg-type]
