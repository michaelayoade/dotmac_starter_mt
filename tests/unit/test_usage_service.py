"""A session report counts once, a correction is a new entry, and one
organisation never reaches another's use."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_usage import counting
from dotmac_usage.contracts import Conflict
from dotmac_usage.counting import (
    SessionReport,
    correct_day,
    mark_no_stop,
    others_days,
    record_report,
    unread_days,
    used_between,
)
from dotmac_usage.models import TENANT_TABLES, UsageDay, metadata_table
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()
SERVICE = uuid.uuid4()
NOW = datetime(2030, 1, 10, 12, tzinfo=UTC)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    import dotmac_customers.models  # noqa: F401  (the key's other table)

    monkeypatch.setattr(
        counting,
        "settings_display",
        lambda db, tenant_id: SimpleNamespace(timezone=ZoneInfo("UTC")),
    )
    monkeypatch.setattr(
        counting,
        "resolve_value",
        lambda db, domain, key, tenant_id: {"counter.stale_hours": 24}[key],
    )
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_usage": None, "mod_customers": None}
        },
    )
    Tenant.__table__.create(engine)
    Base.metadata.tables["mod_customers.customer_accounts"].create(engine)
    for name in TENANT_TABLES:
        metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                Tenant(id=TENANT_A, slug="a", name="A"),
                Tenant(id=TENANT_B, slug="b", name="B"),
            ]
        )
        session.flush()
        yield session
    engine.dispose()


def _take(db: Session, minutes: int, total: int) -> bool:
    return record_report(
        db,
        tenant_id=TENANT_A,
        report=SessionReport(
            "nas",
            "session",
            SERVICE,
            NOW + timedelta(minutes=minutes),
            total,
            0,
            started=NOW + timedelta(minutes=minutes),
        ),
        customer_id=None,
        now=NOW,
    )


def _used(db: Session, tenant: uuid.UUID) -> int:
    return used_between(db, tenant, SERVICE, NOW.date(), NOW.date())


def test_repeated_and_out_of_order_reports_count_once(db: Session) -> None:
    assert _take(db, 10, 300)
    assert _take(db, 5, 100)
    assert not _take(db, 10, 300)
    assert _used(db, TENANT_A) == 300
    assert _used(db, TENANT_B) == 0


def test_a_correction_is_an_entry_and_stays_in_the_day(db: Session) -> None:
    _take(db, 0, 500)
    day = db.scalar(select(UsageDay))
    with pytest.raises(Conflict):
        correct_day(
            db,
            tenant_id=TENANT_B,
            day_id=day.id,
            delta_bytes=-1,
            reason="other organisation",
            actor_ref="test",
            now=NOW,
        )
    correct_day(
        db,
        tenant_id=TENANT_A,
        day_id=day.id,
        delta_bytes=-100,
        reason="counted twice upstream",
        actor_ref="test",
        now=NOW,
    )
    _take(db, 20, 700)
    assert _used(db, TENANT_A) == 600


# Figures by hand. A session of one login: 100 at 10:00 while the first service
# held it; the login went to the second service at 10:05; 160 at 10:10 and 200
# at 10:15. The stretch 10:00-10:10 (60) began with the first, so it is the
# first's: first 100 + 60 = 160, second 200 - 160 = 40.
OTHER = uuid.uuid4()
TALKER = uuid.uuid4()


def _held(
    db: Session,
    minutes: int,
    total: int,
    holder: uuid.UUID,
    *,
    ended: bool = False,
    session: str = "moved",
) -> None:
    record_report(
        db,
        tenant_id=TENANT_A,
        report=SessionReport(
            "nas",
            session,
            holder,
            NOW + timedelta(minutes=minutes),
            total,
            0,
            began=SERVICE,
            ended=ended,
            started=NOW + timedelta(minutes=minutes),
        ),
        customer_id=None,
        now=NOW,
    )


def _of(db: Session, service: uuid.UUID) -> int:
    return used_between(db, TENANT_A, service, NOW.date(), NOW.date())


def _unread(db: Session, later: datetime, last: date | None = None) -> list[date]:
    day = last or later.date()
    return unread_days(db, TENANT_A, SERVICE, NOW.date(), day, now=later)


def _to(db: Session, later: datetime) -> int:
    return used_between(db, TENANT_A, SERVICE, NOW.date(), later.date())


def test_a_handover_inside_a_stretch(db: Session) -> None:
    _held(db, 0, 100, SERVICE)
    _held(db, 10, 160, OTHER)
    _held(db, 15, 200, OTHER)
    # the 60 across the change is nobody's
    assert (_of(db, SERVICE), _of(db, OTHER)) == (100, 40)
    day = db.scalar(select(UsageDay).where(UsageDay.service_id == OTHER))
    assert (day.unclear_bytes, day.unclear_why) == (60, "across a change of holder")


def test_a_late_report_moves_the_use_to_who_had_it(db: Session) -> None:
    """10:00 and 10:15 arrive first: the stretch of 100 across the change is
    nobody's. The 10:10 report, held by the second, arrives later: 10:10-10:15
    was held by the second throughout, so 40 is its."""
    _held(db, 0, 100, SERVICE)
    _held(db, 15, 200, OTHER)
    assert _of(db, SERVICE) == 100
    _held(db, 10, 160, OTHER)
    assert (_of(db, SERVICE), _of(db, OTHER)) == (100, 40)


def test_a_correction_stays_with_its_day_when_use_moves(db: Session) -> None:
    """100 counted, 30 taken off by hand, then the late report arrives: the
    first's day stays at 70."""
    _held(db, 0, 100, SERVICE)
    _held(db, 15, 200, OTHER)
    day = db.scalar(select(UsageDay).where(UsageDay.service_id == SERVICE))
    correct_day(
        db,
        tenant_id=TENANT_A,
        day_id=day.id,
        delta_bytes=-30,
        reason="test",
        actor_ref="test",
        now=NOW,
    )
    _held(db, 10, 160, OTHER)
    assert (_of(db, SERVICE), _of(db, OTHER)) == (70, 40)


