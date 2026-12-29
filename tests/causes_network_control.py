"""The causes of the network job's steps: a device's custody, a change sent to
it, a group of changes and a move of logins. What the device, the integrator
and the connector answer is answered here."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListContext
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.role_pack import place, with_opened
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World, arranged
from dotmac_network_control import desired, kinds
from dotmac_network_control.models import (
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceRollout,
    DeviceSection,
    LoginMove,
    LoginMoveState,
    RolloutStatus,
)
from dotmac_staff_workspace.packs import standard_pack

from tests.causes_kit import Recipe

_HOLDER = "kit:service"


def _ref() -> str:
    return f"KIT-{uuid.uuid4().hex[:10]}".upper()


def _off_service(ctx: ListContext) -> DeviceAccess:
    ref = _ref()
    desired.release(
        ctx.db,
        None,
        tenant_id=ctx.tenant_id,
        device_ref=ref,
        holder=_HOLDER,
        now=ctx.now,
    )
    found = desired._by_ref(ctx.db, ctx.tenant_id, ref)
    assert found is not None
    return found


def _taken_off(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        return str(_off_service(ctx).id)


def _handed_back(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        access = _off_service(ctx)
        assert desired.hand_to(
            ctx.db,
            tenant_id=ctx.tenant_id,
            device_ref=access.device_ref,
            holder=_HOLDER,
            now=ctx.now,
        )
        return str(access.id)


def _taken_back(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        access = _off_service(ctx)
        desired.receive(
            ctx.db,
            tenant_id=ctx.tenant_id,
            device_ref=access.device_ref,
            now=ctx.now,
        )
        return str(access.id)


def _cleared(reset_done: bool) -> Callable[[World], str]:
    """Received back and confirmed by the job: its reset went through, or there
    is no way to reset it and somebody must look."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            access = _off_service(ctx)
            desired.receive(
                ctx.db,
                tenant_id=ctx.tenant_id,
                device_ref=access.device_ref,
                now=ctx.now,
            )
            if reset_done:
                # only a managed device is ever reset from here
                access.device_type, access.connection = "acs", "kit"
                access.reset_ref = "kit-reset"
                ctx.db.flush()
            device = SimpleNamespace(outcome=lambda *a: "done", read=lambda *a, **k: {})
            desired.confirm_cleared(
                lambda: nullcontext(ctx.db), device, ctx.tenant_id, access.id
            )
            ctx.db.flush()
            return str(access.id)

    return make


def _planned(
    ctx: ListContext,
    state: ChangeStatus,
    *,
    device_type: str = kinds.VACANT,
    rollout: DeviceRollout | None = None,
) -> DeviceChange:
    """A change of one part of one device, as planning leaves it."""
    access = DeviceAccess(
        tenant_id=ctx.tenant_id,
        device_ref=_ref(),
        device_type=device_type,
        connection="kit",
        custody=Custody.OK,
    )
    ctx.db.add(access)
    ctx.db.flush()
    part = DeviceSection(
        tenant_id=ctx.tenant_id,
        access_id=access.id,
        section="kit",
        writer="kit",
        wanted="{}",
        wanted_by="kit",
        wanted_at=ctx.now,
    )
    ctx.db.add(part)
    ctx.db.flush()
    steps = {
        "capability_id": "kit.write.v1",
        "operation": "set",
        "input": {},
        "refs": {},
        "marks": {},
    }
    change = DeviceChange(
        tenant_id=ctx.tenant_id,
        access_id=access.id,
        section_id=part.id,
        title="Kit",
        state=state,
        steps=json.dumps(steps),
        before_at=ctx.now,
        requested_by="kit",
        operation_ref=None if state is ChangeStatus.APPROVAL else "kit-op",
        rollout_id=None if rollout is None else rollout.id,
    )
    with arranged(DeviceChange):
        ctx.db.add(change)
        ctx.db.flush()
    return change


@contextmanager
def sending_opened(ctx: ListContext, connection: str) -> Iterator[None]:
    """Sending to ``connection`` is opened as people do it: New on what may be
    sent, then its step Send all, by the network manager. The one thing answered
    is the integrator's list of connections, for as long as the block lasts."""
    # imported here: the walks take their world from test_every_kind, which
    # reads this module
    from tests.scenarios.equipment import listed

    placed = place(standard_pack()).roles
    rights = with_opened(
        active_permissions(), placed["staff"] | placed["network_manager"]
    )
    person = uuid.uuid4()
    manager = replace(
        ctx,
        actor=SimpleNamespace(id=person),
        actor_id=str(person),
        permissions=frozenset(rights),
    )
    item = samples.resource_named("network_control.sending")
    assert item is not None, "no list of what may be sent"
    spec = item.kind.declared.spec
    with listed(connection):
        row = samples.make_record(manager, item, given={"chosen": connection})
        version = spec.version
        assert version is not None and version.read is not None
        run_action(
            manager,
            spec,
            "send_all",
            row,
            {},
            version.read(manager, row),
            key=f"kit:{uuid.uuid4().hex}",
        )
        yield


