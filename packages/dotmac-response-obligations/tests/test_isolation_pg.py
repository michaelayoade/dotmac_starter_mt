"""What the database itself holds: row security, uniqueness, append-only."""

from __future__ import annotations

import uuid

import pytest
from clock_support import RES, at, policy, start, target
from dotmac_kernel.cache import TenantScope
from dotmac_response_obligations import run_due
from dotmac_response_obligations.models import (
    ResponseClock,
    ResponseObservation,
    ResponsePolicy,
    ResponsePolicyStop,
    ResponseTarget,
)
from ro_support import add_tenant, tenant_session
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError


def test_rows_are_isolated_between_tenants(engines, db, scope) -> None:
    admin, app = engines
    pid = policy(db, scope, stops={"pending": True})
    target(db, scope, pid, 1)
    start(db, scope)
    run_due(db, scope=scope, now=at(2), limit=5)
    db.commit()
    other = add_tenant(admin, "other")
    for model in (ResponsePolicy, ResponsePolicyStop, ResponseTarget, ResponseClock, ResponseObservation):
        mine = tenant_session(app, scope.tenant_id)
        theirs = tenant_session(app, other)
        try:
            assert mine.scalars(select(model)).all(), model
            assert theirs.scalars(select(model)).all() == [], model
        finally:
            mine.rollback(); mine.close(); theirs.rollback(); theirs.close()
    # And a tenant cannot write a row for another tenant.
    session = tenant_session(app, other)
    try:
        with pytest.raises(DBAPIError):
            session.execute(
                text("INSERT INTO mod_sla.sla_policy_stops (id, tenant_id, policy_id, stop_code, stops) VALUES (:i, :t, :p, 'x', true)"),
                {"i": uuid.uuid4(), "t": scope.tenant_id, "p": pid},
            )
    finally:
        session.rollback(); session.close()


def test_observations_are_append_only(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    start(db, scope)
    run_due(db, scope=scope, now=at(2), limit=5)
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("UPDATE mod_sla.sla_observations SET kind = 'WARNING'"))
    db.rollback()


def test_the_database_holds_the_live_rules(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    view = start(db, scope)
    params = {"t": scope.tenant_id, "p": pid}
    insert_clock = text(
        "INSERT INTO mod_sla.sla_clocks (id, tenant_id, policy_id, subject_type, subject_reference, dedup_key, kind, "
        "status, started_at, due_at, round) VALUES (:i, :t, :p, :st, 'T-1', :d, 'RESOLUTION', :s, now(), now(), :r)"
    )

    def attempt(**kw):
        values = {"i": uuid.uuid4(), "st": "ticket", "d": str(uuid.uuid4()), "s": "RUNNING", "r": 5, **params, **kw}
        with db.begin_nested():
            db.execute(insert_clock, values)

    attempt(st="task")  # another type may share the reference
    with pytest.raises(IntegrityError):
        attempt()  # a second live clock of the same type, reference and kind
    with pytest.raises(IntegrityError):
        attempt(s="MET", r=1)  # the same round twice
    attempt(s="MET", r=2)
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(text("UPDATE mod_sla.sla_clocks SET due_at = NULL WHERE status = 'MET'"))  # met needs a due time
    with pytest.raises(IntegrityError):
        attempt(s="LOST", r=3)  # status vocabulary
    assert view.round == 1


def test_live_targets_are_unique_with_empty_counted_equal(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    base = {"t": scope.tenant_id, "p": pid}
    insert = text(
        "INSERT INTO mod_sla.sla_targets (id, tenant_id, policy_id, kind, target_seconds, match_kind, list_code, match_ref, active) "
        "VALUES (:i, :t, :p, 'RESOLUTION', 60, :m, :l, :r, :a)"
    )

    def attempt(m, l, r, a=True):
        with db.begin_nested():
            db.execute(insert, {"i": uuid.uuid4(), "m": m, "l": l, "r": r, "a": a, **base})

    with pytest.raises(IntegrityError):
        attempt("default", None, None)  # a second live default
    attempt("default", None, None, a=False)  # a retired one is history
    attempt("category", "type", "x")
    attempt("category", "other", "x")
    with pytest.raises(IntegrityError):
        attempt("category", "type", "x")
    with pytest.raises(IntegrityError):
        attempt("region", None, "x")  # match kind vocabulary
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(
                text("INSERT INTO mod_sla.sla_targets (id, tenant_id, policy_id, kind, match_kind, active) VALUES (:i, :t, :p, 'FIRST_RESPONSE', 'default', true)"),
                {"i": uuid.uuid4(), **base},
            )  # neither seconds nor no_target


def test_a_policy_row_has_the_defaults_of_a_truthful_old_row(db, scope) -> None:
    policy_id = uuid.uuid4()
    db.execute(
        text("INSERT INTO mod_sla.sla_policies (id, tenant_id, code, name, subject_type) VALUES (:i, :t, 'p', 'P', 'x')"),
        {"i": policy_id, "t": scope.tenant_id},
    )
    row = db.execute(
        text("SELECT match_order, measure_without_target, retarget_on_change, first_response_enabled, version, warning_seconds FROM mod_sla.sla_policies WHERE id = :i"),
        {"i": policy_id},
    ).one()
    assert row[0] == ["typed", "subcategory", "category", "team", "priority", "default"]
    assert row[1:] == (False, False, False, 1, None)
    assert TenantScope(scope.tenant_id) and RES