def _server_talks(db: Session, days: int) -> None:
    """Others report from the same server twice a day: the link is up."""
    for half in range(1, days * 2 + 1):
        _held(db, half * 12 * 60, half, TALKER, session="other", ended=False)


def test_a_server_that_sent_nothing_makes_the_period_unread(db: Session) -> None:
    """A Stop, then nothing from anyone: what began and ended since is not
    known, so ten read days are not the month."""
    _held(db, 0, 100, SERVICE, ended=True)
    later = NOW + timedelta(days=3)
    assert _unread(db, later)
    assert _to(db, later) == 100


def test_a_session_taken_as_over_is_read_and_counted_as_a_stretch(
    db: Session,
) -> None:
    _held(db, 0, 100, SERVICE)
    _server_talks(db, 4)
    later = NOW + timedelta(days=4)
    assert _unread(db, later)
    assert mark_no_stop(db, tenant_id=TENANT_A, source="nas", session_ref="moved")
    assert (_unread(db, later), _to(db, later)) == ([], 100)
    assert sum(db.scalars(select(UsageDay.unread_stretches))) == 1
    # it reports again: the stretch was read after all
    _held(db, 5 * 24 * 60, 130, SERVICE)
    assert sum(db.scalars(select(UsageDay.unread_stretches))) == 0


@pytest.mark.parametrize("ended", [False, True])
def test_silence_after_a_session_is_unread_unless_it_said_stop(
    db: Session, ended: bool
) -> None:
    _held(db, 0, 100, SERVICE, ended=ended)
    _server_talks(db, 3)
    later = NOW + timedelta(days=3)
    assert bool(_unread(db, later)) is not ended
    assert _to(db, later) == 100


def test_a_hole_stays_unread_after_a_new_session_reports(db: Session) -> None:
    _held(db, 0, 100, SERVICE)
    _held(db, 3 * 24 * 60, 10, SERVICE, session="next")
    later = NOW + timedelta(days=3, hours=1)
    assert _unread(db, later)
    assert _to(db, later) == 110


