"""The marker of kept facts, finished rows that cannot change, a tenant's own
removal, and a repeated import that says what differs."""

from __future__ import annotations

import dataclasses
import uuid

import pytest
from clock_support import RES, TICKET_STOPS, at, policy, start, subject, target
from dotmac_kernel.cache import TenantScope
from dotmac_response_obligations import (
    CategorySelection,
    ClockFacts,
    ClockStatus,
    Conflict,
    ImportClock,
    Period,
    clock_for,
    finish_clock,
    import_clock,
    results,
    retarget,
)
from dotmac_response_obligations.models import ResponseClock
from ro_support import add_tenant, tenant_session
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError


def _facts(team, category=None, priority="normal"):
    return ClockFacts(
        priority=priority,
        team=team,
        categories=(CategorySelection("ticket", category, None),) if category else (),
    )


def _row(db, ref):
    return db.scalar(
        select(ResponseClock)
        .where(ResponseClock.subject_reference == ref)
        .execution_options(populate_existing=True)
    )


@pytest.fixture
def pid(db, scope):
    p = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, p, 8)
    return p


def _import(db, scope, ref, **kw):
    base = {
        "id": uuid.uuid4(),
        "policy_code": "tickets",
        "subject_reference": ref,
        "kind": RES,
        "status": ClockStatus.ENDED,
        "started_at": at(0),
        "settled_at": at(1),
    }
    command = ImportClock(**{**base, **kw})
    import_clock(db, scope=scope, command=command)
    return command


# -- 1. the marker ---------------------------------------------------------------


def test_the_marker_is_set_at_the_start_and_by_each_refresh_and_the_finish(db, scope, pid):
    start(db, scope, ref="A", started=1, facts=_facts("team-1", "net"))
    assert _row(db, "A").facts_kept_at == at(1)
    retarget(db, scope=scope, subject=subject("A"), kind=RES, facts=_facts("team-2", "net"), at=at(2))
    assert _row(db, "A").facts_kept_at == at(2)
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(3),
                 facts=_facts("team-3", "net", priority="urgent"))  # fmt: skip
    row = _row(db, "A")
    assert (row.facts_kept_at, row.team_ref, row.priority) == (at(3), "team-3", "urgent")
    assert clock_for(db, scope=scope, subject=subject("A"), kind=RES).facts_kept_at == at(3)


def test_a_clock_that_had_no_team_has_the_marker_and_an_old_row_does_not(db, scope, pid):
    start(db, scope, ref="A", facts=_facts(None))
    assert _row(db, "A").team_ref is None and _row(db, "A").facts_kept_at is not None
    _import(db, scope, "I-old")
    _import(db, scope, "I-new", team_ref="team-7")
    _import(db, scope, "I-none", facts_kept_at=at(1))
    assert _row(db, "I-old").facts_kept_at is None
    assert _row(db, "I-new").facts_kept_at == at(1)
    assert _row(db, "I-none").facts_kept_at == at(1)


def test_results_tell_no_team_from_an_old_row(db, scope, pid):
    start(db, scope, ref="A", facts=_facts(None))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2), facts=_facts(None))
    _import(db, scope, "I-old")
    rows = results(db, scope=scope, period=Period(at(0), at(100)), by="team")
    assert sorted((r.group is None, r.facts_kept, r.total) for r in rows) == [
        (True, False, 1),
        (True, True, 1),
    ]


# -- 2. the trigger --------------------------------------------------------------


@pytest.mark.parametrize("column, value", [
    ("status", "BREACHED"),
    ("settled_at", "2030-01-01T00:00:00Z"),
    ("priority", "low"),
    ("facts_kept_at", "2030-01-01T00:00:00Z"),
    ("team_ref", "x"),
    ("category_ref", "x"),
    ("kind", "FIRST_RESPONSE"),
    ("subject_type", "other"),
    ("subject_reference", "B"),
    ("round", "9"),
    ("started_at", "2001-01-01T00:00:00Z"),
    ("due_at", "2030-01-01T00:00:00Z"),
    ("breached_at", "2030-01-01T00:00:00Z"),
    ("target_seconds", "7"),
    ("warning_seconds", "7"),
])  # fmt: skip
def test_a_finished_clock_refuses_these_changes_for_every_role(engines, tenant, db, scope, pid, column, value):
    admin, app = engines
    tenant_id, _ = tenant
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2), facts=_facts("team-1", "net"))
    db.commit()
    for engine in (app, admin):
        session = tenant_session(engine, tenant_id)
        try:
            with pytest.raises(DBAPIError, match="are kept"):
                kind = {
                    "settled_at": "timestamptz",
                    "facts_kept_at": "timestamptz",
                    "started_at": "timestamptz",
                    "due_at": "timestamptz",
                    "breached_at": "timestamptz",
                    "round": "integer",
                    "target_seconds": "integer",
                    "warning_seconds": "integer",
                }.get(column, "text")
                session.execute(
                    text(
                        f"UPDATE mod_sla.sla_clocks SET {column} = CAST(:v AS {kind}) "  # noqa: S608
                        "WHERE subject_reference = 'A'"
                    ),
                    {"v": value},
                )
        finally:
            session.rollback()
            session.close()


def test_a_finished_clock_cannot_be_deleted_for_any_role(engines, tenant, db, scope, pid):
    admin, app = engines
    tenant_id, _ = tenant
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2), facts=_facts("team-1", "net"))
    db.commit()
    for engine in (app, admin):
        session = tenant_session(engine, tenant_id)
        try:
            with pytest.raises(DBAPIError, match="are kept"):
                session.execute(text("DELETE FROM mod_sla.sla_clocks WHERE subject_reference = 'A'"))
        finally:
            session.rollback()
            session.close()


