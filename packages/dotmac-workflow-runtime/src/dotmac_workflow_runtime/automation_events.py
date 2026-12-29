"""Record events become waiting runs, in the same save.

Nothing of a rule is done here: a rule that fails cannot stop the save, and a
failure while noting a run is logged and dropped with its own savepoint. What
a load from a file makes or changes starts no rule (`dotmac_kernel.file_origin`).

Another module that hears the same events can't stop the save either. What it
missed is kept as a message and told again by the relay; after the last try it
is on the health page with every other message that was given up.
"""

from __future__ import annotations

import logging
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.automation_port import ScheduledRule, offer_scheduled_rules
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.doctype import kind_named, kind_of
from dotmac_kernel.file_origin import from_a_file
from dotmac_kernel.messaging.models import OutboxEvent
from sqlalchemy import event, inspect, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dotmac_workflow_runtime.automation_conditions import leaves, text_of
from dotmac_workflow_runtime.automation_models import AutomationRule, AutomationRun

#: Who else is told what happened to records: a Partner with
#: ``happened(connection, events)`` that writes rows only.
RECORD_HAPPENED: Final = "workflow_runtime.record_happened"
#: What one of them could not be told.
MISSED: Final = "workflow_runtime.telling.missed.v1"
#: On the session: the rules that led to the changes being made now.
CHAIN: Final = "automation.chain"
_REFS: Final = "automation.refs"
_NOT_A_CHANGE: Final = frozenset({"created_at", "updated_at"})
logger = logging.getLogger(__name__)


def _old_values(state: Any) -> dict[str, str]:
    """Column name to what it held before this flush; left out where unknown."""
    old = {}
    for attribute in state.mapper.column_attrs:
        history = state.attrs[attribute.key].history
        if history.deleted:
            value = history.deleted[0]
        elif not history.added and attribute.key in state.dict:
            value = state.dict[attribute.key]
        else:
            continue
        old[attribute.columns[0].name] = text_of(value)
    return old


def _happened(session: Session) -> list[tuple[Any, str, Any, set[str], Any]]:
    """(kind, tenant, record id, what happened, state) for each record in this
    flush; the state is ``None`` for a new record."""
    out: list[tuple[Any, str, Any, set[str], Any]] = []
    for row, new in [
        *((r, True) for r in session.new),
        *((r, False) for r in session.dirty),
    ]:
        table = getattr(type(row), "__table__", None)
        kind = None if table is None else kind_of(table)
        if kind is None:
            continue
        status = kind.lifecycle.column
        state: Any = inspect(row)
        changed = {
            attribute.columns[0].name
            for attribute in state.mapper.column_attrs
            # the history as it is: nothing is loaded during the flush
            if state.attrs[attribute.key].history.added
        } - _NOT_A_CHANGE
        if new:
            what = {"made"}
        elif changed:
            what = {"changed"}
        else:
            continue
        if not new and status in changed:
            to = getattr(row, status)
            what.add(f"status:{getattr(to, 'value', to)}")
        out.append((kind, row.tenant_id, row.id, what, None if new else state))
    return out


def _tell(connection: Any, happened: Any) -> None:
    """Others that hear the same events. Each in a savepoint of its own: none
    can stop the save."""
    try:
        entries = active_contributions(RECORD_HAPPENED)
    except ContributionError:
        return
    for entry in entries:
        try:
            with connection.begin_nested():
                entry.target.happened(connection, happened)  # type: ignore[attr-defined]
        except Exception:
            logger.exception("a record event was not passed on")
            _keep(connection, entry.code, happened)  # type: ignore[attr-defined]