def test_a_gap_inside_a_session_is_unread_while_the_server_talks(
    db: Session,
) -> None:
    """All of the three days' use lands on the last one."""
    _held(db, 0, 100, SERVICE)
    _server_talks(db, 3)
    _held(db, 3 * 24 * 60, 900, SERVICE, ended=True)
    later = NOW + timedelta(days=3, hours=1)
    assert _unread(db, later, NOW.date())
    assert _of(db, SERVICE) == 100


def test_another_customers_use_is_named(db: Session) -> None:
    mine, theirs = uuid.uuid4(), uuid.uuid4()
    record_report(
        db,
        tenant_id=TENANT_A,
        report=SessionReport("nas", "session", SERVICE, NOW, 100, 0, started=NOW),
        customer_id=mine,
        now=NOW,
    )
    day = NOW.date()
    assert others_days(db, TENANT_A, SERVICE, mine, day, day) == []
    assert others_days(db, TENANT_A, SERVICE, theirs, day, day) == [day]
    assert others_days(db, TENANT_A, SERVICE, None, day, day) == [day]


def test_days_not_read_hold_up_nothing(db: Session) -> None:
    """100 read on the 10th, then nothing from anyone: January stands at 100,
    with the days from the 10th named."""
    _held(db, 0, 100, SERVICE, ended=True)
    later = NOW + timedelta(days=40)
    first, last = date(2030, 1, 1), date(2030, 1, 31)
    assert used_between(db, TENANT_A, SERVICE, first, last) == 100
    days = unread_days(db, TENANT_A, SERVICE, first, last, now=later)
    assert (days[0], days[-1]) == (NOW.date(), last)


def test_a_stretch_across_a_months_end_counts_nobody(db: Session) -> None:
    month_end = int((datetime(2030, 2, 1, tzinfo=UTC) - NOW).total_seconds() // 60)
    _held(db, month_end - 5, 100, SERVICE)
    _held(db, month_end + 5, 110, SERVICE)
    _held(db, month_end + 10, 130, SERVICE)
    assert sorted(
        (row.day, row.total_bytes, row.unclear_bytes)
        for row in db.scalars(select(UsageDay))
    ) == [(date(2030, 1, 31), 100, 0), (date(2030, 2, 1), 20, 10)]


def test_of_two_reports_of_one_moment_the_higher_counts(db: Session) -> None:
    assert _take(db, 0, 100)
    assert _take(db, 0, 300)
    assert not _take(db, 0, 200)
    assert _used(db, TENANT_A) == 300


def test_a_report_with_an_unproven_start_counts_nobody(db: Session) -> None:
    _take(db, 0, 100)
    for minutes, total, withheld in ((5, 900, "start"), (10, 950, "")):
        record_report(
            db,
            tenant_id=TENANT_A,
            report=SessionReport(
                "nas",
                "session",
                SERVICE,
                NOW + timedelta(minutes=minutes),
                total,
                0,
                withheld=withheld,
            ),
            customer_id=None,
            now=NOW,
        )
    assert _used(db, TENANT_A) == 150


def test_what_was_on_the_counter_before_we_watched_is_not_counted(
    db: Session,
) -> None:
    """A modem online for three weeks at first sight: its 600 is of days nobody
    counted. Only the 40 that grew since is; a session begun while we watched
    counts whole."""

    def seen(name: str, minutes: int, total: int, started: datetime | None) -> None:
        record_report(
            db,
            tenant_id=TENANT_A,
            report=SessionReport(
                "nas",
                name,
                SERVICE,
                NOW + timedelta(minutes=minutes),
                total,
                0,
                ended=True,
                started=started,
            ),
            customer_id=None,
            now=NOW,
        )

    # begun before anybody counted its server: no start is said
    seen("old", 0, 600, None)
    seen("old", 10, 640, None)
    seen("new", 30, 25, NOW + timedelta(minutes=20))
    assert sum(row.total_bytes for row in db.scalars(select(UsageDay))) == 65
    later = NOW + timedelta(hours=1)
    assert _unread(db, later)
    assert _to(db, later) == 65
