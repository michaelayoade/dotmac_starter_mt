"""The lists this module declares: what went wrong outside, and what is told to
an outside address."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from enum import StrEnum
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import record_kind
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import ColumnType, Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    existing,
    kind,
    kind_named,
    moment,
    none,
    removed_only,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FieldError,
    FieldErrors,
    ListContext,
)
from dotmac_kernel.models import Party
from dotmac_kernel.needs import must
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_integration import record_telling
from dotmac_integration.models import (
    TenantOutsideFault,
    TenantRecordSend,
    TenantRecordSubscription,
)
from dotmac_integration.operations import NotRepairable, replay_delivery
from dotmac_integration.outcome_told import OWNERS_TO_REPEAT, owner_repeats
from dotmac_integration.planes import checkpoints, deliveries, installations

READ = "integration.outside_fault.read"
CHANGE = "integration.outside_fault.change"
#: Held by nobody until an administrator gives it.
TELL_READ = "integration.record_subscription.read"
TELL_CHANGE = "integration.record_subscription.change"
_SHOWN = Use.LIST | Use.PAGE
_PICKED = _SHOWN | Use.FILTER


class OutsideKind(StrEnum):
    ACTION = "action"
    CALL = "call"
    READ = "read"


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"integration.outside.{code}", said)


audited(record=False, private=("installation_id", "retry_id"))(TenantOutsideFault)
existing(
    TenantOutsideFault,
    kind(
        "outside_fault",
        "What went wrong outside",
        read=READ,
        change=CHANGE,
        lifecycle=none("counted by the integrator"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reason",
        no_export="passing counts, cleared after a while",
        no_import="only the integrator counts them",
        ends=removed_only("after the days set for keeping it"),
    ),
    private=("installation_id", "retry_id"),
    connection=text("Connection", 200, uses=_PICKED | Use.SEARCH | Use.SORT),
    kind=choice("What", OutsideKind, uses=_PICKED),
    capability_id=text("For", 160, uses=_PICKED),
    reason=text("Why", 200, uses=_SHOWN | Use.SEARCH),
    times=whole("Times", uses=_SHOWN | Use.SORT),
    first_at=moment("First", uses=Use.PAGE),
    last_at=moment("Last", uses=_PICKED | Use.SORT),
    size=whole("Size of the call (bytes)", uses=Use.PAGE),
)

_CANNOT = _word("refused.again", "This one can't be tried again from here")
_OWNERS = _word("refused.owners", OWNERS_TO_REPEAT)
_GONE = _word("refused.gone", "It can no longer be tried again")


def _again(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    from dotmac_integration.tasks import queue_poll

    row = ctx.db.get(TenantOutsideFault, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or row.retry_id is None:
        raise ActionRefused(_CANNOT)
    if row.kind == OutsideKind.READ:
        held = ctx.db.get(checkpoints(ctx.tenant_id), row.retry_id)
        if held is None or held.paused_as is not None:
            raise ActionRefused(_GONE)
        queue_poll(ctx.db, tenant_id=ctx.tenant_id, checkpoint_id=held.id)
        return
    delivery = ctx.db.get(deliveries(ctx.tenant_id), row.retry_id)
    # Only one that certainly did not arrive; "may have arrived" is decided on
    # the connection's page.
    if delivery is None or delivery.state != "dead_letter":
        raise ActionRefused(_GONE)
    if owner_repeats(delivery.event_type):
        raise ActionRefused(_OWNERS)
    try:
        replay_delivery(
            ctx.db,
            delivery,
            actor_admin_id=UUID(str(ctx.actor_id)),
            reason="tried again from the list of failures",
            acknowledge_possible_duplicate=False,
        )
    except NotRepairable:
        raise ActionRefused(_GONE) from None


OUTSIDE_FAULT = resource(
    TenantOutsideFault,
    changes=False,
    actions=(
        record_kind.action(
            "again",
            _word("action.again", "Try again"),
            CHANGE,
            _again,
            confirm=_word("confirm.again", "Try again?"),
            refusals=(_CANNOT, _GONE, _OWNERS),
        ),
    ),
)


class ToldOn(StrEnum):
    MADE = "made"
    CHANGED = "changed"
    STATUS = "status"
    SCHEDULE = "schedule"


existing(
    TenantRecordSubscription,
    kind(
        "record_subscription",
        "Told to an outside address",
        read=TELL_READ,
        change=TELL_CHANGE,
        lifecycle=none("stopped and started again by hand"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="connection_name",
        plural="Told to outside addresses",
        no_export="points at connections of this installation",
        no_import="each one is made and confirmed by a person",
        must=(
            must(
                "to_state", when=(("on_event", "is", "status"),), checked_in_code=True
            ),
        ),
        ends="stopped_at",
    ),
    private=("connection_id",),
    forms=True,
    connection_name=text("Connection", 200, uses=_PICKED | Use.SORT),
    record_kind=text("Record", 120, uses=_PICKED),
    on_event=choice("When", ToldOn, uses=_PICKED | Use.CREATE),
    to_state=text("Moved to", 64, uses=_SHOWN | Use.CREATE),
    sent_fields=text("Also sent", 120, uses=Use.PAGE),
    every_hours=whole("Every (hours)", minimum=1, uses=_SHOWN | Use.CREATE),
    last_run_at=moment("Last run", uses=_SHOWN),
    failures=whole("Failures in a row", uses=_SHOWN),
    stopped_at=moment("Stopped", uses=_PICKED | Use.SORT),
    address_changed_at=moment("Address changed", uses=_PICKED),
    new_address=text("New address", 300, uses=_SHOWN),
    confirmed_at=moment("Confirmed", uses=_SHOWN),
    confirmed_by_name=text("Confirmed by", 200, uses=_SHOWN),
)

_NOT_A_CONNECTION = _word("refused.connection", "Choose a connection that is on")
_NOT_A_KIND = _word("refused.kind", "This record can't be told outside")
_NO_STATE = _word("refused.state", "Say which state it moves to")
_NOT_A_STATE = "It moves to one of: {names}"
_NOT_DECLARED = "This record does not send: {names}"
_NOT_AN_EVENT = _word("refused.event", "This record does not tell of that")
_CONFIRM_FIRST = _word("refused.confirm_first", "Confirm the new address")
_NO_HOURS = _word("refused.hours", "Every 1 to 8760 hours (a year)")
_TICK_WORDS: Final = {
    "name": _word("ask.name", "Also send the name"),
    "address": _word("ask.address", "Also send the address (town and state)"),
    "phone": _word("ask.phone", "Also send the phone number"),
    "mail": _word("ask.mail", "Also send the mail address"),
}


def _webhooks(ctx: ListContext) -> list[tuple[str, str]]:
    held = installations(ctx.tenant_id)
    return [
        (str(row.id), row.name)
        for row in ctx.db.execute(
            sa.select(held.id, held.name)
            .where(
                held.tenant_id == ctx.tenant_id,
                held.connector_key == record_telling.CONNECTOR_KEY,
                held.state == "enabled",
            )
            .order_by(held.name)
        )
    ]


def _kinds(ctx: ListContext) -> list[tuple[str, str]]:
    """Only what the person may see themselves."""
    return [
        (kind.code, kind.plural)
        for kind in record_telling.sendable_kinds()
        if ctx.can(kind.read)
    ]


def _subscribe(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    connections = dict(_webhooks(ctx))
    connection = str(values.get("to") or "")
    if connection not in connections:
        raise ActionRefused(_NOT_A_CONNECTION)
    of = str(values.get("of") or "")
    if of not in dict(_kinds(ctx)):
        raise ActionRefused(_NOT_A_KIND)
    on_event = str(values.get("on_event") or "")
    scheduled = on_event == ToldOn.SCHEDULE
    if scheduled and not record_telling.can_be_scheduled(of):
        raise ActionRefused(_NOT_AN_EVENT)
    if not scheduled and on_event not in record_telling.told_events(of):
        raise ActionRefused(_NOT_AN_EVENT)
    hours = int(values.get("every_hours") or 0) if scheduled else 0
    if scheduled and not 1 <= hours <= record_telling.MOST_HOURS:
        raise ActionRefused(_NO_HOURS)
    state = str(values.get("to_state") or "").strip()
    if on_event == ToldOn.STATUS:
        states = record_telling.states_of(kind_named(of)[0])  # type: ignore[index]
        if not state:
            raise ActionRefused(_NO_STATE)
        if state not in states:
            said = {"names": ", ".join(sorted(states))}
            raise FieldErrors({"to_state": FieldError(_NOT_A_STATE, said)})
    allowed = record_telling.told(of)
    ticked = [
        word
        for word in record_telling.TICKS
        if str(values.get(f"send_{word}") or "").lower() not in ("", "0", "false")
    ]
    if missing := [word for word in ticked if word not in allowed]:
        said = {"names": ", ".join(missing)}
        raise FieldErrors({f"send_{missing[0]}": FieldError(_NOT_DECLARED, said)})
    ctx.db.add(
        TenantRecordSubscription(
            id=record_id,
            tenant_id=ctx.tenant_id,
            connection_id=UUID(connection),
            connection_name=connections[connection],
            record_kind=of,
            on_event=on_event,
            to_state=state if on_event == ToldOn.STATUS else "",
            sent_fields=",".join(ticked),
            every_hours=hours or None,
            failures=0,
        )
    )
    ctx.db.flush()


def _set_stopped(ctx: ListContext, record_id: UUID, stopped: bool) -> None:
    row = ctx.db.get(TenantRecordSubscription, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    row.stopped_at = ctx.now if stopped else None
    if not stopped and row.on_event == ToldOn.SCHEDULE:
        # nothing from while it was stopped: the look-back ends at this moment
        look_back = resolve(ctx.db, record_telling.LOOK_BACK, tenant_id=ctx.tenant_id)
        row.last_run_at = ctx.now
        row.last_change_at = ctx.now + timedelta(minutes=look_back)
    if not stopped:
        row.failures = 0
    ctx.db.flush()


def _stop(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _set_stopped(ctx, record_id, True)


def _start(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(TenantRecordSubscription, record_id)
    if row is not None and row.address_changed_at is not None:
        raise ActionRefused(_CONFIRM_FIRST)
    _set_stopped(ctx, record_id, False)


def _confirm_address(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Somebody who may tell outside says the new address is right."""
    row = ctx.db.get(TenantRecordSubscription, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id or row.address_changed_at is None:
        raise ActionRefused(_GONE)
    person = ctx.db.get(Party, ctx.actor.id)
    # only what the change of address stopped starts again: not what a person
    # stopped, nor what stopped after failures
    stopped_by_change = row.stopped_at == row.address_changed_at
    row.not_told = record_telling.not_told_count(ctx.db, row)  # kept as a fact
    ctx.db.execute(
        sa.update(TenantRecordSend)
        .where(*record_telling.untold_of(row))
        .values(status="dropped")
    )
    row.address_changed_at = None
    row.confirmed_at = ctx.now
    row.confirmed_by_name = None if person is None else person.display_name[:200]
    if stopped_by_change:
        _set_stopped(ctx, record_id, False)
    ctx.db.flush()


def _not_told(db: Any, scope: Any, ids: Any, viewer: Any) -> Mapping[UUID, int]:
    rows = db.scalars(
        sa.select(TenantRecordSubscription).where(
            TenantRecordSubscription.tenant_id == scope.tenant_id,
            TenantRecordSubscription.id.in_(list(ids)),
        )
    )
    return {r.id: record_telling.not_told_count(db, r) for r in rows}


RECORD_SUBSCRIPTION = resource(
    TenantRecordSubscription,
    create=_subscribe,
    changes=False,
    computed=(computed("not_told", "Not told", _not_told, type=ColumnType.INTEGER),),
    ask=(
        ActionField(
            "to",
            _word("ask.connection", "Connection"),
            "select",
            required=True,
            options=_webhooks,
        ),
        ActionField(
            "of",
            _word("ask.kind", "Record"),
            "select",
            required=True,
            options=_kinds,
        ),
        *(
            ActionField(f"send_{word}", label, "checkbox")
            for word, label in _TICK_WORDS.items()
        ),
    ),
    refusals=(_NOT_A_CONNECTION, _NOT_A_KIND, _NO_STATE, _NOT_AN_EVENT, _NO_HOURS),
    actions=(
        record_kind.action(
            "stop",
            _word("action.stop", "Stop"),
            TELL_CHANGE,
            _stop,
            confirm=_word("confirm.stop", "Stop telling this address?"),
            refusals=(_GONE,),
        ),
        record_kind.action(
            "start",
            _word("action.start", "Start again"),
            TELL_CHANGE,
            _start,
            confirm=_word("confirm.start", "Tell this address again from now on?"),
            refusals=(_GONE, _CONFIRM_FIRST),
        ),
        record_kind.action(
            "confirm_address",
            _word("action.confirm_address", "Confirm the new address"),
            TELL_CHANGE,
            _confirm_address,
            confirm=_word(
                "confirm.address",
                "Tell the new address shown here from now on? What is counted as "
                "not told will not be sent.",
            ),
            applies_to=lambda record: bool(record.get("address_changed_at")),
            refusals=(_GONE,),
        ),
    ),
)

RESOURCES = (OUTSIDE_FAULT, RECORD_SUBSCRIPTION)
