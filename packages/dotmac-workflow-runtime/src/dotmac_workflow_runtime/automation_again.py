"""A person tries a failed run again.

A run is one rule's one step on one record, and it is saved with its own result,
so a failed run did nothing. Trying it again makes a second run beside it; the
failed one stays as it was, and can be tried this way only once. What other rules
already did for the same event is shown and not done again. The new run is done
by the job like any other, as the rule's maker, and judged again then.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel.automation_port import effects
from dotmac_kernel.lists import STAFF
from dotmac_kernel.person_now import person_now
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_workflow_runtime import automations as rules
from dotmac_workflow_runtime.automation_conditions import met, text_of
from dotmac_workflow_runtime.automation_models import (
    AutomationRule,
    AutomationRun,
)
from dotmac_workflow_runtime.ready_steps import resources, step_of

_MARK = "retry:"


def mark_of(run_id: UUID) -> str:
    """The key of the one second try of a run."""
    return f"{_MARK}{run_id}"


@dataclass(frozen=True, slots=True)
class Again:
    """What trying a failed run again would do."""

    would: str
    record: str
    #: ``(rule, what happened)`` of what was already done for the same event.
    happened: tuple[tuple[str, str], ...]
    #: Why it can't be tried; empty when it can.
    why: str


def _run_of(
    db: Session, tenant_id: UUID, rule_id: UUID, run_id: UUID, *, lock: bool
) -> AutomationRun:
    query = select(AutomationRun).where(
        AutomationRun.tenant_id == tenant_id,
        AutomationRun.rule_id == rule_id,
        AutomationRun.id == run_id,
    )
    run = db.scalar(query.with_for_update() if lock else query)
    if run is None:
        raise rules.RuleError("There is no such run.")
    return run


def tried(db: Session, tenant_id: UUID, rule_id: UUID) -> set[str]:
    """The ids, as text, of the runs that were tried again."""
    found = db.scalars(
        select(AutomationRun.dedupe).where(
            AutomationRun.tenant_id == tenant_id,
            AutomationRun.rule_id == rule_id,
            AutomationRun.dedupe.like(f"{_MARK}%"),
        )
    )
    return {one.removeprefix(_MARK) for one in found}


def refusal_of(
    *,
    status: str,
    second_try: bool,
    put_away: bool,
    on: bool,
    stopped: bool,
    same_version: bool,
) -> str:
    """Why this run is not tried again, before anything of the record is read."""
    if status != "failed":
        return "Only a run that failed can be tried again."
    if second_try:
        return "It was already tried again."
    if put_away:
        return "This rule is put away. Bring it back first."
    if not on:
        return "Switch the rule on first."
    if stopped:
        return rules.STOPPED_OUTCOME
    if not same_version:
        return "The rule was changed since this run, so it isn't run again."
    return ""


def _happened(
    db: Session, tenant_id: UUID, run: AutomationRun, record_kind: str
) -> tuple[tuple[str, str], ...]:
    """Done runs of the same event, of rules on the same kind of record."""
    found = db.execute(
        select(AutomationRule.name, AutomationRun.outcome)
        .join(AutomationRule, AutomationRule.id == AutomationRun.rule_id)
        .where(
            AutomationRun.tenant_id == tenant_id,
            AutomationRun.event_ref == run.event_ref,
            AutomationRun.record_id == run.record_id,
            AutomationRun.status == "done",
            AutomationRule.record_kind == record_kind,
        )
        .order_by(AutomationRule.position, AutomationRule.name)
    )
    return tuple((row.name, row.outcome) for row in found)


def _stopper(
    db: Session, tenant_id: UUID, run: AutomationRun, rule: AutomationRule
) -> str:
    return (
        db.scalar(
            select(AutomationRule.name)
            .join(AutomationRun, AutomationRun.rule_id == AutomationRule.id)
            .where(
                AutomationRun.tenant_id == tenant_id,
                AutomationRun.event_ref == run.event_ref,
                AutomationRun.status == "done",
                AutomationRule.stop_others.is_(True),
                AutomationRule.position <= rule.position,
                AutomationRule.id != rule.id,
            )
            .limit(1)
        )
        or ""
    )


def _may(db: Session, tenant_id: UUID, person: UUID, rule: AutomationRule) -> None:
    """The person asking may themselves do all the rule does."""
    given = rules.input_of({name: getattr(rule, name) for name in rules._DEFINITION})
    if rule.set_code:
        rules.hold_step(db, tenant_id, person, rules._delivered(rule), given)
    else:
        rules._allowed_to(db, tenant_id, person, given)


def _judge(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    rule: AutomationRule,
    run: AutomationRun,
) -> Again:
    if not rules.holds(db, tenant_id, person, rules.MANAGE):
        raise rules.RuleError("You may not change automations.")
    item = resources().get(rule.record_kind)
    if item is None:
        raise rules.RuleError("This kind of record is not in the app.")
    kind = item.model.__kind__
    if not rules.holds(db, tenant_id, person, kind.read):
        raise rules.RuleError("You may not see these records.")
    if rules._rests(item):
        raise rules.RuleError("The module is switched off.")
    second = db.scalar(
        select(AutomationRun.id).where(
            AutomationRun.tenant_id == tenant_id,
            AutomationRun.rule_id == rule.id,
            AutomationRun.dedupe == mark_of(run.id),
        )
    )
    why = refusal_of(
        status=run.status,
        second_try=second is not None,
        put_away=rule.archived_at is not None,
        on=rule.enabled and not rule.paused_reason,
        stopped=rules.stopped(db, tenant_id),
        same_version=rule.version == run.rule_version,
    )
    now = datetime.now(UTC)
    mine = rules._context(db, tenant_id, person, item, now)
    delivered = step_of(rule.set_code, rule.step_code) if rule.set_code else None
    still = [
        {"field": name, "op": op, "value": value}
        for name, op, value in (() if delivered is None else delivered.while_)
    ]
    named = rules._fields_named([*rule.conditions, *still])
    row = rules.values_of(mine, item, [run.record_id], named).get(str(run.record_id))
    if row is None:
        # nothing of a record the person may not see is shown
        return Again("", "", (), why or "The record is not there for you.")
    makers = rules._context(db, tenant_id, rule.maker_id, item, now)
    theirs = rules.values_of(makers, item, [run.record_id], named).get(
        str(run.record_id)
    )
    if not why:
        if rules._lacks(db, makers, item, rule):
            why = rules._lost_words(rule)
        elif theirs is None:
            why = "The record is not there for the rule's maker."
        elif not met(theirs, rule.conditions, run.before):
            why = "The conditions are not met any more."
        elif not met(theirs, still, {}):
            why = "It no longer holds."
        elif stopper := _stopper(db, tenant_id, run, rule):
            why = f"Stopped by the rule {stopper}."
    if rule.effect.startswith("action:"):
        step = rule.effect.removeprefix("action:")
        would = next(
            (str(a.label) for a in kind.lifecycle.actions if a.code == step), step
        )
    else:
        effect = effects().get(rule.effect)
        would = rule.effect if effect is None else str(effect.label)
    return Again(
        would,
        text_of(row.get(kind.title)),
        _happened(db, tenant_id, run, rule.record_kind),
        why,
    )


def preview(
    db: Session, tenant_id: UUID, person: UUID, rule_id: UUID, run_id: UUID
) -> Again:
    """What trying this run again would do. Nothing is written."""
    rule = rules.rule_of(db, tenant_id, rule_id)
    run = _run_of(db, tenant_id, rule.id, run_id, lock=False)
    return _judge(db, tenant_id, person, rule, run)


def try_again(
    db: Session, tenant_id: UUID, person: UUID, rule_id: UUID, run_id: UUID
) -> AutomationRun:
    """Put a second try of a failed run in line for the job."""
    rule = rules.rule_of(db, tenant_id, rule_id, lock=True)
    run = _run_of(db, tenant_id, rule.id, run_id, lock=True)
    found = _judge(db, tenant_id, person, rule, run)
    if found.why:
        raise rules.RuleError(found.why)
    _may(db, tenant_id, person, rule)
    actor = person_now(db, tenant_id, person, STAFF)
    if actor is None:
        raise rules.RuleError("You may not change automations.")
    again = AutomationRun(
        id=uuid4(),
        tenant_id=tenant_id,
        rule_id=rule.id,
        rule_version=rule.version,
        record_id=run.record_id,
        event_ref=run.event_ref,
        dedupe=mark_of(run.id),
        chain=list(run.chain),
        before=dict(run.before),
        asked_by=person,
    )
    db.add(again)
    db.flush()
    return again


__all__ = ["Again", "mark_of", "preview", "refusal_of", "tried", "try_again"]
