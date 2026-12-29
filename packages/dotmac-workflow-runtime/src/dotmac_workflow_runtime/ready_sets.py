"""Ready-made sets on the Automations page: switch a step on or off, take a set
over. A switched-on step is an ordinary published rule with a mark; there is no
second engine and no second job. Off at start: nothing exists."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel.automation_port import ReadySet, ReadyStep, effects
from dotmac_kernel.permissions import UndeclaredPermissionError, active_permissions
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_workflow_runtime import automations as rules
from dotmac_workflow_runtime.automation_models import (
    AutomationRule,
    AutomationRuleVersion,
    AutomationSetActor,
)
from dotmac_workflow_runtime.ready_steps import (
    actor_rights,
    declared_sets,
    missing_modules,
    owner_name,
    rights_of,
    step_of,
)


@dataclass(frozen=True, slots=True)
class StepState:
    step: ReadyStep
    #: ``off``, ``on``, ``stopped`` or ``left out``.
    state: str
    why: str
    newer: bool
    rule: AutomationRule | None


@dataclass(frozen=True, slots=True)
class SetState:
    delivered: ReadySet
    steps: tuple[StepState, ...]
    #: Who it runs for, since when, and what its actor holds, in words.
    owner: str
    since: datetime | None
    rights: tuple[str, ...]


def _rules(db: Session, tenant_id: UUID, set_code: str) -> dict[str, AutomationRule]:
    found = db.scalars(
        select(AutomationRule).where(
            AutomationRule.tenant_id == tenant_id,
            AutomationRule.set_code == set_code,
        )
    )
    return {rule.step_code: rule for rule in found}


def _actor(db: Session, tenant_id: UUID, set_code: str) -> AutomationSetActor | None:
    return db.scalar(
        select(AutomationSetActor)
        .where(
            AutomationSetActor.tenant_id == tenant_id,
            AutomationSetActor.set_code == set_code,
        )
        .with_for_update()
    )


def _in_words(code: str) -> str:
    try:
        return active_permissions().require(code).description
    except UndeclaredPermissionError:  # its module is left out since
        return code


def _state(step: ReadyStep, rule: AutomationRule | None) -> StepState:
    newer = rule is not None and step.version > rule.step_version
    if rights_of(step) is None:
        absent = ", ".join(missing_modules(step)) or "what it works on"
        return StepState(step, "left out", f"Not in this app: {absent}.", newer, rule)
    if rule is None or not rule.enabled:
        return StepState(step, "off", "", newer, rule)
    state = "stopped" if rule.paused_reason else "on"
    return StepState(step, state, rule.paused_reason, newer, rule)


def states(db: Session, tenant_id: UUID) -> list[SetState]:
    out = []
    for code, delivered in sorted(declared_sets().items()):
        kept = _rules(db, tenant_id, code)
        actor = db.scalar(
            select(AutomationSetActor).where(
                AutomationSetActor.tenant_id == tenant_id,
                AutomationSetActor.set_code == code,
            )
        )
        on = any(rule.enabled for rule in kept.values())
        out.append(
            SetState(
                delivered,
                tuple(_state(s, kept.get(s.code)) for s in delivered.steps),
                owner_name(db, tenant_id, actor.owner_id) if actor and on else "",
                actor.since if actor and on else None,
                tuple(sorted(_in_words(c) for c in actor_rights(db, tenant_id, code)))
                if on
                else (),
            )
        )
    return out


def _input(step: ReadyStep, given: Mapping[str, str]) -> rules.RuleInput:
    values = dict(step.values)
    effect = effects().get(step.effect)
    for field in () if effect is None else effect.fields:
        if said := given.get(field.name, "").strip():
            values[field.name] = said
    days = given.get("offset_days", "").strip()
    try:
        offset = int(days) if days else step.offset_days
    except ValueError:
        raise rules.RuleError("Give a whole number.") from None
    return rules.RuleInput(
        step.label,
        step.record_kind,
        step.event,
        step.effect,
        event_value=step.event_value,
        offset_days=offset,
        conditions=[
            {"field": name, "op": op, "value": value}
            for name, op, value in step.conditions
        ],
        values=values,
        at_time=step.at_time,
        once=True,
    )


def _publish(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    rule: AutomationRule,
    step: ReadyStep,
    given: rules.RuleInput,
) -> None:
    """The delivered step, as the rule's next version, published by ``person``."""
    definition = rules._definition(given)
    number = rules.latest_version(db, tenant_id, rule.id) + 1
    rules._apply(rule, definition, number)
    rule.published_version = number
    rule.step_version = step.version
    db.flush()
    db.add(
        AutomationRuleVersion(
            id=uuid4(),
            tenant_id=tenant_id,
            rule_id=rule.id,
            version=number,
            definition=definition,
            saved_by=person,
            published_by=person,
            published_at=datetime.now(UTC),
        )
    )


