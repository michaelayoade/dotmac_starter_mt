"""Every login taken to the new sign-in server: in groups, by the sending run,
with stop, go on and turn back. Made-up logins. Not run."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel import audit_record
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.models import Base, Tenant
from dotmac_network_control import definitions, desired, settings
from dotmac_network_control.models import (
    DEVICE_MODELS,
    DeviceAccess,
    LoginMove,
    SendPolicy,
)
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tests.unit.test_device_changes import NOW, held
from tests.unit.test_login_moves import routers, want

__all__ = ["definitions", "held"]


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_netctrl": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            *(m.__table__ for m in (*DEVICE_MODELS, SendPolicy, LoginMove)),
        ],
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _three(db, held):
    """Three logins on the old server, the new one chosen and moving on."""
    tenant = uuid4()
    routers(db, tenant, old=["192.0.2.1"], new=["192.0.2.1"])
    held[settings.LOGIN_CONNECTION.key] = "old"
    for _ in range(3):
        want(db, tenant, uuid4())
    held[settings.LOGIN_CONNECTION.key] = "new"
    held[settings.LOGIN_MOVES_ON.key] = True
    held[settings.CHANGES_PER_RUN.key] = 2
    return tenant


def _start(db, tenant):
    return desired.start_move(db, tenant, to="new", actor_ref="person-1", now=NOW)


def _on(db, connection):
    rows = db.scalars(
        select(DeviceAccess).where(DeviceAccess.device_ref.startswith("login:"))
    )
    return sum(1 for row in rows if row.connection == connection)


def test_a_group_at_each_run_until_every_login_is_there(db, held):
    tenant = _three(db, held)
    run = _start(db, tenant)
    assert desired.step_move(db, tenant, NOW) == 2
    assert (_on(db, "new"), desired.not_yet_there(db, run), run.state) == (
        2,
        1,
        "moving",
    )
    assert desired.step_move(db, tenant, NOW) == 1
    assert (_on(db, "new"), run.state, run.ended_at) == (3, "done", NOW)
    assert desired.step_move(db, tenant, NOW) == 0


def test_what_a_move_leaves_as_it_is_is_counted(db, held):
    tenant = _three(db, held)
    here, going, _ = db.scalars(
        select(DeviceAccess).where(DeviceAccess.device_ref.startswith("login:"))
    ).all()
    here.connection = "new"
    going.connection, going.moved_from = "new", "old"
    db.flush()
    assert desired.logins_staying(db, tenant, "new") == (1, 1)


def _pressed(db, monkeypatch, run, state):
    """What a declared step leaves behind; the press itself is the kernel's."""
    with monkeypatch.context() as patch:
        patch.setattr(audit_record, "_moved", lambda *a: None)
        run.state = state
        db.flush()


def test_stopped_takes_no_more_and_goes_on_when_said(db, held, monkeypatch):
    tenant = _three(db, held)
    run = _start(db, tenant)
    desired.step_move(db, tenant, NOW)
    _pressed(db, monkeypatch, run, "stopped")
    assert desired.step_move(db, tenant, NOW) == 0
    assert _on(db, "new") == 2
    _pressed(db, monkeypatch, run, "moving")
    assert desired.step_move(db, tenant, NOW) == 1
    assert run.state == "done"


def test_a_stopped_turn_back_takes_no_more_and_keeps_its_count(db, held, monkeypatch):
    tenant = _three(db, held)
    run = _start(db, tenant)
    desired.step_move(db, tenant, NOW)
    _pressed(db, monkeypatch, run, "turning_back")
    _pressed(db, monkeypatch, run, "return_stopped")
    assert desired.step_move(db, tenant, NOW) == 0
    # two were taken and have not gone back; the third never left
    assert (_on(db, "new"), desired.not_yet_there(db, run)) == (2, 2)


def test_turned_back_returns_only_what_this_move_took(db, held, monkeypatch):
    tenant = _three(db, held)
    run = _start(db, tenant)
    desired.step_move(db, tenant, NOW)
    _pressed(db, monkeypatch, run, "turning_back")
    assert desired.step_move(db, tenant, NOW) == 2
    assert (_on(db, "old"), _on(db, "new"), run.state) == (3, 0, "turned_back")
    assert desired.not_yet_there(db, run) == 0


def test_a_turn_back_says_what_it_waits_for(db, held, monkeypatch):
    tenant = _three(db, held)
    run = _start(db, tenant)
    desired.step_move(db, tenant, NOW)
    _pressed(db, monkeypatch, run, "turning_back")
    held[settings.LOGIN_MOVES_ON.key] = False
    assert "switched off" in desired.move_blocked(db, run, NOW)


def test_the_steps_a_person_and_the_job_may_take():
    said = {
        step.code: (step.from_states, step.to, step.job_only)
        for step in kind_of(LoginMove.__table__).lifecycle.actions
    }
    assert said == {
        "stop_move": (("moving",), "stopped", False),
        "resume_move": (("stopped",), "moving", False),
        "stop_return": (("turning_back",), "return_stopped", False),
        "resume_return": (("return_stopped",), "turning_back", False),
        "turn_back": (("moving", "stopped", "done"), "turning_back", False),
        "finish_move": (("moving",), "done", True),
        "finish_turn": (("turning_back",), "turned_back", True),
    }


def test_nothing_moves_while_moving_is_switched_off(db, held):
    tenant = _three(db, held)
    _start(db, tenant)
    held[settings.LOGIN_MOVES_ON.key] = False
    assert desired.step_move(db, tenant, NOW) == 0
    assert _on(db, "old") == 3


def test_one_move_at_a_time(db, held):
    tenant = _three(db, held)
    _start(db, tenant)
    with pytest.raises(desired.DeviceError, match="under way"):
        _start(db, tenant)


def test_two_presses_at_once_make_one_move(db, held, monkeypatch):
    tenant = _three(db, held)
    _start(db, tenant)
    # the second press looked before the first was written
    monkeypatch.setattr(desired, "running_move", lambda db, tenant: None)
    with pytest.raises(desired.DeviceError, match="under way"):
        _start(db, tenant)
    assert len(db.scalars(select(LoginMove)).all()) == 1


def test_the_database_holds_one_running_move(db, held):
    tenant = _three(db, held)
    _start(db, tenant)
    db.add(
        LoginMove(
            tenant_id=tenant,
            to_connection="new",
            state="moving",
            started_by="person-2",
            started_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
