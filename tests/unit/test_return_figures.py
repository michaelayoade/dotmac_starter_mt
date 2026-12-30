"""Return figures count only closed months. Not run."""

from __future__ import annotations

from datetime import date

import pytest
from dotmac_accounting import return_figures
from dotmac_accounting.contracts import PeriodStatus
from dotmac_kernel.dataset_query import QueryRefused


class Db:
    def __init__(self, months):
        self.months = months

    def execute(self, _statement):
        return self

    def all(self):
        return self.months


_FIRST, _LAST = date(2026, 1, 1), date(2026, 2, 28)
_JAN = (date(2026, 1, 1), date(2026, 1, 31))
_FEB = (date(2026, 2, 1), date(2026, 2, 28))
_FEB_BUT_ONE_DAY = (date(2026, 2, 1), date(2026, 2, 27))
_EXTRA = (date(2026, 2, 28), date(2026, 2, 28))


@pytest.mark.parametrize(
    ("second", "said"),
    [
        (PeriodStatus.OPEN, "not closed"),
        (PeriodStatus.REOPENED, "being changed"),
    ],
)
def test_a_month_that_is_open_stops_the_figure(second, said) -> None:
    db = Db([(*_JAN, PeriodStatus.LOCKED, False), (*_FEB, second, False)])

    with pytest.raises(QueryRefused, match=said):
        return_figures._require_closed(db, None, _FIRST, _LAST)


def test_the_figures_ask_a_right_the_module_declares() -> None:
    """D-1927: a misspelt right is one nobody can hold."""
    from dotmac_accounting.manifest import module

    data = return_figures.DATA

    assert data in module.datasets
    assert {data.permission, data.export_permission} <= {
        right.code for right in module.permissions
    }
    # taking them out is the circle of the other reports of the books
    assert data.export_permission == "accounting.report.export"


def test_a_day_no_month_covers_stops_it() -> None:
    db = Db([(*_JAN, PeriodStatus.LOCKED, False)])

    with pytest.raises(QueryRefused, match="not closed"):
        return_figures._require_closed(db, None, _FIRST, _LAST)


def test_all_months_closed() -> None:
    db = Db(
        [
            (*_JAN, PeriodStatus.LOCKED, False),
            (*_FEB, PeriodStatus.SOFT_CLOSED, False),
        ]
    )

    return_figures._require_closed(db, None, _FIRST, _LAST)


def _with_an_extra_month(status):
    return Db(
        [
            (*_JAN, PeriodStatus.LOCKED, False),
            (*_FEB_BUT_ONE_DAY, PeriodStatus.LOCKED, False),
            (*_EXTRA, status, True),
        ]
    )


@pytest.mark.parametrize("status", [PeriodStatus.OPEN, PeriodStatus.FUTURE])
def test_an_extra_month_not_closed_stops_it(status) -> None:
    with pytest.raises(QueryRefused, match="corrections are still open"):
        return_figures._require_closed(
            _with_an_extra_month(status), None, _FIRST, _LAST
        )


def test_a_closed_extra_month_holds_its_days() -> None:
    return_figures._require_closed(
        _with_an_extra_month(PeriodStatus.LOCKED), None, _FIRST, _LAST
    )
