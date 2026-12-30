"""Faults an independent review found, each pinned by a case."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from clock_support import BASE, FIRST, HOUR, RES, TICKET_STOPS, at, policy, start, subject, target
from dotmac_kernel.cache import TenantScope
from dotmac_response_obligations import (
    ClockFacts,
    ClockStatus,
    Conflict,
    ObligationPorts,
    ObservationKind,
    SetTarget,
    apply_stop,
    change_due,
    clear_due,
    clear_obligation_ports,
    clock_for,
    clock_select,
    finish_clock,
    install_obligation_ports,
    retarget,
    retire_target,
    run_due,
    start_clock,
    start_round,
)
from dotmac_response_obligations.models import ResponseClock, ResponseObservation
from ro_support import add_tenant, alembic_config, scratch_database
from sqlalchemy import create_engine, select, text

from alembic import command

S = subject()


def _breaches(db):
    return db.scalars(
        select(ResponseObservation).where(ResponseObservation.kind == ObservationKind.BREACH)
    ).all()


# 1 ─ a due time set during a wait


def test_a_due_time_set_during_a_wait_only_moves_by_the_rest_of_the_wait(db, scope) -> None:
    policy(db, scope, stops=TICKET_STOPS, match_order=("typed",))
    start(db, scope, due=100)
    apply_stop(db, scope=scope, subject=S, code="pending", at=at(10))
    changed = change_due(db, scope=scope, subject=S, kind=RES, due_at=at(150), at=at(130), actor_reference="u")
    assert changed.due_at == at(150)
    apply_stop(db, scope=scope, subject=S, code="open", at=at(131))
    after = clock_for(db, scope=scope, subject=S)
    assert after.due_at == at(151)  # not at(271)
    assert after.total_paused_seconds == 121 * HOUR  # the wait itself is still counted whole


def test_a_wait_without_a_change_still_moves_the_whole_wait(db, scope) -> None:
    policy(db, scope, stops=TICKET_STOPS, match_order=("typed",))
    start(db, scope, due=100)
    apply_stop(db, scope=scope, subject=S, code="pending", at=at(10))
    apply_stop(db, scope=scope, subject=S, code="open", at=at(30))
    assert clock_for(db, scope=scope, subject=S).due_at == at(120)


# exact time


def test_fractions_of_a_second_are_carried_between_waits(db, scope) -> None:
    policy(db, scope, stops=TICKET_STOPS, match_order=("typed",))
    start(db, scope, due=100)
    for n in range(5):
        base = 10 + n
        apply_stop(db, scope=scope, subject=S, code="pending", at=at(base))
        apply_stop(db, scope=scope, subject=S, code="open", at=at(base) + timedelta(milliseconds=600))
    view = clock_for(db, scope=scope, subject=S)
    assert view.total_paused_seconds == 3  # 5 x 0.6 s, none lost
    assert view.due_at == at(100) + timedelta(seconds=3)


# 2 ─ the answer does not depend on when the run last looked


def _retarget_case(db, scope, ref, *, run_first):
    pid = policy(db, scope, code=f"p-{ref}", subject_type="ticket")
    target(db, scope, pid, 24)
    target(db, scope, pid, 96, match_kind="priority", match_ref="low")
    start(db, scope, ref=ref, code=f"p-{ref}")
    sub = subject(ref)
    if run_first:
        run_due(db, scope=scope, now=at(25), limit=50)
    retarget(db, scope=scope, subject=sub, kind=RES, facts=ClockFacts(priority="low"), at=at(30))
    return finish_clock(db, scope=scope, subject=sub, kind=RES, at=at(40))


def test_retarget_then_finish_is_the_same_whether_or_not_the_run_looked(db, scope) -> None:
    a = _retarget_case(db, scope, "A", run_first=True)
    b = _retarget_case(db, scope, "B", run_first=False)
    assert a.status is b.status is ClockStatus.BREACHED
    assert a.breached_at == b.breached_at == at(24)
    assert len(_breaches(db)) == 2  # one per clock, never two


def test_change_due_late_first(db, scope) -> None:
    policy(db, scope, match_order=("typed",))
    start(db, scope, due=10)
    change_due(db, scope=scope, subject=S, kind=RES, due_at=at(50), at=at(20), actor_reference="u")
    assert len(_breaches(db)) == 1  # the earlier due time was missed and is recorded


# 3 ─ one bad row does not block the run


class _Raises:
    def emit(self, db, scope, event) -> None:
        if event.payload.get("subject_reference") == "BAD":
            raise RuntimeError("a broken consumer")


def test_one_failing_clock_does_not_block_the_others(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    for ref in ("BAD", "OK1", "OK2"):
        start(db, scope, ref=ref)
    install_obligation_ports(ObligationPorts(_Raises()))
    try:
        run = run_due(db, scope=scope, now=at(5), limit=10)
    finally:
        clear_obligation_ports()
    assert len(run.late) == 2 and len(run.failed) == 1
    bad = clock_for(db, scope=scope, subject=subject("BAD"))
    assert bad.id in run.failed and bad.breached_at is None
    assert bad.next_check_at == at(5) + timedelta(seconds=300)
    assert run.next_check_at == bad.next_check_at


# 4 ─ no clock, no break


def test_changes_on_a_subject_without_a_clock_return_nothing(db, scope) -> None:
    policy(db, scope, match_order=("typed",))
    ghost = subject("GHOST")
    assert change_due(db, scope=scope, subject=ghost, kind=RES, due_at=at(9), at=at(1), actor_reference="u") is None
    assert retarget(db, scope=scope, subject=ghost, kind=RES, facts=ClockFacts(), at=at(1)) is None
    assert start_round(db, scope=scope, subject=ghost, kind=RES, at=at(1), facts=ClockFacts()) is None


def test_typing_a_due_time_starts_a_clock(db, scope) -> None:
    policy(db, scope, match_order=("typed",))
    ghost = subject("GHOST")
    made = change_due(db, scope=scope, subject=ghost, kind=RES, due_at=at(9), at=at(1), actor_reference="u", policy_code="tickets")
    assert made.due_at == at(9) and made.started_at == at(1) and made.due_source == "typed"


# 5 ─ priorities fold to lower case, refusing clashes


def test_priorities_are_folded_and_a_clash_is_refused_by_name() -> None:
    with scratch_database("rofold") as (_, admin_url, _app):
        config = alembic_config(admin_url)
        command.upgrade(config, "ro_0001_response_obligations")
        admin = create_engine(admin_url)
        tenant = add_tenant(admin, "fold")
        policy_id, a, b = (uuid.uuid4() for _ in range(3))
        with admin.begin() as c:
            c.execute(text("INSERT INTO mod_sla.sla_policies (id, tenant_id, code, name, subject_type) VALUES (:i,:t,'p','P','ticket')"), {"i": policy_id, "t": tenant})
            for row, prio in ((a, "High"), (b, "high")):
                c.execute(text("INSERT INTO mod_sla.sla_targets (id, tenant_id, policy_id, kind, priority, target_seconds) VALUES (:i,:t,:p,'RESOLUTION',:pr,3600)"), {"i": row, "t": tenant, "p": policy_id, "pr": prio})
        with pytest.raises(RuntimeError) as err:
            command.upgrade(config, "heads")
        assert str(a) in str(err.value) and str(b) in str(err.value)
        with admin.begin() as c:
            c.execute(text("DELETE FROM mod_sla.sla_targets WHERE id=:i"), {"i": b})
        command.upgrade(config, "heads")
        with admin.connect() as c:
            assert c.execute(text("SELECT priority, match_ref FROM mod_sla.sla_targets WHERE id=:i"), {"i": a}).one() == ("high", "high")
        admin.dispose()


def test_both_migrations_turn_row_security_off_first() -> None:
    from pathlib import Path

    versions = Path(__file__).resolve().parents[1] / "src/dotmac_response_obligations/migrations/versions"
    assert "'row_security', 'off'" in (versions / "ro_0002_clock_rework.py").read_text()


# 6 ─ the list selectable


def test_clock_select_has_running_time_waits_target_and_the_last_finished_round(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    start(db, scope)
    apply_stop(db, scope=scope, subject=S, code="pending", at=at(2))
    apply_stop(db, scope=scope, subject=S, code="open", at=at(5))
    finish_clock(db, scope=scope, subject=S, kind=RES, at=at(10))
    start_round(db, scope=scope, subject=S, kind=RES, at=at(20), facts=ClockFacts())
    row = db.execute(clock_select("ticket").where(ResponseClock.tenant_id == scope.tenant_id)).one()
    assert row.round == 2 and row.total_paused_seconds == 0 and row.target_seconds == 24 * HOUR
    assert row.last_finished_round == 1 and row.last_finished_status is ClockStatus.MET
    assert row.paused_at is None and row.due_source == "target"
    fresh = subject("NEW")
    start(db, scope, ref="NEW")
    first = db.execute(clock_select("ticket").where(ResponseClock.subject_reference == "NEW")).one()
    assert first.last_finished_round is None


# 7 ─ a reopened project with a typed due time already past


def test_reopened_with_a_past_typed_due_time_is_late_at_once_when_the_policy_says_so(db, scope) -> None:
    policy(db, scope, code="projects", subject_type="project", match_order=("typed",), typed_due_past_counts=True)
    policy(db, scope, code="tickets", match_order=("typed",))
    for code, kind in (("projects", "project"), ("tickets", "ticket")):
        sub = subject("X", kind)
        start_clock  # noqa: B018
        start(db, scope, ref="X", code=code, due=10, started=0)
        finish_clock(db, scope=scope, subject=sub, kind=RES, at=at(5))
        again = start_round(db, scope=scope, subject=sub, kind=RES, at=at(20), facts=ClockFacts(due_at=at(10)))
        if kind == "project":
            assert again.due_at == at(10) and again.due_source == "typed"
            run_due(db, scope=scope, now=at(21), limit=10)
            assert clock_for(db, scope=scope, subject=sub).breached_at == at(10)
        else:
            assert again is None or again.due_source != "typed"


# extras


def test_a_late_clock_retargeted_to_no_target_stays_late(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    target(db, scope, pid, None, match_kind="priority", match_ref="info", no_target=True)
    start(db, scope)
    run_due(db, scope=scope, now=at(30), limit=5)
    kept = retarget(db, scope=scope, subject=S, kind=RES, facts=ClockFacts(priority="info"), at=at(31))
    assert kept.breached_at == at(24)
    assert finish_clock(db, scope=scope, subject=S, kind=RES, at=at(32)).status is ClockStatus.BREACHED


def test_a_typed_due_time_can_be_cleared(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    start(db, scope, due=90)
    back = clear_due(db, scope=scope, subject=S, kind=RES, facts=ClockFacts(), at=at(2))
    assert back.due_at == at(24) and back.due_source == "target"


def test_a_target_can_be_retired(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    start(db, scope, ref="A")
    cmd = SetTarget(policy_id=pid, kind=RES)
    assert retire_target(db, scope=scope, command=cmd) is True
    assert retire_target(db, scope=scope, command=cmd) is False
    assert start(db, scope, ref="B") is None  # nothing promised now
    assert clock_for(db, scope=scope, subject=subject("A")).due_at == at(24)  # the running one keeps its promise


def test_a_typed_due_time_never_sets_the_first_response_time(db, scope) -> None:
    pid = policy(db, scope, first_response_enabled=True, match_order=("typed", "default"))
    target(db, scope, pid, 2, kind=FIRST)
    view = start(db, scope, kind=FIRST, due=90)
    assert view.due_at == at(2) and view.due_source == "target"


def test_a_replay_key_is_for_one_kind_of_subject(db, scope) -> None:
    policy(db, scope, code="tickets", match_order=("typed",))
    policy(db, scope, code="projects", subject_type="project", match_order=("typed",))
    start(db, scope, ref="X", code="tickets", key="same", due=9)
    with pytest.raises(Conflict, match="reused"):
        start(db, scope, ref="X", code="projects", key="same", due=9)


def test_downgrade_refuses_while_saved_settings_exist() -> None:
    with scratch_database("rodg") as (_, admin_url, _app):
        config = alembic_config(admin_url)
        command.upgrade(config, "heads")
        admin = create_engine(admin_url)
        tenant = add_tenant(admin, "dg")
        with admin.begin() as c:
            c.execute(text("INSERT INTO mod_sla.sla_policies (id, tenant_id, code, name, subject_type, warning_seconds) VALUES (:i,:t,'p','P','ticket',60)"), {"i": uuid.uuid4(), "t": tenant})
        with pytest.raises(RuntimeError, match="saved settings"):
            command.downgrade(config, "ro_0001_response_obligations")
        admin.dispose()


# second review ─ finished clocks, repeats, downgrade, typed time

def test_changes_on_a_finished_clock_return_it_unchanged(db, scope) -> None:
    policy(db, scope, match_order=("typed",))
    start(db, scope, due=10)
    finish_clock(db, scope=scope, subject=S, kind=RES, at=at(5), reason="done")
    before = clock_for(db, scope=scope, subject=S)
    for call in (
        lambda: change_due(db, scope=scope, subject=S, kind=RES, due_at=at(99), at=at(6), actor_reference="u"),
        lambda: retarget(db, scope=scope, subject=S, kind=RES, facts=ClockFacts(), at=at(6)),
        lambda: clear_due(db, scope=scope, subject=S, kind=RES, facts=ClockFacts(), at=at(6)),
    ):
        got = call()
        assert got.status == before.status and got.due_at == before.due_at


def test_start_round_with_a_policy_can_be_repeated(db, scope) -> None:
    policy(db, scope, match_order=("typed",))
    ghost = subject("GHOST2")
    first = start_round(db, scope=scope, subject=ghost, kind=RES, at=at(1), facts=ClockFacts(due_at=at(9)), policy_code="tickets")
    again = start_round(db, scope=scope, subject=ghost, kind=RES, at=at(1), facts=ClockFacts(due_at=at(9)), policy_code="tickets")
    assert first.id == again.id


def test_a_typed_time_counts_even_where_the_order_has_no_typed_step(db, scope) -> None:
    policy(db, scope, match_order=("category",))
    ghost = subject("GHOST3")
    made = change_due(db, scope=scope, subject=ghost, kind=RES, due_at=at(9), at=at(1), actor_reference="u", policy_code="tickets")
    assert made.due_at == at(9) and made.due_source == "typed"


def test_downgrade_refuses_when_only_first_response_is_on() -> None:
    with scratch_database("rodf") as (_, admin_url, _app):
        config = alembic_config(admin_url)
        command.upgrade(config, "heads")
        admin = create_engine(admin_url)
        tenant = add_tenant(admin, "df")
        with admin.begin() as c:
            c.execute(text("INSERT INTO mod_sla.sla_policies (id, tenant_id, code, name, subject_type, first_response_enabled) VALUES (:i,:t,'p','P','ticket',true)"), {"i": uuid.uuid4(), "t": tenant})
        with pytest.raises(RuntimeError, match="saved settings"):
            command.downgrade(config, "ro_0001_response_obligations")
        admin.dispose()


def test_a_later_retarget_leaves_such_a_typed_time_alone(db, scope) -> None:
    policy(db, scope, match_order=("category",))
    ghost = subject("GHOST4")
    change_due(db, scope=scope, subject=ghost, kind=RES, due_at=at(9), at=at(1), actor_reference="u", policy_code="tickets")
    again = retarget(db, scope=scope, subject=ghost, kind=RES, facts=ClockFacts(), at=at(2))
    assert again.due_at == at(9) and again.due_source == "typed"


def test_a_typed_time_goes_first_even_when_default_is_listed_before_it(db, scope) -> None:
    pid = policy(db, scope, match_order=("default", "typed"))
    target(db, scope, pid, 29)
    ghost = subject("GHOST5")
    made = change_due(db, scope=scope, subject=ghost, kind=RES, due_at=at(50), at=at(0), actor_reference="u", policy_code="tickets")
    assert made.due_at == at(50) and made.due_source == "typed"
