"""One session of a number is open on a server at a time: a number used again,
or by a second server, is another session, and a late or repeated report opens
nothing."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.models import Tenant
from dotmac_network_access import counting, models, settings
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.counting import (
    CountingRefused,
    counted,
    move_counting,
    periods,
)
from dotmac_network_access.models import AccessSession
from dotmac_network_access.online import stopped_elsewhere
from dotmac_network_access.service import (
    NO_STOP,
    AccessConflict,
    end_by_hand,
    end_silent,
    record_accounting,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = UUID(int=1)
NOON = datetime(2026, 3, 2, 12, tzinfo=UTC)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(settings, "same_start_seconds", lambda *a: 120)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_netaccess": None}},
    )
    Tenant.__table__.create(engine)
    for model in (
        models.AccessSession,
        models.AccountingObservation,
        models.AccessEvent,
        models.AccessCounting,
    ):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


def _report(
    db: Session,
    *,
    server: str = "192.0.2.1",
    at: datetime = NOON,
    seconds: int = 600,
    kind: str = "interim",
    source: str | None = None,
    octets: int = 10,
    unique: str | None = None,
    login: str = "home",
    reason: str | None = None,
    via: str = "one",
    fingerprint: str | None = None,
    began: datetime | None = None,
) -> None:
    said = source or str(uuid4())
    record_accounting(
        db,
        tenant_id=TENANT,
        command=RecordAccounting(
            subject_ref=login,
            nas_ref=server,
            session_ref="0001",
            event_kind=kind,
            input_octets=octets,
            output_octets=octets,
            session_seconds=seconds,
            source_ref=said,
            observed_at=at,
            fingerprint=fingerprint or said,
            connection_ref=via,
            unique_ref=unique,
            reason_code=reason,
            # the row's own start, as the connector says it
            started_at=began or at - timedelta(seconds=seconds),
        ),
    )


def _states(db: Session) -> list[tuple[str, str]]:
    return sorted(
        (row.nas_ref, row.state) for row in db.scalars(select(models.AccessSession))
    )


def test_two_servers_may_use_one_number(db: Session) -> None:
    _report(db)
    _report(db, server="192.0.2.2")
    assert _states(db) == [("192.0.2.1", "active"), ("192.0.2.2", "active")]


def test_a_start_that_moves_by_seconds_is_the_same_session(db: Session) -> None:
    _report(db)
    _report(db, at=NOON + timedelta(seconds=305), seconds=903, octets=20)
    assert len(_states(db)) == 1


def test_a_number_that_comes_back_after_closing_is_a_new_session(
    db: Session,
) -> None:
    _report(db, kind="stop")
    _report(db, at=NOON + timedelta(hours=2), seconds=60)
    assert [state for _, state in _states(db)] == ["active", "closed"]


def test_less_than_was_held_ends_the_open_one(db: Session) -> None:
    _report(db)
    _report(db, at=NOON + timedelta(hours=2), seconds=60, octets=1)
    assert [state for _, state in _states(db)] == ["active", "closed"]


def test_a_restart_of_the_server_ends_all_it_had(db: Session) -> None:
    _report(db)
    _report(db, server="192.0.2.2")
    _report(db, at=NOON + timedelta(hours=1), kind="accounting-on", seconds=0)
    assert _states(db) == [("192.0.2.1", "closed"), ("192.0.2.2", "active")]


def test_a_late_stop_opens_nothing(db: Session) -> None:
    _report(db)
    _report(db, at=NOON + timedelta(hours=2), seconds=60, octets=1)
    _report(db, at=NOON + timedelta(seconds=30), seconds=630, kind="stop")
    assert [state for _, state in _states(db)] == ["active", "closed"]


def test_a_report_said_twice_is_one(db: Session) -> None:
    _report(db, source="radacct:1")
    _report(db, source="radacct:1")
    assert len(_states(db)) == 1
    assert len(list(db.scalars(select(models.AccountingObservation)))) == 1


def test_a_report_without_a_server_is_kept_aside(db: Session) -> None:
    _report(db, server="unknown")
    _report(db, server="unknown", seconds=60)
    assert _states(db) == []
    kept = list(db.scalars(select(models.AccountingObservation)))
    assert len(kept) == 2 and all(row.session_id is None for row in kept)


def test_a_late_stop_of_an_unseen_older_session_leaves_the_running_one(
    db: Session,
) -> None:
    _report(db, unique="u2", at=NOON + timedelta(hours=2), seconds=60)
    _report(db, unique="u1", at=NOON, kind="stop")
    assert sorted(state for _, state in _states(db)) == ["active", "closed"]
    kept = db.scalars(select(models.AccountingObservation)).all()
    assert len(kept) == 2 and all(row.session_id is not None for row in kept)


def test_a_person_ends_a_silent_session_and_a_newer_report_opens_it(
    db: Session,
) -> None:
    _report(db)
    (held,) = db.scalars(select(models.AccessSession)).all()
    with pytest.raises(AccessConflict):
        end_by_hand(
            db, tenant_id=TENANT, session_id=held.id, reason=" ", actor_ref="staff"
        )
    end_by_hand(
        db, tenant_id=TENANT, session_id=held.id, reason="moved away", actor_ref="staff"
    )
    assert (held.state, held.closed_reason_code) == ("closed", NO_STOP)
    assert (held.ended_by, held.ended_why) == ("staff", "moved away")
    assert held.closed_at == held.last_seen_at
    _report(db, at=NOON + timedelta(seconds=300), seconds=900, octets=20)
    assert _states(db) == [("192.0.2.1", "active")]


def test_a_server_restart_names_no_login(db: Session) -> None:
    _report(db)
    _report(db, kind="accounting-on", login="", at=NOON + timedelta(minutes=5))
    (held,) = db.scalars(select(AccessSession)).all()
    assert held.closed_reason_code == "server-restarted"


def test_a_stop_made_by_a_restart_says_so(db: Session) -> None:
    _report(db)
    _report(db, kind="stop", reason="server-restarted", at=NOON + timedelta(minutes=5))
    (held,) = db.scalars(select(AccessSession)).all()
    assert held.closed_reason_code == "server-restarted"


def _held(db: Session) -> list[tuple[str | None, str, int]]:
    return sorted(
        (h.connection_ref, h.state, h.input_octets)
        for h in db.scalars(select(models.AccessSession))
    )


def test_each_connection_keeps_its_own_and_the_first_is_counted(db: Session):
    _report(db, unique="a")
    _report(
        db,
        at=NOON + timedelta(seconds=300),
        seconds=900,
        octets=20,
        via="two",
        unique="b",
    )
    assert _held(db) == [("one", "active", 10), ("two", "active", 20)]
    counting = db.scalars(select(models.AccessCounting)).all()
    assert [(c.connection_ref, c.chosen_by) for c in counting] == [
        ("one", "first report")
    ]


def test_a_late_report_of_the_old_server_changes_nothing(db: Session) -> None:
    _report(db)
    _report(db, at=NOON + timedelta(seconds=300), seconds=900, octets=20, via="two")
    _report(db, at=NOON + timedelta(seconds=100), seconds=700, octets=15)
    assert _held(db) == [("one", "active", 15), ("two", "active", 20)]


def test_another_login_on_the_same_number_of_another_server_is_its_own(
    db: Session,
) -> None:
    _report(db)
    _report(db, via="two", login="other")
    assert len(_states(db)) == 2


@pytest.mark.parametrize(("reporting", "ended"), [("one", 1), ("two", 0)])
def test_silence_is_judged_by_the_sessions_own_connection(
    db: Session, monkeypatch: pytest.MonkeyPatch, reporting: str, ended: int
) -> None:
    """Two sign-in connections may share an address: the other one talking says
    nothing about this one."""
    monkeypatch.setattr(settings, "over_after_days", lambda *a: 2)
    _report(db)
    later = NOON + timedelta(days=5)
    db.add(
        models.AccountingObservation(
            tenant_id=TENANT,
            subject_ref="other",
            nas_ref="192.0.2.1",
            session_ref="0002",
            event_kind="interim",
            input_octets=0,
            output_octets=0,
            session_seconds=1,
            source_ref="another report",
            observed_at=later,
            connection_ref=reporting,
            fingerprint="another report",
        )
    )
    db.flush()
    assert end_silent(db, TENANT, later) == ended


def test_the_same_session_under_another_id_is_the_running_one(db: Session) -> None:
    _report(db, unique="a", octets=300)
    _report(db, unique="b", at=NOON + timedelta(seconds=300), seconds=900, octets=400)
    held = db.scalars(select(models.AccessSession)).all()
    assert [(h.state, h.input_octets, h.unique_ref) for h in held] == [
        ("active", 400, "b")
    ]


def test_a_start_within_the_tolerance_is_the_same_session_whatever_the_id(
    db: Session,
) -> None:
    _report(db, unique="a", seconds=60, octets=300)
    _report(db, unique="b", at=NOON + timedelta(seconds=90), seconds=60)
    held = db.scalars(select(models.AccessSession)).all()
    assert [(h.state, h.input_octets, h.unique_ref) for h in held] == [
        ("active", 300, "a")
    ]


def test_the_old_row_closed_days_later_neither_closes_nor_counts(
    db: Session,
) -> None:
    _report(db, unique="a", octets=300, source="radacct:1")
    _report(db, unique="b", at=NOON + timedelta(seconds=300), seconds=900, octets=5000)
    # the old duration, so the start reads days later; the row's name is the same
    _report(
        db,
        unique="a",
        at=NOON + timedelta(days=3),
        kind="stop",
        octets=300,
        source="radacct:1",
        fingerprint="radacct:1:stop",
        began=NOON - timedelta(seconds=600),
    )
    held = db.scalars(select(models.AccessSession)).all()
    assert [(h.state, h.input_octets) for h in held] == [("active", 5000)]


@pytest.mark.parametrize("via", ["one", "two"])
def test_the_old_row_closed_after_the_session_ended_does_not_count_again(
    db: Session, via: str
) -> None:
    _report(db, unique="a", octets=300, source="radacct:1")
    (held,) = db.scalars(select(models.AccessSession)).all()
    end_by_hand(
        db, tenant_id=TENANT, session_id=held.id, reason="silent", actor_ref="staff"
    )
    later = NOON + timedelta(seconds=300)
    for kind in ("interim", "stop"):
        _report(db, unique="b", at=later, seconds=900, octets=5000, kind=kind, via=via)
    # the old duration, so the start reads days later
    _report(
        db,
        unique="a",
        at=NOON + timedelta(days=3),
        kind="stop",
        octets=300,
        source="radacct:1",
        fingerprint="radacct:1:stop",
        began=NOON - timedelta(seconds=600),
    )
    expected = [("closed", 5000)]
    if via == "two":  # its own connection's: the first one's stays as it was
        expected = [("closed", 300), ("closed", 5000)]
    assert sorted(_one_session(db)) == expected


def test_a_number_used_before_on_the_second_server_does_not_count_twice(
    db: Session,
) -> None:
    _report(db, at=NOON - timedelta(days=7), kind="stop", octets=50, via="two")
    _report(db, octets=300)
    _report(db, at=NOON + timedelta(seconds=300), seconds=900, octets=5000, via="two")
    held = db.scalars(select(models.AccessSession)).all()
    assert sorted((h.state, h.input_octets) for h in held) == [
        ("active", 300),
        ("active", 5000),
        ("closed", 50),
    ]


def _one_session(db: Session) -> list[tuple[str, int]]:
    return [(h.state, h.input_octets) for h in db.scalars(select(models.AccessSession))]


def test_both_connections_keep_their_own_of_every_report(db: Session) -> None:
    for kind, seconds, octets in (("interim", 600, 300), ("stop", 900, 5000)):
        for via in ("one", "two"):
            _report(
                db,
                unique="a",
                at=NOON + timedelta(seconds=seconds - 600),
                seconds=seconds,
                octets=octets,
                kind=kind,
                via=via,
            )
    assert _one_session(db) == [("closed", 5000), ("closed", 5000)]
    said = db.scalars(select(models.AccountingObservation)).all()
    assert len(said) == 4 and all(row.session_id is not None for row in said)


def test_the_former_servers_newer_stop_behind_does_not_count_again(
    db: Session,
) -> None:
    _report(db, octets=300)
    _report(db, at=NOON + timedelta(seconds=300), seconds=900, octets=5000, via="two")
    later = NOON + timedelta(seconds=600)
    _report(db, at=later, seconds=1200, octets=300, kind="stop")
    assert sorted(_one_session(db)) == [("active", 5000), ("closed", 300)]


def test_the_former_servers_row_with_the_same_id_does_not_count_again(
    db: Session,
) -> None:
    _report(db, unique="a", octets=300, source="radacct:1")
    _report(
        db,
        unique="a",
        at=NOON + timedelta(seconds=300),
        seconds=900,
        octets=5000,
        via="two",
    )
    # the old duration, so the start reads days later
    _report(
        db,
        unique="a",
        at=NOON + timedelta(days=3),
        kind="stop",
        octets=300,
        source="radacct:1",
        fingerprint="radacct:1:stop",
        began=NOON - timedelta(seconds=600),
    )
    assert sorted(_one_session(db)) == [("active", 5000), ("closed", 300)]


def test_a_late_stop_of_the_former_server_does_not_close_it(db: Session) -> None:
    _report(db, octets=300)
    _report(db, at=NOON + timedelta(seconds=300), seconds=900, octets=5000, via="two")
    _report(db, kind="stop", octets=300)
    assert sorted(_one_session(db)) == [("active", 5000), ("closed", 300)]


def test_a_new_session_with_the_former_id_is_not_passed_over(db: Session) -> None:
    _report(db, unique="a", octets=300, source="radacct:1")
    later = NOON + timedelta(seconds=300)
    _report(db, unique="a", at=later, seconds=900, octets=5000, via="two")
    _report(
        db,
        unique="a",
        at=NOON + timedelta(seconds=600),
        seconds=1200,
        octets=5000,
        kind="stop",
        via="two",
    )
    _report(
        db,
        unique="a",
        at=NOON + timedelta(hours=2),
        seconds=60,
        octets=10,
        source="radacct:1",
        fingerprint="radacct:1:again",
    )
    assert sorted(_one_session(db)) == [
        ("active", 10),
        ("closed", 300),
        ("closed", 5000),
    ]


def test_a_late_stop_of_the_former_server_with_equal_counters_leaves_it(
    db: Session,
) -> None:
    _report(db, octets=300)
    _report(db, at=NOON + timedelta(seconds=300), seconds=900, octets=300, via="two")
    _report(db, kind="stop", octets=300)
    assert sorted(_one_session(db)) == [("active", 300), ("closed", 300)]
    # its stop was before the other's last report: still on there
    on = db.scalars(
        select(models.AccessSession).where(
            models.AccessSession.state == "active",
            ~stopped_elsewhere(120),
        )
    ).all()
    assert [h.connection_ref for h in on] == ["two"]


def test_a_person_moves_the_counting_from_a_moment_on(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "counting_gap_minutes", lambda *a: 60)
    _report(db)
    _report(db, via="two")
    now = NOON + timedelta(hours=1)
    said = {
        "tenant_id": TENANT,
        "nas_ref": "192.0.2.1",
        "actor_ref": "staff",
        "now": now,
    }
    for refused in ("one", "three"):  # counted by it already; never reported
        with pytest.raises(CountingRefused):
            move_counting(db, connection_ref=refused, **said)
    with pytest.raises(CountingRefused):  # never back in time
        move_counting(db, connection_ref="two", at=NOON, **said)
    move_counting(db, connection_ref="two", **said)
    rows = periods(db, TENANT)["192.0.2.1"]
    for minutes, connection, expected in (
        (59, "one", "one"),
        (60, "one", None),
        (90, "two", None),
        (120, "two", "two"),
    ):
        found = counted(rows, connection, NOON + timedelta(minutes=minutes))
        assert (found and found.connection_ref) == expected
    with pytest.raises(CountingRefused):  # one move at a time
        move_counting(db, connection_ref="one", **said)


def test_a_stop_before_the_start_is_a_new_start_that_counts_nothing(
    db: Session,
) -> None:
    """The number used again on the same row, the old stop and counters left."""
    record_accounting(
        db,
        tenant_id=TENANT,
        command=RecordAccounting(
            subject_ref="home",
            nas_ref="192.0.2.1",
            session_ref="0001",
            event_kind="stop",
            input_octets=300,
            output_octets=300,
            session_seconds=600,
            source_ref="radacct:1",
            observed_at=NOON,
            fingerprint="again",
            connection_ref="one",
            started_at=NOON,
            stopped_at=NOON - timedelta(hours=1),
        ),
    )
    assert _one_session(db) == [("active", 0)]


def _use(db: Session) -> dict[str, str | None]:
    return {
        row.nas_ref: row.use_state for row in db.scalars(select(models.AccessSession))
    }


def test_two_addresses_count_the_one_kept_first_whatever_its_date(db: Session):
    for server, at in (
        ("192.0.2.2", NOON),
        ("192.0.2.1", NOON - timedelta(seconds=5)),
    ):
        began = at - timedelta(seconds=600)
        _report(db, server=server, at=at, kind="stop", octets=5000, began=began)
    assert _use(db) == {"192.0.2.2": "proven", "192.0.2.1": "never"}


def test_two_addresses_that_heard_different_reports_count_once(db: Session):
    began = NOON - timedelta(seconds=600)
    _report(db, began=began)
    _report(
        db,
        server="192.0.2.2",
        at=NOON + timedelta(seconds=300),
        seconds=900,
        octets=20,
        began=began,
    )
    assert _use(db) == {"192.0.2.1": "proven", "192.0.2.2": "never"}


@pytest.mark.parametrize(
    ("via", "second"), [("two", "never"), ("one", "proven")], ids=["two", "one"]
)
def test_two_addresses_on_two_connections_allow_for_both_clocks(
    db: Session, via: str, second: str
) -> None:
    began = NOON - timedelta(seconds=600)
    _report(db, began=began)
    later = timedelta(seconds=180)
    _report(db, server="192.0.2.2", via=via, at=NOON + later, began=began + later)
    assert _use(db) == {"192.0.2.1": "proven", "192.0.2.2": second}


def test_two_names_kept_from_before_stop_counting_twice(db: Session) -> None:
    began = NOON - timedelta(seconds=600)
    for server in ("192.0.2.1", "192.0.2.2"):
        _report(db, server=server, began=began)
    for row in db.scalars(select(models.AccessSession)):
        row.use_state = None  # as kept before the upgrade
    db.flush()
    later = NOON + timedelta(seconds=300)
    for server in ("192.0.2.2", "192.0.2.1"):
        _report(db, server=server, at=later, seconds=900, octets=20, began=began)
    # the first asked is never counted again; the other goes on
    assert _use(db) == {"192.0.2.2": "never", "192.0.2.1": None}


def test_an_upgrades_choice_counts_nothing_from_before_it() -> None:
    held = models.AccessCounting(
        connection_ref="one", from_at=NOON, chosen_by=counting.UPGRADE
    )
    assert counting.counted([held], "one", NOON - timedelta(seconds=1)) is None
    assert counting.counted([held], "one", NOON) is held