def _keep(connection: Any, listener: str, happened: Any) -> None:
    """Written on the connection: a flush takes no new objects."""
    missed: dict[Any, list[list[Any]]] = {}
    for kind, tenant_id, record_id, what, _ in happened:
        missed.setdefault(tenant_id, []).append(
            [kind.code, str(record_id), sorted(what)]
        )
    try:
        with connection.begin_nested():
            for tenant_id, events in missed.items():
                connection.execute(
                    insert(OutboxEvent.__table__).values(
                        id=uuid4(),
                        tenant_id=tenant_id,
                        event_type=MISSED,
                        payload={"listener": listener, "events": events},
                        status="pending",
                        attempts=0,
                    )
                )
    except Exception:  # the save goes on; only the log has it then
        logger.exception("a record event that was not passed on was not kept")


def tell_again(message: Any, db: Any) -> None:
    """The relay's retry. It raises where the listener fails again."""
    found = [
        entry
        for entry in active_contributions(RECORD_HAPPENED)
        if entry.code == message.payload["listener"]  # type: ignore[attr-defined]
    ]
    events = [
        (known[0], message.tenant_id, UUID(record_id), set(what), None)
        for code, record_id, what in message.payload["events"]
        if (known := kind_named(code)) is not None
    ]
    for entry in found:
        entry.target.happened(db.connection(), events)  # type: ignore[attr-defined]


@event.listens_for(Session, "after_flush")
def _note(session: Session, *_: Any) -> None:
    happened = _happened(session)
    if not happened:
        return
    connection = session.connection()
    _tell(connection, happened)
    if from_a_file():  # a loaded record starts nothing
        return
    chain = list(session.info.get(CHAIN, ()))
    refs = session.info.setdefault(_REFS, {})
    rules = AutomationRule.__table__
    try:
        with connection.begin_nested():
            for kind, tenant_id, record_id, what, state in happened:
                found = connection.execute(
                    select(
                        rules.c.id,
                        rules.c.version,
                        rules.c.event,
                        rules.c.event_value,
                        rules.c.conditions,
                    ).where(
                        rules.c.tenant_id == tenant_id,
                        rules.c.record_kind == kind.code,
                        rules.c.enabled.is_(True),
                        rules.c.paused_reason == "",
                    )
                ).all()
                for rule in found:
                    name = rule.event
                    if name == "status":
                        name = f"status:{rule.event_value}"
                    if name not in what:
                        continue
                    ref = refs.setdefault((record_id, name), uuid4().hex)
                    asked = {
                        one["field"]
                        for one in leaves(rule.conditions)
                        if one.get("was")
                    }
                    old = {} if state is None or not asked else _old_values(state)
                    connection.execute(
                        insert(AutomationRun.__table__)
                        .values(
                            id=uuid4(),
                            tenant_id=tenant_id,
                            rule_id=rule.id,
                            rule_version=rule.version,
                            record_id=record_id,
                            event_ref=ref,
                            dedupe=ref,
                            chain=chain,
                            before_values={k: v for k, v in old.items() if k in asked},
                            status="waiting",
                            outcome="",
                        )
                        .on_conflict_do_nothing(constraint="uq_automation_runs_once")
                    )
    except Exception:  # the save goes on whatever is wrong with the rules
        logger.exception("automation: a record event was not noted")


def switched_on_schedules(db: Session, tenant_id: UUID) -> list[ScheduledRule]:
    """The rules `raise_timed` would run by the clock, by name."""
    return [
        ScheduledRule(
            rule.id,
            rule.name,
            rule.record_kind,
            not rule.conditions,
            "workflow_runtime.automations.read",
        )
        for rule in db.scalars(
            select(AutomationRule)
            .where(
                AutomationRule.tenant_id == tenant_id,
                AutomationRule.event == "schedule",
                AutomationRule.enabled.is_(True),
                AutomationRule.paused_reason == "",
            )
            .order_by(AutomationRule.name, AutomationRule.id)
        )
    ]


offer_scheduled_rules(switched_on_schedules)


def new_occurrence(session: Session) -> None:
    """What happens from here on is another event, even to the same record."""
    session.info.pop(_REFS, None)


@event.listens_for(Session, "after_commit")
@event.listens_for(Session, "after_rollback")
def _forget(session: Session) -> None:
    session.info.pop(_REFS, None)
