"""What sales is measured by. New tests from the rules, unrun; the figures
against a database are not covered here."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.measures import check_measure
from dotmac_sales import follow_ups, moments
from dotmac_sales.measured import MEASURES


@pytest.mark.parametrize(
    "measure", [*MEASURES, follow_ups.IN_TIME], ids=lambda one: one.code
)
def test_a_measure_fits_its_data(measure: Any) -> None:
    data = {d.code: d for d in follow_ups.module_with_follow_ups.datasets}
    assert not check_measure(measure, data[measure.dataset])


class _Db:
    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.added: list[Any] = []

    def scalar(self, _query: Any) -> Any:
        return self.answers.pop(0)

    def add(self, row: Any) -> None:
        self.added.append(row)

    def flush(self) -> None:
        pass


@pytest.mark.parametrize("contacted_before", [False, True])
def test_only_the_first_contact_by_a_person_is_counted(contacted_before: bool) -> None:
    came = datetime(2026, 1, 1, tzinfo=UTC)
    db = _Db(*((uuid4(),) if contacted_before else (None, came)))
    moments.note(
        db,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        lead_id=uuid4(),
        moment=moments.CONTACTED,
        at=datetime(2026, 1, 2, tzinfo=UTC),
        by_id=uuid4(),
    )
    (row,) = db.added
    assert row.is_first is not contacted_before
    assert row.since_at == (None if contacted_before else came)
