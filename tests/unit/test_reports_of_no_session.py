"""A kept report says which sign-in connection it came through, so a report of
no session is not counted as use (D-1602). Through the accounting writer, the
link that hands reports to usage, and usage's own count."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel.app_health import HealthContext
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_network_access import models, settings
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.health import UNMATCHED_HEALTH
from dotmac_network_access.service import (
    NO_STOP,
    end_by_hand,
    end_silent,
    kept_up_to,
    of_no_session,
    record_accounting,
)
from dotmac_services import sessions_link
from dotmac_services.models import ServiceFormerHolder
from dotmac_usage import counting, jobs
from dotmac_usage import health as usage_health
from dotmac_usage.counting import mark_no_stop, unread_days, used_between
from dotmac_usage.jobs import (
    OVERLAP,
    bind_feed,
    read_group,
    read_late,
    read_place,
)
from dotmac_usage.models import (
    TENANT_TABLES,
    UsageDay,
    UsageFeedPlace,
    metadata_table,
)
from sqlalchemy import create_engine, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

TENANT = UUID(int=1)
SERVICES = {"home": uuid4(), "other": uuid4()}
NOON = datetime(2030, 1, 10, 12, tzinfo=UTC)
MB = 1_000_000


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    import dotmac_customers.models  # noqa: F401  (the key's other table)

    monkeypatch.setattr(settings, "same_start_seconds", lambda *a: 120)
    monkeypatch.setattr(settings, "over_after_days", lambda *a: 3)
    # nothing is set: each number is its default
    monkeypatch.setattr(settings, "resolve_value", lambda *a, **k: None)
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
    # whose a login and its service are is not what is judged here
    monkeypatch.setattr(sessions_link, "_holder", lambda db, t, n, at: SERVICES[n])
    monkeypatch.setattr(sessions_link, "customer_at", lambda *a: None)
    monkeypatch.setattr(sessions_link, "resolve_value", lambda *a, **k: 30)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "mod_netaccess": None,
                "mod_usage": None,
                "mod_customers": None,
                "mod_services": None,
            }
        },
    )
    Tenant.__table__.create(engine)
    Base.metadata.tables["mod_customers.customer_accounts"].create(engine)
    for name in TENANT_TABLES:
        metadata_table(name).create(engine)
    for model in (
        models.AccessSession,
        models.AccountingObservation,
        models.AccessEvent,
        models.AccessCounting,
        models.AccessLogin,
        models.AccessLoginMove,
        ServiceFormerHolder,
    ):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


def _report(
    db: Session,
    at: datetime,
    seconds: int,
    megabytes: int,
    *,
    unique: str,
    login: str = "home",
    number: str = "0001",
    kind: str = "interim",
    via: str | None = "one",
    server: str = "192.0.2.1",
) -> None:
    said = str(uuid4())
    record_accounting(
        db,
        tenant_id=TENANT,
        command=RecordAccounting(
            subject_ref=login,
            nas_ref=server,
            session_ref=number,
            event_kind=kind,
            input_octets=megabytes * MB,
            output_octets=0,
            session_seconds=seconds,
            source_ref=said,
            observed_at=at,
            fingerprint=said,
            connection_ref=via,
            unique_ref=unique,
            # the row's own start, as the connector says it
            started_at=at - timedelta(seconds=seconds),
        ),
    )


def _other(db: Session, at: datetime, via: str | None = "one") -> None:
    """Another login of the server, using nothing: the server is talking."""
    since = int((at - NOON).total_seconds()) + 3 * 3600
    _report(db, at, since, 0, unique="o", login="other", number="0009", via=via)


def _sessions(db: Session) -> list[tuple[str | None, str, str | None, int]]:
    return sorted(
        (row.unique_ref, row.state, row.closed_reason_code, row.input_octets // MB)
        for row in db.scalars(
            select(models.AccessSession).where(
                models.AccessSession.subject_ref == "home"
            )
        )
    )


def _earlier(
    db: Session, minutes: int, megabytes: int, *, kind: str = "stop", **said: str
) -> None:
    """A report from before the running session began (60 minutes ago), of one
    that began two hours ago."""
    at = NOON - timedelta(minutes=minutes)
    _report(db, at, (120 - minutes) * 60, megabytes, unique="u1", kind=kind, **said)


def _count(db: Session, now: datetime = NOON, since: datetime | None = None) -> None:
    link = sessions_link.Sessions()
    since = since or NOON - timedelta(days=10)
    after: tuple[datetime, UUID] | None = None
    made_since = read_place(db, TENANT)
    while made_since is not None:
        _, after = read_late(
            db,
            TENANT,
            link,
            since=since,
            made_since=made_since,
            now=now,
            after=after,
            limit=2,
        )
        if after is None:
            break
    # with nothing left the place goes to the horizon: the real moment, so that
    # what is kept after this count is read by the next one
    horizon = datetime.now(UTC)
    while True:
        _, after = read_group(
            db,
            TENANT,
            link,
            since=since,
            now=now,
            after=after,
            limit=2,
            horizon=horizon,
        )
        if after is None:
            break
    for source, number in link.ended_without_stop(db, TENANT, since):
        mark_no_stop(db, tenant_id=TENANT, source=source, session_ref=number)


def _used(db: Session, last: datetime = NOON) -> int:
    return used_between(db, TENANT, SERVICES["home"], NOON.date(), last.date())


def _on_the_days(db: Session) -> list[tuple[object, int]]:
    return sorted(
        (row.day, row.total_bytes)
        for row in db.scalars(
            select(UsageDay).where(UsageDay.service_id == SERVICES["home"])
        )
    )


def _running(db: Session, via: str | None = "one") -> None:
    """The server talks, then a session begins and reports 100 and 300 MB."""
    _other(db, NOON - timedelta(hours=2), via)
    _report(db, NOON - timedelta(minutes=50), 600, 100, unique="u2", via=via)
    _report(db, NOON - timedelta(minutes=40), 1200, 300, unique="u2", via=via)


@pytest.mark.parametrize(
    "late",
    [[("stop", 45, 4000)], [("interim", 45, 1000), ("interim", 44, 1600)]],
    ids=["one-late-stop", "two-late-reports"],
)
def test_late_reports_from_after_the_newer_one_began_are_not_use(
    db: Session, late: list[tuple[str, int, int]]
) -> None:
    _running(db)
    for place, (kind, minutes, megabytes) in enumerate(late):
        at = NOON - timedelta(minutes=minutes)
        _report(db, at, 3600 + 60 * place, megabytes, unique="u1", kind=kind)
    _count(db)
    assert _on_the_days(db) == [(NOON.date(), 300 * MB)]
    assert _used(db) == 300 * MB


def test_a_late_stop_of_an_unseen_older_session_is_shown_not_counted(
    db: Session,
) -> None:
    _running(db)
    _earlier(db, 70, 4000)
    _earlier(db, 70, 4000)  # said again, under another source reference
    assert _sessions(db) == [
        ("u1", "closed", "accounting-stop", 4000),
        ("u2", "active", None, 300),
    ]
    _count(db)
    _count(db)
    assert _used(db) == 300 * MB


def test_late_reports_and_a_stop_of_an_unseen_session_count_once(db: Session) -> None:
    _running(db)
    _earlier(db, 90, 1000, kind="interim")
    assert _sessions(db)[0] == ("u1", "closed", "ended-without-stop", 1000)
    _count(db)
    _earlier(db, 80, 1600, kind="interim")
    _earlier(db, 70, 4000)
    _count(db)
    assert _sessions(db) == [
        ("u1", "closed", "accounting-stop", 4000),
        ("u2", "active", None, 300),
    ]
    assert _used(db) == 300 * MB


def test_one_kept_without_a_stop_is_not_opened_after_the_newer_ended(
    db: Session,
) -> None:
    _running(db)
    _earlier(db, 90, 1000, kind="interim")
    _report(db, NOON - timedelta(minutes=30), 1800, 450, unique="u2", kind="stop")
    _earlier(db, 80, 1600, kind="interim")
    assert [state for _, state, _, _ in _sessions(db)] == ["closed", "closed"]


def test_the_old_row_of_a_running_session_stops_without_closing_it(
    db: Session,
) -> None:
    _running(db)
    _report(db, NOON - timedelta(minutes=30), 1800, 400, unique="b")
    _report(db, NOON - timedelta(minutes=20), 2400, 300, unique="u2", kind="stop")
    _report(db, NOON - timedelta(minutes=10), 3000, 900, unique="b")
    assert _sessions(db) == [("b", "active", None, 900)]
    _count(db)
    assert _used(db) == 900 * MB


@pytest.mark.parametrize("newer_ended", [False, True])
def test_the_same_session_under_another_id_is_not_made_twice(
    db: Session, newer_ended: bool
) -> None:
    _running(db)
    _earlier(db, 70, 3000)
    if newer_ended:
        _report(db, NOON - timedelta(minutes=30), 1800, 450, unique="u2", kind="stop")
    _report(db, NOON - timedelta(minutes=70), 3000, 3000, unique="u1b", kind="stop")
    assert [unique for unique, _, _, _ in _sessions(db)] == ["u1", "u2"]
    _count(db)
    # the older one was found late: shown, never counted
    assert _used(db) == (450 if newer_ended else 300) * MB


def _taken_as_over(db: Session) -> None:
    """300 MB, counted, then ended with no stop."""
    _running(db)
    (held,) = db.scalars(
        select(models.AccessSession).where(models.AccessSession.unique_ref == "u2")
    )
    end_by_hand(
        db, tenant_id=TENANT, session_id=held.id, reason="silent", actor_ref="staff"
    )
    _count(db, NOON - timedelta(minutes=30))


@pytest.mark.parametrize(
    ("kind", "state", "why"),
    [("interim", "active", None), ("stop", "closed", "accounting-stop")],
)
def test_one_taken_as_over_that_goes_on_under_another_id_is_counted_once(
    db: Session, kind: str, state: str, why: str | None
) -> None:
    _taken_as_over(db)
    _report(db, NOON, 3600, 5000, unique="u3", kind=kind)
    _count(db)
    assert _sessions(db) == [("u3", state, why, 5000)]
    assert _used(db) == 5000 * MB


def test_a_counter_that_went_back_does_not_take_it_on(db: Session) -> None:
    _taken_as_over(db)
    # the same start: kept as a report of no session, never counted twice
    _report(db, NOON, 3600, 200, unique="u3")
    assert _sessions(db) == [("u2", "closed", NO_STOP, 300)]
    # a later start: a new session
    _report(db, NOON, 600, 200, unique="u4")
    assert _sessions(db) == [
        ("u2", "closed", NO_STOP, 300),
        ("u4", "active", None, 200),
    ]


def test_an_older_report_under_another_id_is_that_session(db: Session) -> None:
    _taken_as_over(db)
    _report(db, NOON - timedelta(minutes=45), 900, 5000, unique="u3")
    # the same start: that session, and only its highest counter is new
    assert _sessions(db) == [("u2", "closed", NO_STOP, 5000)]


def test_one_that_said_stop_and_used_more_since_was_not_over(db: Session) -> None:
    _running(db)
    _report(db, NOON - timedelta(minutes=30), 1800, 300, unique="u2", kind="stop")
    _report(db, NOON, 3600, 5000, unique="u3")
    assert _sessions(db) == [("u3", "active", None, 5000)]


def test_a_second_sign_in_server_is_not_counted(db: Session) -> None:
    _taken_as_over(db)
    _report(db, NOON, 3600, 5000, unique="v1", via="two")
    _count(db)
    assert _sessions(db) == [
        ("u2", "closed", NO_STOP, 300),
        ("v1", "active", None, 5000),
    ]
    assert _used(db) == 300 * MB


def test_an_unseen_session_of_another_login_is_its_own(db: Session) -> None:
    _running(db)
    _earlier(db, 70, 4000, login="other")
    _count(db)
    assert _used(db) == 300 * MB
    assert used_between(db, TENANT, SERVICES["other"], NOON.date(), NOON.date()) == (
        4000 * MB
    )


def test_another_connections_session_is_not_matched(db: Session) -> None:
    _report(db, NOON - timedelta(minutes=90), 1800, 1000, unique="a", via="two")
    _running(db)
    _earlier(db, 70, 4000)
    assert _sessions(db) == [
        ("a", "active", None, 1000),
        ("u1", "closed", "accounting-stop", 4000),
        ("u2", "active", None, 300),
    ]


@pytest.mark.parametrize(
    ("others_via", "state"), [("one", "closed"), ("two", "active")]
)
def test_a_silent_session_is_over_when_its_own_connection_talks(
    db: Session, others_via: str, state: str
) -> None:
    _other(db, NOON - timedelta(hours=2, minutes=30))  # "one" counts the server
    _other(db, NOON - timedelta(hours=2), others_via)
    _report(db, NOON, 600, 100, unique="u2")
    later = NOON + timedelta(days=4)
    for half_days in range(1, 9):
        _other(db, NOON + timedelta(hours=12 * half_days), others_via)
    end_silent(db, TENANT, later)
    _count(db, later)
    held = db.scalars(
        select(models.AccessSession).where(models.AccessSession.subject_ref == "home")
    ).one()
    assert held.state == state
    assert _used(db, later) == 100 * MB
    days = unread_days(
        db, TENANT, SERVICES["home"], NOON.date(), later.date(), now=later
    )
    assert bool(days) is (state != "closed")
    assert _on_the_days(db) == [(NOON.date(), 100 * MB)]


def test_a_report_kept_before_is_counted_as_it_was(db: Session) -> None:
    _running(db)
    # as it was kept before: of no session, without a connection
    at = NOON - timedelta(minutes=45)
    _report(db, at, 3600, 4000, unique="u1", kind="stop", via=None)
    _count(db)
    held = _on_the_days(db)
    _count(db)
    assert _on_the_days(db) == held == [(NOON.date(), 300 * MB)]
    assert _used(db) == 300 * MB


def test_a_session_running_over_the_update_keeps_its_name_and_total(
    db: Session,
) -> None:
    _running(db)
    for row in db.scalars(select(models.AccountingObservation)):
        row.connection_ref = None  # kept before the update
    db.flush()
    _count(db)
    _report(db, NOON - timedelta(minutes=30), 1800, 450, unique="u2")
    _count(db)
    assert _on_the_days(db) == [(NOON.date(), 450 * MB)]
    assert _used(db) == 450 * MB


def test_without_any_connection_the_count_is_as_before(db: Session) -> None:
    _running(db, via=None)
    _count(db)
    assert _used(db) == 300 * MB


def test_app_health_says_how_many_reports_belong_to_no_session(db: Session) -> None:
    now = datetime.now(UTC)
    # one session held, a late report of another one, a server starting again
    _report(db, now - timedelta(minutes=30), 600, 100, unique="u2")
    _report(db, now - timedelta(minutes=35), 3600, 4000, unique="u1", kind="stop")
    _report(db, now - timedelta(minutes=10), 0, 0, unique="", kind="accounting-on")
    lines = UNMATCHED_HEALTH.read(HealthContext(None, db, TENANT))
    assert [(line.name, line.value) for line in lines] == [
        ("Sign-in connection one", "1 reports in 7 days")
    ]


def test_the_days_app_health_counts_are_a_setting(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    _report(db, now - timedelta(days=10), 600, 100, unique="u2")
    _report(
        db, now - timedelta(days=10, minutes=5), 3600, 4000, unique="u1", kind="stop"
    )
    context = HealthContext(None, db, TENANT)
    assert UNMATCHED_HEALTH.read(context) == []
    monkeypatch.setattr(settings, "resolve_value", lambda *a, **k: 30)
    assert [line.value for line in UNMATCHED_HEALTH.read(context)] == [
        "1 reports in 30 days"
    ]


def test_the_index_holds_what_the_list_and_the_line_ask_for() -> None:
    asked = " AND ".join(
        str(part.compile()).rsplit(".", 1)[-1] for part in of_no_session()[:2]
    )
    (index,) = (
        held
        for held in models.AccountingObservation.__table__.indexes
        if held.name == "ix_netaccess_accounting_unmatched"
    )
    for dialect in ("postgresql", "sqlite"):
        assert str(index.dialect_options[dialect]["where"]) == asked
    step = import_module(
        "dotmac_network_access.migrations.versions.nac_0008_reports_of_no_session"
    )
    assert step._WHERE == asked


def test_a_session_begun_before_its_connection_counted_gives_only_what_follows(
    db: Session,
) -> None:
    db.add(
        models.AccessCounting(
            tenant_id=TENANT,
            nas_ref="192.0.2.1",
            connection_ref="one",
            from_at=NOON,
            chosen_by="upgrade",
        )
    )
    db.flush()
    _other(db, NOON - timedelta(hours=2))  # the server was heard before
    _report(db, NOON - timedelta(minutes=5), 600, 300, unique="u2", via="two")
    _report(db, NOON + timedelta(minutes=5), 1200, 5000, unique="u2")
    later = NOON + timedelta(minutes=10)
    _count(db, later)
    assert _on_the_days(db) == [(NOON.date(), 0)]


def test_a_report_read_under_a_flagged_clock_is_not_counted(db: Session) -> None:
    _running(db)
    said = str(uuid4())
    at = NOON - timedelta(minutes=30)
    record_accounting(
        db,
        tenant_id=TENANT,
        command=RecordAccounting(
            subject_ref="home",
            nas_ref="192.0.2.1",
            session_ref="0001",
            event_kind="interim",
            input_octets=5000 * MB,
            output_octets=0,
            session_seconds=1800,
            source_ref=said,
            observed_at=at,
            fingerprint=said,
            connection_ref="one",
            unique_ref="u2",
            started_at=at - timedelta(seconds=1800),
            clock_off=True,
        ),
    )
    _count(db)
    assert _used(db) == 300 * MB
    # the same session, read later with a good clock: what rose is counted
    _report(db, NOON - timedelta(minutes=20), 2400, 5100, unique="u2")
    _count(db)
    assert _used(db) == 5100 * MB


# Replays of what a real network does to one session: in each, the use is one
# party's once, or nobody's.


def test_one_session_under_two_addresses_is_used_once(db: Session) -> None:
    _running(db)
    for minutes, seconds, megabytes in ((45, 900, 200), (35, 1500, 350)):
        at = NOON - timedelta(minutes=minutes)
        _report(db, at, seconds, megabytes, unique="u2", server="192.0.2.2")
    _count(db)
    assert _used(db) == 300 * MB


def test_a_second_server_whose_clock_is_hours_ahead_adds_nothing(
    db: Session,
) -> None:
    _running(db)
    _report(db, NOON + timedelta(hours=3), 1200, 300, unique="v", via="two")
    _count(db)
    assert _used(db) == 300 * MB


def test_an_id_used_again_is_another_session(db: Session) -> None:
    _running(db)
    _report(db, NOON - timedelta(minutes=30), 1800, 400, unique="u2", kind="stop")
    _report(db, NOON - timedelta(minutes=10), 600, 50, unique="u2")
    _count(db)
    assert _used(db) == 450 * MB


def test_a_counter_that_is_reset_counts_only_above_the_highest(db: Session) -> None:
    _running(db)
    _report(db, NOON - timedelta(minutes=30), 1800, 20, unique="u2")
    _report(db, NOON - timedelta(minutes=20), 2400, 350, unique="u2")
    _count(db)
    assert _used(db) == 350 * MB


def test_a_login_given_to_another_holder_charges_nobody_across_the_change(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    moved = NOON - timedelta(minutes=45)
    monkeypatch.setattr(
        sessions_link,
        "_holder",
        lambda db, tenant, name, at: SERVICES[
            "home" if at.replace(tzinfo=UTC) < moved else "other"
        ],
    )
    _running(db)
    _report(db, NOON - timedelta(minutes=30), 1800, 360, unique="u2")
    _count(db)
    assert [
        used_between(db, TENANT, SERVICES[name], NOON.date(), NOON.date())
        for name in ("home", "other")
    ] == [100 * MB, 60 * MB]


@pytest.mark.parametrize(
    ("dated", "megabytes"), [(True, 360), (False, 0)], ids=["made later", "from before"]
)
def test_a_report_kept_before_its_login_is_read_once_it_has_one(
    db: Session, monkeypatch: pytest.MonkeyPatch, dated: bool, megabytes: int
) -> None:
    holder: list = [None]
    monkeypatch.setattr(sessions_link, "_holder", lambda *a: holder[0])
    since = datetime(2020, 1, 1, tzinfo=UTC)
    _running(db)
    _report(db, NOON - timedelta(minutes=30), 1800, 360, unique="u2")
    _count(db, since=since)
    # the place is past every report: only the late road reads them again
    place = db.scalars(select(UsageFeedPlace)).one()
    place.read_to = datetime.now(UTC)
    holder[0] = SERVICES["home"]
    login = models.AccessLogin(
        tenant_id=TENANT,
        service_ref=str(SERVICES["home"]),
        username="home",
        created_at=datetime.now(UTC) + timedelta(seconds=1),
    )
    db.add(login)
    db.flush()
    if not dated:
        login.created_at = None
        db.flush()
    _count(db, since=since)
    # begun while its connection counted: the whole counter is read
    assert _used(db) == megabytes * MB


def test_the_place_stays_behind_what_may_still_be_saved(db: Session) -> None:
    _running(db)
    before = datetime.now(UTC) - timedelta(hours=2)
    for row in db.scalars(select(models.AccountingObservation)):
        row.kept_at = before
    db.flush()
    # kept after the horizon: left for the next reading
    _report(db, NOON - timedelta(minutes=30), 1800, 450, unique="u2")
    horizon = datetime.now(UTC) - timedelta(hours=1)
    read_group(
        db,
        TENANT,
        sessions_link.Sessions(),
        since=NOON - timedelta(days=40),
        now=datetime.now(UTC),
        horizon=horizon,
    )
    kept = db.scalar(select(UsageFeedPlace.read_to))
    assert kept.replace(tzinfo=UTC) <= horizon - OVERLAP
    assert _used(db) == 300 * MB


def _say(
    db: Session,
    at: datetime,
    in_mb: int,
    out_mb: int = 0,
    *,
    withheld: str = "",
    session: str = "s",
) -> None:
    """One report as usage is handed it, of a session begun an hour before noon."""
    counting.record_report(
        db,
        tenant_id=TENANT,
        report=counting.SessionReport(
            source="192.0.2.1",
            session_ref=session,
            service_id=SERVICES["home"],
            reported_at=at,
            in_total=in_mb * MB,
            out_total=out_mb * MB,
            started=NOON - timedelta(hours=1),
            withheld=withheld,
        ),
        customer_id=None,
        now=at,
    )


def _heard(db: Session) -> None:
    """The server said something before the session of ``_say`` began."""
    _say(db, NOON - timedelta(hours=2), 0, session="earlier")


def _unclear(db: Session, last: datetime = NOON) -> int:
    return counting.unclear_between(
        db, TENANT, SERVICES["home"], NOON.date(), last.date()
    )


@pytest.mark.parametrize("proven_first", [True, False], ids=["proven", "withheld"])
def test_of_two_reports_of_one_moment_the_unproven_use_is_nobodys(
    db: Session, proven_first: bool
) -> None:
    _heard(db)
    _say(db, NOON - timedelta(minutes=30), 100)
    said = [(120, ""), (900, counting.START)]
    for megabytes, withheld in said if proven_first else reversed(said):
        _say(db, NOON, megabytes, withheld=withheld)
    assert (_used(db), _unclear(db)) == (100 * MB, 800 * MB)


def test_a_late_report_retotals_what_was_withheld_of_the_amount_sent(
    db: Session,
) -> None:
    night = datetime(2030, 1, 31, 23, 55, tzinfo=UTC)
    after = night + timedelta(minutes=10)
    _say(db, night, 0, 500)
    _say(db, after, 0, 600)
    assert _unclear(db, after) == 100 * MB
    _say(db, night + timedelta(minutes=4), 0, 560)
    assert _unclear(db, after) == 40 * MB


def test_a_first_reading_after_the_service_changed_hands_is_nobodys(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    former, new = uuid4(), uuid4()
    moved = NOON - timedelta(minutes=55)
    monkeypatch.setattr(
        sessions_link,
        "customer_at",
        lambda db, tenant, service, at: (
            former if at.replace(tzinfo=UTC) < moved else new
        ),
    )
    _other(db, NOON - timedelta(hours=2))  # the server was heard before
    _report(db, NOON - timedelta(minutes=50), 600, 8000, unique="u2")
    _count(db)
    assert (_used(db), _unclear(db)) == (0, 8000 * MB)


def test_a_report_still_being_kept_leaves_no_moment_known() -> None:
    class Waited(Exception):
        sqlstate = "55P03"

    def execute(statement: object) -> None:
        if "advisory" in str(statement):
            raise DBAPIError("lock", None, Waited())

    held = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=execute,
        begin_nested=nullcontext,
    )
    assert kept_up_to(held, tenant_id=TENANT) is None


def test_while_reports_are_being_kept_usage_counts_and_keeps_its_place(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _running(db)
    monkeypatch.setattr(sessions_link.Sessions, "kept_up_to", lambda *a: None)
    monkeypatch.setattr(jobs, "_number", lambda *a: 40_000)
    bind_feed(sessions_link.Sessions())
    try:
        outcome = jobs.count_usage(
            SimpleNamespace(transaction=lambda: nullcontext(db)),
            None,
            SimpleNamespace(tenant_id=TENANT),
        )
    finally:
        bind_feed(None)
    assert outcome.detail == "busy"
    assert db.scalar(select(UsageFeedPlace.read_to)) is None
    assert _used(db) == 300 * MB


def test_with_nothing_left_the_place_moves_to_the_horizon(db: Session) -> None:
    horizon = datetime.now(UTC) + timedelta(hours=1)
    read_group(
        db,
        TENANT,
        sessions_link.Sessions(),
        since=NOON,
        now=horizon,
        horizon=horizon,
    )
    assert read_place(db, TENANT) == horizon - OVERLAP


def test_a_service_that_was_anothers_in_between_charges_nobody(db: Session) -> None:
    _running(db)
    db.add(
        ServiceFormerHolder(
            tenant_id=TENANT,
            service_id=SERVICES["home"],
            customer_id=uuid4(),
            until=NOON - timedelta(minutes=35),
        )
    )
    db.flush()
    _report(db, NOON - timedelta(minutes=30), 1800, 360, unique="u2")
    _count(db)
    assert (_used(db), _unclear(db)) == (300 * MB, 60 * MB)


def test_the_first_month_charged_after_an_upgrade_is_the_next(db: Session) -> None:
    assert counting.upgraded_from(db, TENANT, NOON) is None
    _say(db, NOON, 0)
    assert counting.upgraded_from(db, TENANT, NOON) == date(2030, 2, 1)


def test_days_carried_without_a_report_shut_the_month_of_the_upgrade(
    db: Session,
) -> None:
    row = counting._day(db, TENANT, SERVICES["home"], date(2030, 1, 5), None)
    db.flush()
    counting.correct_day(
        db,
        tenant_id=TENANT,
        day_id=row.id,
        delta_bytes=MB,
        reason="carried",
        actor_ref="test",
        now=NOON,
    )
    assert counting.upgraded_from(db, TENANT, NOON) == date(2030, 2, 1)


def test_a_session_going_on_over_the_upgrade_is_not_counted_twice(
    db: Session,
) -> None:
    _running(db)
    _count(db)
    # as the upgrade leaves it: chosen then, nothing from before counted again
    held = db.scalars(select(models.AccessCounting)).one()
    held.chosen_by, held.from_at = "upgrade", NOON - timedelta(minutes=35)
    db.flush()
    _report(db, NOON - timedelta(minutes=30), 1800, 450, unique="u2")
    _count(db)
    assert _used(db) == 450 * MB


def test_a_report_of_a_known_start_reads_no_earlier_report(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_network_access import sessions

    _running(db)
    asked: list[object] = []
    monkeypatch.setattr(
        sessions,
        "_rows_session",
        stand_in(sessions._rows_session, lambda *a: asked.append(a) or (None, None)),
    )
    _report(db, NOON - timedelta(minutes=30), 1800, 360, unique="u2")
    assert asked == []


def test_a_reading_behind_is_asked_again_in_one_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _running(db)
    answers = [None, None, datetime.now(UTC)]
    monkeypatch.setattr(sessions_link.Sessions, "kept_up_to", lambda *a: answers.pop(0))
    monkeypatch.setattr(jobs, "_number", lambda *a: 40_000)
    bind_feed(sessions_link.Sessions())
    try:
        outcome = jobs.count_usage(
            SimpleNamespace(transaction=lambda: nullcontext(db)),
            None,
            SimpleNamespace(tenant_id=TENANT),
        )
    finally:
        bind_feed(None)
    assert (outcome.detail, answers) == (None, [])
    assert db.scalar(select(UsageFeedPlace.read_to)) is not None


@pytest.mark.parametrize(
    ("read", "state"),
    [(timedelta(hours=2), "working"), (timedelta(days=2), "not_working")],
)
def test_app_health_says_how_far_use_was_read(
    db: Session, read: timedelta, state: str
) -> None:
    db.add(UsageFeedPlace(tenant_id=TENANT, read_to=datetime.now(UTC) - read))
    db.flush()
    (line,) = usage_health.SECTION.read(SimpleNamespace(db=db, tenant_id=TENANT))
    assert line.state == state
