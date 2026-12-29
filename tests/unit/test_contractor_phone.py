"""A contractor reads the customer's phone only around the visit. Not run."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from dotmac_kernel import dataset_query
from dotmac_work_orders import (
    manifest,  # noqa: F401  (registers the rule)
    phone,
)


def test_the_customers_details_and_files_are_held_back_from_contractors() -> None:
    held = dataset_query._HELD_BACK
    for field in phone.CUSTOMERS_OWN:
        assert held[("visit", "installer", field)] is phone.contractor_may_see
    assert held[("visit", "installer", "files")] is phone.files_still_open
    assert ("visit", "customer", "contact_phone") not in held


@pytest.mark.parametrize(
    ("days", "first", "after"),
    [(1, "2027-03-09", "2027-03-12"), (0, "2027-03-10", "2027-03-11")],
)
def test_the_planned_day_decides_and_never_the_button(
    monkeypatch: pytest.MonkeyPatch, days: int, first: str, after: str
) -> None:
    monkeypatch.setattr(phone, "company_zone", lambda *a: UTC)
    monkeypatch.setattr(phone, "resolve", lambda *a, **k: days)
    condition = phone.contractor_may_see(
        None, uuid4(), datetime(2027, 3, 10, 9, tzinfo=UTC)
    )
    bounds = [
        value
        for value in condition.compile().params.values()
        if isinstance(value, datetime)
    ]
    assert bounds == [
        datetime.fromisoformat(f"{day}T00:00:00+00:00") for day in (first, after)
    ]


def test_a_visit_without_a_running_day_is_closed_to_them() -> None:
    assert not {"draft", "offered"} & set(phone.SHOWN_STATUSES)