def test_clocks_cannot_be_truncated_by_any_role(engines, tenant, db, scope, pid):
    admin, app = engines
    tenant_id, _ = tenant
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2), facts=_facts("team-1", "net"))
    db.commit()
    with admin.begin() as c:
        names = {
            r[0]
            for r in c.execute(
                text("SELECT tgname FROM pg_trigger WHERE tgrelid = 'mod_sla.sla_clocks'::regclass")
            )
        }
    assert "sla_clocks_no_truncate" in names
    with pytest.raises(DBAPIError, match="are kept"):
        with admin.begin() as c:
            c.execute(text("TRUNCATE mod_sla.sla_clocks CASCADE"))
    session = tenant_session(admin, tenant_id)
    try:
        assert session.execute(
            text("SELECT count(*) FROM mod_sla.sla_clocks WHERE tenant_id = :t AND subject_reference = 'A'"),
            {"t": tenant_id},
        ).scalar() == 1
    finally:
        session.close()


def test_a_tenants_own_removal_still_deletes_its_finished_clocks(engines, events):
    admin, app = engines
    gone = add_tenant(admin, "gone-clocks")
    scope = TenantScope(gone)
    db = tenant_session(app, gone)
    try:
        p = policy(db, scope, stops=TICKET_STOPS)
        target(db, scope, p, 1)
        start(db, scope, ref="L", facts=_facts("team-1"))
        finish_clock(db, scope=scope, subject=subject("L"), kind=RES, at=at(2), facts=_facts("team-1"))
        db.commit()
    finally:
        db.close()
    with admin.begin() as c:
        assert c.execute(text("DELETE FROM public.tenants WHERE id = :t"), {"t": gone}).rowcount == 1
        assert c.execute(
            text("SELECT count(*) FROM mod_sla.sla_clocks WHERE tenant_id = :t"), {"t": gone}
        ).scalar() == 0


def test_a_reopening_adds_a_new_round(db, scope, pid):
    start(db, scope, ref="A", facts=_facts("team-1"))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2), facts=_facts("team-1"))
    again = start(db, scope, ref="A", started=3, key="again", facts=_facts("team-2"))
    assert again.round == 2 and again.status is ClockStatus.RUNNING


# -- 3. a tenant's own removal ---------------------------------------------------


def test_a_tenant_with_a_recorded_late_mark_can_be_removed_but_not_truncated(engines, events):
    admin, app = engines
    gone = add_tenant(admin, "gone")
    scope = TenantScope(gone)
    db = tenant_session(app, gone)
    try:
        p = policy(db, scope, stops=TICKET_STOPS)
        target(db, scope, p, 1)
        start(db, scope, ref="L", facts=_facts("team-1"))
        finish_clock(db, scope=scope, subject=subject("L"), kind=RES, at=at(9), facts=_facts("team-1"))
        late = db.execute(text("SELECT count(*) FROM mod_sla.sla_observations")).scalar()
        assert late >= 1
        db.commit()
    finally:
        db.close()
    with admin.begin() as c:
        assert c.execute(text("DELETE FROM public.tenants WHERE id = :t"), {"t": gone}).rowcount == 1
        assert c.execute(
            text("SELECT count(*) FROM mod_sla.sla_observations WHERE tenant_id = :t"), {"t": gone}
        ).scalar() == 0
    with admin.connect() as c, pytest.raises(DBAPIError, match="append-only"):
        c.execute(text("TRUNCATE mod_sla.sla_observations"))


def test_an_observation_still_cannot_be_deleted_or_changed(engines, db, scope, pid, tenant):
    admin, _ = engines
    start(db, scope, ref="A", facts=_facts("team-1"))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(20), facts=_facts("team-1"))
    db.commit()
    session = tenant_session(admin, tenant[0])
    try:
        for sql in ("DELETE FROM mod_sla.sla_observations", "UPDATE mod_sla.sla_observations SET kind = 'WARNING'"):
            with pytest.raises(DBAPIError, match="append-only"):
                session.execute(text(sql))
            session.rollback()
    finally:
        session.close()


# -- 4. a repeated import --------------------------------------------------------


def test_the_same_import_twice_is_the_same_clock(db, scope, pid):
    command = _import(db, scope, "I-1", team_ref="team-7")
    assert import_clock(db, scope=scope, command=command) == command.id


@pytest.mark.parametrize("change, named", [
    ({"settled_at": at(2)}, "settled_at"),
    ({"status": ClockStatus.CANCELLED}, "status"),
    ({"priority": "urgent"}, "priority"),
    ({"team_ref": "team-8"}, "team_ref"),
    ({"category_ref": "net"}, "category_ref"),
    ({"due_at": at(5)}, "due_at"),
])  # fmt: skip
def test_a_repeated_import_with_other_values_names_the_conflict(db, scope, pid, change, named):
    command = _import(db, scope, "I-1", team_ref="team-7")
    other = dataclasses.replace(command, **change)
    with pytest.raises(Conflict) as error:
        import_clock(db, scope=scope, command=other)
    message = str(error.value)
    assert named in message and "team-7" not in message and "team-8" not in message


def test_team_and_category_must_come_the_first_time(db, scope, pid):
    command = _import(db, scope, "I-1")
    with pytest.raises(Conflict, match="team_ref"):
        import_clock(db, scope=scope, command=dataclasses.replace(command, team_ref="team-7"))
    assert _row(db, "I-1").team_ref is None
