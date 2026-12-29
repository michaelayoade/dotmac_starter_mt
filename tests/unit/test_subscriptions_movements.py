"""Customers gained, lost and returned: what counts, and what does not."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import movements
from dotmac_subscriptions.manifest import module
from dotmac_subscriptions.spans import Services, Span

_TENANT, _CUSTOMER = uuid4(), uuid4()


def _span(started: date, ended: date | None = None, **said) -> Span:
    values = {
        "over": ended is not None,
        "lapsed": False,
        "handed_over": False,
        "taken_over": False,
        "plan_id": None,
        "reason": "",
    } | said
    return Span(ref=uuid4(), started_on=started, ended_on=ended, **values)


class _Db:
    def __init__(self) -> None:
        self.rows: list[movements.SubscriptionMovement] = []

    def scalars(self, _query: object) -> _Db:
        return self

    def all(self) -> list[movements.SubscriptionMovement]:
        return sorted(self.rows, key=lambda row: row.number)

    def add(self, row: movements.SubscriptionMovement) -> None:
        self.rows.append(row)

    def flush(self) -> None:
        return None


@pytest.fixture
def run(monkeypatch):
    db = _Db()

    def _run(
        today: date,
        *spans: Span,
        waiting: tuple[date, ...] = (),
        customer=_CUSTOMER,
    ):
        monkeypatch.setattr(
            movements,
            "services_of",
            stand_in(
                movements.services_of, lambda *_: {customer: Services(spans, waiting)}
            ),
        )
        monkeypatch.setattr(movements, "company_day", lambda *_: today)
        monkeypatch.setattr(
            movements,
            "resolve",
            lambda _db, spec, **_: 7 if spec is movements.LOST_AFTER_DAYS else 90,
        )
        monkeypatch.setattr(movements, "main_area", lambda *_: None)
        movements.refresh(db, _TENANT, datetime.now(UTC))
        return [(row.happened, row.happened_on) for row in db.rows]

    _run.db = db
    return _run


def test_gained_then_lost_only_after_the_days(run):
    start, end = date(2027, 1, 1), date(2027, 3, 1)

    assert run(date(2027, 3, 8), _span(start, end)) == [("gained", start)]
    assert run(date(2027, 3, 9), _span(start, end))[-1] == ("lost", end)


def test_a_gap_shorter_than_the_days_is_neither(run):
    rows = run(
        date(2027, 3, 20),
        _span(date(2027, 1, 1), date(2027, 3, 1)),
        _span(date(2027, 3, 6)),
    )

    assert rows == [("gained", date(2027, 1, 1))]


def test_a_replacement_that_starts_later_is_neither(run):
    old = _span(date(2027, 1, 1), date(2027, 3, 1))

    rows = run(date(2027, 4, 1), old, waiting=(date(2027, 3, 1),))

    assert rows == [("gained", date(2027, 1, 1))]


def test_a_service_taken_over_is_gained_and_marked(run):
    taken = _span(date(2027, 3, 1), taken_over=True)

    assert run(date(2027, 4, 1), taken) == [("gained", date(2027, 3, 1))]
    assert run.db.rows[0].handed_over is True


def test_a_hold_has_no_last_day_and_is_no_loss(run):
    assert run(date(2028, 1, 1), _span(date(2027, 1, 1))) == [
        ("gained", date(2027, 1, 1))
    ]


def test_a_return_and_how_long_they_stayed_and_why(run):
    old = _span(date(2027, 1, 15), date(2027, 4, 14), reason="Moved away")
    run(date(2027, 5, 1), old)

    rows = run(date(2027, 8, 1), old, _span(date(2027, 7, 20)))

    assert [happened for happened, _ in rows] == ["gained", "lost", "returned"]
    lost = run.db.rows[1]
    assert (lost.reason, lost.months_stayed) == ("Moved away", 2)


def test_a_loss_found_late_is_counted_in_the_month_it_is_found(run):
    run(date(2027, 1, 2), _span(date(2027, 1, 1)))

    run(date(2027, 5, 3), _span(date(2027, 1, 1), date(2027, 2, 10)))

    lost = run.db.rows[-1]
    assert (lost.happened_on, lost.month) == (date(2027, 2, 10), "2027-05")
    assert lost.history_from == date(2027, 1, 2)


def test_who_left_and_why_is_behind_its_own_right():
    assert movements.SEE == "customers.leaving.read"
    held = {p.code: set(p.default_roles) for p in module.permissions}
    assert "agent" not in held[movements.READ]
    assert "reporting" in module.works_with


def test_reports_count_only_columns_of_the_movement():
    columns = set(movements.SubscriptionMovement.__table__.columns.keys())

    for report in movements.REPORTS:
        assert set(report.shape.group_by) <= columns


def test_three_figures_counted_where_the_lines_are():
    from dotmac_subscriptions import figures

    assert {m.code for m in figures.MEASURES} == {
        "subscriptions.customers_gained",
        "subscriptions.customers_lost",
        "subscriptions.customers_returned",
    }
    assert {d.code for d in figures.DATASETS} == {m.dataset for m in figures.MEASURES}


def test_handed_over_is_written_as_it_happens_and_marked(run):
    start, end = date(2027, 1, 1), date(2027, 3, 1)
    old = _span(start, end, handed_over=True)

    run(date(2027, 4, 1), old)

    assert run(date(2027, 4, 2), old) == [("gained", start), ("lost", end)]
    assert [row.handed_over for row in run.db.rows] == [False, True]


def test_a_service_of_one_day_is_counted_once_however_often_the_run_runs(run):
    day_ = date(2027, 1, 5)
    for _ in range(3):
        rows = run(date(2027, 2, 1), _span(day_, day_))

    assert rows == [("gained", day_), ("lost", day_)]
    assert [row.number for row in run.db.rows] == [1, 2]


def test_an_import_after_the_first_run_goes_in_its_own_months(run):
    run(date(2027, 1, 2), _span(date(2027, 1, 1)))
    other = uuid4()
    old = _span(date(2019, 5, 1), date(2020, 6, 1))

    run(date(2027, 1, 9), old, customer=other)

    assert [row.month for row in run.db.rows[1:]] == ["2019-05", "2020-06"]


def test_a_sold_service_holds_a_loss_off_only_so_long(run):
    start, end = date(2027, 1, 1), date(2027, 3, 1)
    old = _span(start, end)

    assert run(date(2027, 5, 30), old, waiting=(end,)) == [("gained", start)]
    assert run(date(2027, 5, 31), old, waiting=(end,))[-1] == ("lost", end)

    started = run(date(2027, 7, 2), old, _span(date(2027, 7, 1)))

    assert started[-1] == ("returned", date(2027, 7, 1))


def test_a_hand_over_stands_after_the_new_holder_ends_it(monkeypatch):
    from types import SimpleNamespace

    from dotmac_subscriptions import spans

    a, b = uuid4(), uuid4()

    def contract(customer, status, started, ended=None, replaces=None):
        return SimpleNamespace(
            id=uuid4(),
            customer_id=customer,
            status=status,
            started_on=started,
            ended_on=ended,
            replaces_id=replaces,
            end_reason_id=None,
            created_at=datetime(2027, 1, 1, tzinfo=UTC),
        )

    old = contract(a, "cancelled", date(2027, 1, 1), date(2027, 2, 1))
    new = contract(b, "cancelled", date(2027, 2, 1), date(2028, 3, 1), old.id)

    class Db:
        def scalars(self, _query):
            return SimpleNamespace(all=lambda: [old, new])

        def execute(self, _query):
            return SimpleNamespace(all=list)

    monkeypatch.setattr(spans, "_plans", stand_in(spans._plans, lambda *_: {}))
    found = spans.services_of(Db(), _TENANT)

    assert found[a].spans[0].handed_over is True
    assert found[b].spans[0].taken_over is True

    new.started_on = new.ended_on = None
    new.status = "waiting"
    found = spans.services_of(Db(), _TENANT)

    assert found[a].spans[0].handed_over is False


def test_the_headline_figures_leave_handed_over_lines_out():
    from dotmac_subscriptions import figures

    assert {m.where["handed_over"] for m in figures.MEASURES} == {"false"}


def test_prepaid_left_unpaid_is_lost_on_the_last_paid_day(run):
    start, paid = date(2027, 1, 1), date(2027, 2, 10)
    quiet = _span(start, paid_to=paid)

    assert run(date(2027, 5, 10), quiet) == [("gained", start)]
    assert run(date(2027, 5, 11), quiet)[-1] == ("lost", paid)

    lost = run.db.rows[-1]
    # counted when the limit is reached, not in the month of the last paid day
    assert (lost.month, lost.reason, lost.lapsed) == ("2027-05", "Stopped paying", True)


def test_paying_again_is_came_back_and_not_a_new_customer(run):
    start, paid = date(2027, 1, 1), date(2027, 2, 10)
    run(date(2027, 6, 1), _span(start, paid_to=paid))

    rows = run(date(2027, 7, 2), _span(start, paid_from=date(2027, 7, 1)))

    assert rows[-1] == ("returned", date(2027, 7, 1))
    assert [happened for happened, _ in rows] == ["gained", "lost", "returned"]


def test_a_month_stands_only_after_the_days_past_its_end(run):
    run(date(2027, 1, 2), _span(date(2027, 1, 1)))
    ended = _span(date(2027, 1, 1), date(2027, 1, 31))

    run(date(2027, 2, 8), ended)

    assert run.db.rows[-1].month == "2027-01"


def test_a_service_entered_late_is_a_return_though_it_began_before_the_loss(run):
    start, end = date(2027, 1, 1), date(2027, 3, 1)
    old = _span(start, end)
    run(date(2027, 4, 1), old)

    rows = run(date(2027, 4, 2), old, _span(date(2027, 2, 1)))

    assert rows[-1] == ("returned", end)
    assert run(date(2027, 4, 3), old, _span(date(2027, 2, 1))) == rows


def test_after_stopped_paying_a_withdrawn_ask_is_no_return(run):
    start, paid = date(2027, 1, 1), date(2027, 2, 10)
    run(date(2027, 6, 1), _span(start, paid_to=paid))

    # nothing says paid: the service only no longer reads as unpaid
    rows = run(date(2027, 6, 2), _span(start))

    assert [happened for happened, _ in rows] == ["gained", "lost"]