def _sent(refused: bool) -> Callable[[World], str]:
    """The job hands an approved change over; the connector takes it or not."""

    def make(world: World) -> str:
        def send(*args: Any) -> str:
            if refused:
                raise ValueError("kit")
            return "kit-op"

        with world.context(world.organisation, frozenset()) as ctx:
            change = _planned(ctx, ChangeStatus.APPROVED)
            with sending_opened(ctx, "kit"):
                desired.send(
                    ctx.db,
                    SimpleNamespace(send=send),
                    tenant_id=ctx.tenant_id,
                    change_id=change.id,
                )
            return str(change.id)

    return make


def _followed(
    ctx: ListContext, change: DeviceChange, ended: str, seen: bool = True
) -> None:
    """The job asks how a change ended; the device's answer and the look."""
    device = SimpleNamespace(outcome=lambda *a: ended, why=lambda *a: "")
    with patch.object(desired, "look", lambda *a: seen):
        desired.follow(
            lambda: nullcontext(ctx.db), device, ctx.tenant_id, change.id, ctx.now
        )
    ctx.db.flush()


def _answered(ended: str, seen: bool = True) -> Callable[[World], str]:
    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            change = _planned(ctx, ChangeStatus.WAITING)
            _followed(ctx, change, ended, seen)
            return str(change.id)

    return make


def _cancelled(world: World) -> str:
    """The device is taken off its service before the change was sent."""
    with world.context(world.organisation, frozenset()) as ctx:
        change = _planned(ctx, ChangeStatus.APPROVED)
        access = ctx.db.get(DeviceAccess, change.access_id)
        assert access is not None
        desired.release(
            ctx.db,
            None,
            tenant_id=ctx.tenant_id,
            device_ref=access.device_ref,
            holder=_HOLDER,
            now=ctx.now,
        )
        return str(change.id)


def _group_stopped(world: World) -> str:
    """The first change of a group is refused: the group stops."""
    with world.context(world.organisation, frozenset()) as ctx:
        group = DeviceRollout(
            tenant_id=ctx.tenant_id,
            name="Kit",
            section="kit",
            state=RolloutStatus.RUNNING,
            created_by="kit",
        )
        with arranged(DeviceRollout):
            ctx.db.add(group)
            ctx.db.flush()
        change = _planned(ctx, ChangeStatus.WAITING, rollout=group)
        _followed(ctx, change, "refused")
        return str(group.id)


def _arrived(state: LoginMoveState) -> Callable[[World], str]:
    """The job's run of a move with nobody left to take. Whether moving is on
    and what it waits for are the settings' and the routers' answers."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            run = LoginMove(
                tenant_id=ctx.tenant_id,
                to_connection="kit",
                state=state,
                started_by="kit",
                started_at=ctx.now,
            )
            with arranged(LoginMove):
                ctx.db.add(run)
                ctx.db.flush()
            with (
                patch.object(desired, "moves_on", lambda *a: True),
                patch.object(desired, "move_blocked", lambda *a: ""),
                patch.object(desired, "logins_elsewhere", lambda *a: []),
                patch.object(desired, "move_logins", lambda *a, **k: 0),
            ):
                desired.step_move(ctx.db, ctx.tenant_id, ctx.now)
            return str(run.id)

    return make


RECIPES: tuple[Recipe, ...] = (
    ("device_access", "taken_off", "network_run", _taken_off),
    ("device_access", "handed_back", "network_run", _handed_back),
    ("device_access", "taken_back", "network_run", _taken_back),
    ("device_access", "reset_confirmed", "network_run", _cleared(True)),
    ("device_access", "needs_a_look", "network_run", _cleared(False)),
    ("device_change", "sent", "network_run", _sent(refused=False)),
    ("device_change", "not_sent", "network_run", _sent(refused=True)),
    ("device_change", "done", "network_run", _answered("done")),
    ("device_change", "refused", "network_run", _answered("refused")),
    ("device_change", "answer_lost", "network_run", _answered("done", seen=False)),
    ("device_change", "cancelled_by_system", "network_run", _cancelled),
    ("device_rollout", "stopped_by_system", "network_run", _group_stopped),
    ("login_move", "finish_move", "arrived", _arrived(LoginMoveState.MOVING)),
    ("login_move", "finish_turn", "arrived", _arrived(LoginMoveState.TURNING_BACK)),
)