def switch_on(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    set_code: str,
    step_code: str,
    given: Mapping[str, str] | None = None,
) -> AutomationRule:
    """``person`` must hold every right the step asks and manage automations."""
    step = step_of(set_code, step_code)
    if step is None:
        raise rules.RuleError("There is no such step.")
    actor = _actor(db, tenant_id, set_code)
    kept = _rules(db, tenant_id, set_code)
    rule = kept.get(step_code)
    if rule is not None:
        rules.switch(db, tenant_id, person, rule.id, on=True)
    else:
        wanted = _input(step, given or {})
        rules._allowed_to(db, tenant_id, person, wanted)
        agreed = rules.hold_step(db, tenant_id, person, step, wanted)
    if actor is None:
        actor = AutomationSetActor(
            id=uuid4(), tenant_id=tenant_id, set_code=set_code, owner_id=person
        )
        db.add(actor)
    elif not any(r.enabled for code, r in kept.items() if code != step_code):
        actor.owner_id, actor.since = person, datetime.now(UTC)
    if rule is None:
        rule = AutomationRule(
            id=uuid4(),
            tenant_id=tenant_id,
            maker_id=actor.id,
            enabled=True,
            set_code=set_code,
            step_code=step_code,
            agreed_rights=agreed,
        )
        rules._apply(rule, rules._definition(wanted), 1)
        rule.published_version = 1
        rule.step_version = step.version
        db.add(rule)
        db.flush()
        db.add(
            AutomationRuleVersion(
                id=uuid4(),
                tenant_id=tenant_id,
                rule_id=rule.id,
                version=1,
                definition=rules._definition(wanted),
                saved_by=person,
                published_by=person,
                published_at=datetime.now(UTC),
            )
        )
    db.flush()
    return rule


def switch_off(
    db: Session, tenant_id: UUID, person: UUID, set_code: str, step_code: str
) -> None:
    rule = _rules(db, tenant_id, set_code).get(step_code)
    if rule is None:
        raise rules.RuleError("This step is not on.")
    rules.switch(db, tenant_id, person, rule.id, on=False)


def take_over(db: Session, tenant_id: UUID, person: UUID, set_code: str) -> None:
    """Become the owner: every right of every step that is on is asked again,
    and a newer delivered step is taken, keeping what was filled in."""
    actor = _actor(db, tenant_id, set_code)
    running = [r for r in _rules(db, tenant_id, set_code).values() if r.enabled]
    if actor is None or not running:
        raise rules.RuleError("Nothing of this set is on.")
    for rule in running:
        step = step_of(set_code, rule.step_code)
        if step is None:
            raise rules.RuleError(f"Switch off first: {rule.name}.")
        newer = step.version > rule.step_version
        wanted = (
            _input(step, {**rule.values, "offset_days": str(rule.offset_days)})
            if newer
            else rules.input_of(
                {name: getattr(rule, name) for name in rules._DEFINITION}
            )
        )
        rules._allowed_to(db, tenant_id, person, wanted)
        rule.agreed_rights = rules.hold_step(db, tenant_id, person, step, wanted)
        if newer:
            _publish(db, tenant_id, person, rule, step, wanted)
        rule.paused_reason = ""
    actor.owner_id, actor.since = person, datetime.now(UTC)
    db.flush()


__all__ = [
    "SetState",
    "StepState",
    "states",
    "switch_off",
    "switch_on",
    "take_over",
]
