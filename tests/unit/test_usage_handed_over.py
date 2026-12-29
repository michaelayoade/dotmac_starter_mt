"""Extra use and bought data of a service handed over: nothing from before the
first day charged here, by the company's own day.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_usage_rating import charges, months, periods
from dotmac_usage_rating.models import MonthState, UsageMonth

TENANT = uuid.uuid4()


def _wired(monkeypatch, since: date | None) -> None:
    payer = SimpleNamespace(
        billing_account_id=uuid.uuid4(),
        tax_category="standard",
        price_includes_tax=False,
        prepaid=True,
        since=since,
    )
    monkeypatch.setattr(
        charges, "payer_port", lambda: SimpleNamespace(payer=lambda *a: payer)
    )
    monkeypatch.setattr(
        charges, "load_display", lambda *a: SimpleNamespace(timezone="Africa/Lagos")
    )


def _bought(at: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        service_id=uuid.uuid4(),
        price=Decimal(500),
        currency="NGN",
        bytes=5_000_000_000,
        ordered_at=at,
        state=charges.TopUpState.ordered,
        period_start=date(2027, 1, 1),
    )


@pytest.mark.parametrize(
    ("at", "asked"),
    [
        (datetime(2027, 1, 14, 12, tzinfo=UTC), False),
        # half past eleven at night in UTC is the 15th for the company
        (datetime(2027, 1, 14, 23, 30, tzinfo=UTC), True),
        (datetime(2027, 1, 15, 12, tzinfo=UTC), True),
    ],
)
def test_bought_data_by_the_day_it_was_bought(monkeypatch, at, asked) -> None:
    _wired(monkeypatch, date(2027, 1, 15))
    monkeypatch.setattr(
        charges, "month_over", stand_in(charges.month_over, lambda *a: False)
    )

    found = charges.bought_charge(None, TENANT, _bought(at))

    assert (found is not None) is asked


def test_a_month_charged_elsewhere_is_not_asked(monkeypatch) -> None:
    _wired(monkeypatch, date(2027, 1, 1))
    monkeypatch.setattr(
        charges, "not_charged", stand_in(charges.not_charged, lambda *a: Decimal(0))
    )
    row = SimpleNamespace(
        id=uuid.uuid4(),
        service_reference=str(uuid.uuid4()),
        net_amount=Decimal(900),
        usage_reference="usage:2026-12-01",
        usage_occurred_at=datetime(2026, 12, 20, tzinfo=UTC),
    )

    assert charges.charge_of(None, TENANT, row) is None


# -- the month in which charging moved here ----------------------------------

_GB = 1_000_000_000


def _split(
    monkeypatch,
    before: int,
    after: int,
    chosen: str | None = None,
    read_from: int = 1,
    nobody: bool = False,
):
    """A January of 100 GB included, charging moved here on the 15th."""
    since = date(2027, 1, 15)
    used = {
        (date(2027, 1, 1), date(2027, 1, 31)): (before + after) * _GB,
        (date(2027, 1, 1), date(2027, 1, 14)): before * _GB,
        (since, date(2027, 1, 31)): after * _GB,
    }
    port = SimpleNamespace(
        countable_from=lambda *a: None,
        first_read=lambda *a: date(2027, 1, read_from),
        used_bytes=lambda db, t, s, first, last: used[first, last],
        others_days=lambda *a: [],
    )
    rule = SimpleNamespace(
        id=uuid.uuid4(), code="extra", effective_until=None, currency="NGN"
    )
    allowance = SimpleNamespace(
        ends_from=None,
        rule_id=rule.id,
        customer_id=uuid.uuid4(),
        origin=periods.AllowanceOrigin.service,
        included_bytes=100 * _GB,
        most_extra_bytes=None,
    )
    monkeypatch.setattr(
        periods,
        "charged_here_from",
        stand_in(periods.charged_here_from, lambda *a: since),
    )
    monkeypatch.setattr(periods, "use_port", lambda: port)
    month = date(2027, 1, 1) if nobody else None
    monkeypatch.setattr(
        periods,
        "nobody_charges",
        stand_in(periods.nobody_charges, lambda *a: month),
    )
    monkeypatch.setattr(
        periods, "settings_display", lambda *a: SimpleNamespace(timezone=UTC)
    )
    # the allowance, its rule, what was bought, then what a person chose
    found = [allowance, rule, 0, chosen]
    db = SimpleNamespace(scalar=lambda *a: found.pop(0))
    answer = periods.worked(db, TENANT, uuid.uuid4(), date(2027, 1, 1))
    return answer if isinstance(answer, str) else answer[2]


@pytest.mark.parametrize(
    ("before", "after", "gigabytes"),
    [
        (0, 130, 30),  # nothing used before: one figure
        (40, 50, 0),  # inside the allowance either way
    ],
)
def test_one_figure_is_charged(monkeypatch, before, after, gigabytes) -> None:
    assert _split(monkeypatch, before, after) == Decimal(gigabytes)


@pytest.mark.parametrize(
    ("chosen", "expected"),
    [
        (None, "part_month"),  # 70 GB or 20 GB: neither is guessed
        ("after_them", Decimal(70)),
        ("days_alone", Decimal(20)),
    ],
)
def test_two_figures_are_a_persons(monkeypatch, chosen, expected) -> None:
    # 50 GB before the day, 120 GB from it
    assert _split(monkeypatch, 50, 120, chosen) == expected


@pytest.mark.parametrize("part", [True, False], ids=["the part", "a whole month"])
def test_a_split_month_is_asked_only_at_the_part(monkeypatch, part) -> None:
    _wired(monkeypatch, date(2027, 1, 15))
    monkeypatch.setattr(
        charges, "not_charged", stand_in(charges.not_charged, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        charges, "_at_the_part", stand_in(charges._at_the_part, lambda *a: part)
    )
    monkeypatch.setattr(
        charges, "not_asked", stand_in(charges.not_asked, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        charges, "left_out", stand_in(charges.left_out, lambda *a: False)
    )
    row = SimpleNamespace(
        id=uuid.uuid4(),
        service_reference=str(uuid.uuid4()),
        net_amount=Decimal(900),
        quantity=Decimal(9),
        currency="NGN",
        rule_id=uuid.uuid4(),
        rated_at=datetime(2027, 2, 2, tzinfo=UTC),
        usage_reference="usage:2027-01-01",
        usage_occurred_at=datetime(2027, 1, 1, tzinfo=UTC),
    )

    assert (charges.charge_of(None, TENANT, row) is not None) is part


@pytest.mark.parametrize(
    ("invoiced", "said_by", "status"),
    [
        (False, None, "elsewhere"),
        (True, None, "differs"),
        (True, "a person", "credited"),
    ],
    ids=["never invoiced", "invoiced here", "credited by a person"],
)
def test_use_invoiced_here_and_charged_elsewhere(
    monkeypatch, invoiced, said_by, status
) -> None:
    given: list = []
    monkeypatch.setattr(
        periods, "worked", stand_in(periods.worked, lambda *a, **k: "elsewhere")
    )
    monkeypatch.setattr(
        periods, "rated_for", stand_in(periods.rated_for, lambda *a: (Decimal(9), 1))
    )
    monkeypatch.setattr(
        periods, "billed", stand_in(periods.billed, lambda *a: invoiced)
    )
    monkeypatch.setattr(
        periods, "settled_at", stand_in(periods.settled_at, lambda *a: Decimal(9))
    )
    monkeypatch.setattr(
        periods,
        "give_back",
        stand_in(
            periods.give_back,
            lambda db, **said: (
                given.append(said["extra"]) or SimpleNamespace(answer="credited")
            ),
        ),
    )
    db = SimpleNamespace(scalar=lambda *a: uuid.uuid4())

    answer = periods.close_period(
        db,
        scope=SimpleNamespace(tenant_id=TENANT),
        service_id=uuid.uuid4(),
        first=date(2027, 1, 1),
        zone=UTC,
        now=datetime(2027, 2, 3, tzinfo=UTC),
        grace_days=0,
        said_by=said_by,
    )

    assert answer.status == status
    assert given == ([Decimal(0)] if status == "credited" else [])


@pytest.mark.parametrize(
    ("rated", "said_by", "extra", "status"),
    [
        (0, None, 5, "differs"),
        (0, "a person", 5, "differs"),
        (0, "a person", 0, "nothing"),
        (4, None, 9, "differs"),
        (4, "a person", 9, "differs"),
        (4, None, 1, "differs"),
    ],
    ids=[
        "nothing: a run",
        "nothing: a person asking more",
        "nothing: no difference",
        "an amount: a run",
        "an amount: a person asking more",
        "an amount: a run counting less",
    ],
)
def test_a_settled_month_is_never_rated_again(
    monkeypatch, rated, said_by, extra, status
) -> None:
    first = date(2027, 1, 1)
    monkeypatch.setattr(
        periods,
        "worked",
        stand_in(
            periods.worked,
            lambda *a, **k: (SimpleNamespace(customer_id=None), None, Decimal(extra)),
        ),
    )
    monkeypatch.setattr(
        periods,
        "rated_for",
        stand_in(periods.rated_for, lambda *a: (Decimal(rated), 0)),
    )
    monkeypatch.setattr(periods, "billed", stand_in(periods.billed, lambda *a: False))
    monkeypatch.setattr(
        periods,
        "settled_months",
        stand_in(periods.settled_months, lambda *a: {first}),
    )
    monkeypatch.setattr(
        periods, "settled_at", stand_in(periods.settled_at, lambda *a: Decimal(rated))
    )
    monkeypatch.setattr(
        periods,
        "differs",
        stand_in(periods.differs, lambda db, **k: k["extra"] != k["rated"]),
    )
    monkeypatch.setattr(
        periods,
        "give_back",
        stand_in(periods.give_back, lambda *a, **k: SimpleNamespace(answer="nothing")),
    )
    monkeypatch.setattr(periods, "use_port", lambda: None)
    answer = periods.close_period(
        None,
        scope=SimpleNamespace(tenant_id=TENANT),
        service_id=uuid.uuid4(),
        first=first,
        zone=UTC,
        now=datetime(2027, 2, 3, tzinfo=UTC),
        grace_days=0,
        said_by=said_by,
    )
    assert answer.status == status


@pytest.mark.parametrize(
    ("kept", "after"),
    [
        (MonthState.nothing, MonthState.failed),
        (MonthState.nothing, MonthState.no_price),
        (MonthState.charged, MonthState.failed),
        (MonthState.charged, MonthState.no_price),
    ],
    ids=["nothing, failed", "nothing, no price", "amount, failed", "amount, no price"],
)
def test_a_later_result_never_opens_a_settled_month(monkeypatch, kept, after) -> None:
    row = UsageMonth(state=kept, settled_on=None, detail=None)
    monkeypatch.setattr(months, "owed", stand_in(months.owed, lambda *a: []))
    db = SimpleNamespace(scalar=lambda *a: row, flush=lambda: None, add=None)
    months.keep(db, uuid.uuid4(), uuid.uuid4(), date(2030, 1, 1), after, "code")
    assert (row.state, row.settled_as, row.uncharged) == (after, kept.value, False)
    assert row.settled_on is not None


def test_a_month_elsewhere_is_not_settled(monkeypatch) -> None:
    row = UsageMonth(state=MonthState.nothing, settled_on=None, detail=months.OTHERS)
    monkeypatch.setattr(months, "owed", stand_in(months.owed, lambda *a: []))
    monkeypatch.setattr(
        months,
        "charged_by_others",
        stand_in(months.charged_by_others, lambda *a: True),
    )
    db = SimpleNamespace(scalar=lambda *a: row, flush=lambda: None, add=None)
    months.keep(
        db, uuid.uuid4(), uuid.uuid4(), date(2030, 1, 1), MonthState.failed, "code"
    )
    assert (row.settled_on, row.uncharged) == (None, True)


@pytest.mark.parametrize(
    ("read", "settled", "status"),
    [
        (None, False, "behind"),
        (datetime(2027, 1, 31, 23, tzinfo=UTC), False, "behind"),
        (datetime(2027, 2, 1, 1, tzinfo=UTC), False, "nothing"),
        (datetime(2027, 1, 20, tzinfo=UTC), True, "nothing"),
    ],
    ids=["nothing read", "reading behind", "reading past", "settled before"],
)
def test_no_month_settles_before_the_reading_passed_its_end(
    monkeypatch, read, settled, status
) -> None:
    first = date(2027, 1, 1)
    monkeypatch.setattr(
        periods,
        "worked",
        stand_in(
            periods.worked,
            lambda *a, **k: (SimpleNamespace(customer_id=None), None, Decimal(0)),
        ),
    )
    monkeypatch.setattr(
        periods, "use_port", lambda: SimpleNamespace(read_up_to=lambda *a: read)
    )
    monkeypatch.setattr(
        periods, "rated_for", stand_in(periods.rated_for, lambda *a: (Decimal(0), 0))
    )
    monkeypatch.setattr(periods, "billed", stand_in(periods.billed, lambda *a: False))
    monkeypatch.setattr(
        periods,
        "settled_months",
        stand_in(periods.settled_months, lambda *a: {first} if settled else set()),
    )
    monkeypatch.setattr(
        periods, "differs", stand_in(periods.differs, lambda *a, **k: False)
    )
    monkeypatch.setattr(
        periods,
        "give_back",
        stand_in(periods.give_back, lambda *a, **k: SimpleNamespace(answer="nothing")),
    )
    answer = periods.close_period(
        None,
        scope=SimpleNamespace(tenant_id=TENANT),
        service_id=uuid.uuid4(),
        first=first,
        zone=UTC,
        now=datetime(2027, 2, 3, tzinfo=UTC),
        grace_days=0,
    )
    assert answer.status == status


def test_a_month_nobody_charges_is_not_asked(monkeypatch) -> None:
    # charging moved here on the 15th, read only from the 10th, 120 GB of 100
    assert _split(monkeypatch, 0, 120, read_from=10, nobody=True) == "elsewhere"


def test_a_month_nobody_was_asked_about_is_charged(monkeypatch) -> None:
    # said before the month began that it is charged here: first read on the 5th
    assert _split(monkeypatch, 0, 120, read_from=5) == Decimal(20)


def test_an_old_month_that_cant_be_worked_out_stays_shown(monkeypatch) -> None:
    months_ = {date(2025, month, 1) for month in range(1, 13)}
    months_ |= {date(2026, 1, 1)}
    monkeypatch.setattr(
        periods,
        "settled_months",
        stand_in(periods.settled_months, lambda *a: months_),
    )
    monkeypatch.setattr(
        periods, "worked", stand_in(periods.worked, lambda *a, **k: "no_price")
    )
    monkeypatch.setattr(
        periods, "rated_for", stand_in(periods.rated_for, lambda *a: (Decimal(5), 1))
    )
    monkeypatch.setattr(
        periods, "settled_at", stand_in(periods.settled_at, lambda *a: Decimal(5))
    )
    monkeypatch.setattr(periods, "use_port", lambda: None)
    db = SimpleNamespace(scalars=lambda *a: [])
    found = periods.differences(db, TENANT, uuid.uuid4())
    assert len(found) == 13
    assert found[0] == (date(2025, 1, 1), Decimal(5), "no price")


def test_a_month_settled_before_the_upgrade_shows_no_difference(monkeypatch) -> None:
    monkeypatch.setattr(
        periods,
        "settled_months",
        stand_in(
            periods.settled_months, lambda *a: {date(2027, 1, 1), date(2027, 3, 1)}
        ),
    )
    monkeypatch.setattr(
        periods,
        "use_port",
        lambda: SimpleNamespace(countable_from=lambda *a: date(2027, 3, 1)),
    )
    monkeypatch.setattr(
        periods, "worked", stand_in(periods.worked, lambda *a, **k: "no_price")
    )
    monkeypatch.setattr(
        periods, "rated_for", stand_in(periods.rated_for, lambda *a: (Decimal(5), 1))
    )
    monkeypatch.setattr(
        periods, "settled_at", stand_in(periods.settled_at, lambda *a: Decimal(5))
    )
    db = SimpleNamespace(scalars=lambda *a: [])
    found = periods.differences(db, TENANT, uuid.uuid4())
    assert found == [(date(2027, 3, 1), Decimal(5), "no price")]


def test_the_word_of_a_reading_behind_goes_when_the_month_settles(
    monkeypatch,
) -> None:
    row = UsageMonth(state=MonthState.not_read, settled_on=None, detail=months.BEHIND)
    monkeypatch.setattr(months, "owed", stand_in(months.owed, lambda *a: []))
    monkeypatch.setattr(
        months,
        "charged_by_others",
        stand_in(months.charged_by_others, lambda *a: False),
    )
    db = SimpleNamespace(scalar=lambda *a: row, flush=lambda: None, add=None)
    months.keep(db, uuid.uuid4(), uuid.uuid4(), date(2030, 1, 1), MonthState.nothing)
    assert (row.detail, row.settled_as) == (None, "nothing")
