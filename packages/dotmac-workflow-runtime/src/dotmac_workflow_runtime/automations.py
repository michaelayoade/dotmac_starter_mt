"""Rules: what may be chosen, saving one, trying it, and doing what is due.

A rule acts as the person who saved it last, and every right is that person's as
it stands at the moment of the run. It carries out a record's action only when
the definition says ``by_rule``, or an offered effect. It never reverses, books,
sets a field, or does what only a person does.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import (
    CHANGED_ACTION,
    CREATED_ACTION,
    acting_for,
    record_type,
)
from dotmac_kernel.automation_port import (
    About,
    Effect,
    ReadyStep,
    effects,
    may_a_rule,
)
from dotmac_kernel.command_guard import RuleWriteRefused, by_rule, refused_words
from dotmac_kernel.commands import Key
from dotmac_kernel.datasets import Use
from dotmac_kernel.deps import authorized_codes
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype import Action, field_of
from dotmac_kernel.doctype_resource import Resource
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import STAFF, FieldErrors, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.module_choice import left_behind, switched_off
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.person_now import SERVICE_REF, own_sign_in, person_now
from dotmac_kernel.record_actions import _found, carry_out, moves_value
from dotmac_kernel.records import installed_record_reads
from dotmac_kernel.settings_models import DomainSetting, SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from sqlalchemy import String, cast, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from dotmac_workflow_runtime.automation_conditions import (
    OPERATORS,
    leaves,
    met,
    text_of,
)
from dotmac_workflow_runtime.automation_events import CHAIN, new_occurrence
from dotmac_workflow_runtime.automation_models import (
    EVENTS,
    AutomationRule,
    AutomationRuleVersion,
    AutomationRun,
    AutomationSetActor,
)
from dotmac_workflow_runtime.ready_steps import (
    linked_kinds,
    resources,
    rights_of,
    step_of,
)

logger = logging.getLogger(__name__)

MANAGE: Final = "workflow_runtime.automations.manage"
STOP: Final = "workflow.automations.stop"
READ: Final = "workflow_runtime.automations.read"
PERIODS: Final = ("hour", "day", "week")
STOPPED_OUTCOME: Final = "All rules are stopped."
_TIME: Final = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
DOMAIN: Final = SettingDomain("workflow")
RECORD_LIMIT: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="records_per_run",
    value_type=SettingValueType("integer"),
    default=100,
    min_value=1,
    max_value=5000,
    label="Most records a timed rule acts on",
    description="Above it the rule pauses and nothing of it is done.",
)
CHAIN_LIMIT: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="chain_depth",
    value_type=SettingValueType("integer"),
    default=5,
    min_value=1,
    max_value=20,
    label="Rules that may follow one another",
    description="How many rules may set off the next one.",
)
ALL_STOPPED: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="rules_stopped",
    value_type=SettingValueType.boolean,
    default=False,
    label="Stop all rules",
    description="Nothing a rule would do is done while this is on.",
)
TRIES: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="tries",
    value_type=SettingValueType("integer"),
    default=5,
    min_value=1,
    max_value=20,
    label="Tries of a run that fails",
    description="A refusal in words is never tried again.",
)
RETRY_MINUTES: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="retry_minutes",
    value_type=SettingValueType("integer"),
    default=5,
    min_value=1,
    max_value=1440,
    label="Minutes before the second try",
    description="Each further pause is twice the one before.",
)
WAIT_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="wait_days",
    value_type=SettingValueType("integer"),
    default=2,
    min_value=1,
    max_value=60,
    label="Days a run may wait before it is too late",
    description="After that nothing of it is done.",
)
register_specs(
    [RECORD_LIMIT, CHAIN_LIMIT, ALL_STOPPED, TRIES, RETRY_MINUTES, WAIT_DAYS]
)


def pause_after(tries: int, first_minutes: int) -> timedelta:
    """The pause after the ``tries``-th failed try."""
    return timedelta(minutes=first_minutes * 2 ** (tries - 1))


class RuleError(DomainError):
    """A rule that can't be saved or run, in words for the person."""

    def __init__(self, message: str) -> None:
        super().__init__(message, refusal="rule_refused")


@dataclass(frozen=True, slots=True)
class RuleInput:
    name: str
    record_kind: str
    event: str
    effect: str
    event_value: str = ""
    offset_days: int = 0
    conditions: Sequence[Mapping[str, Any]] = ()
    values: Mapping[str, str] | None = None
    position: int = 100
    stop_others: bool = False
    at_time: str = ""
    once: bool = False


@dataclass(frozen=True, slots=True)
class Trial:
    total: int
    titles: tuple[str, ...]
    would: str


# ── what may be chosen ──────────────────────────────────────────────────────


def held_of(
    db: Session, tenant_id: UUID, person: UUID, codes: Iterable[str]
) -> frozenset[str]:
    """``holds`` asked of many rights, the person's read once."""
    who = person_now(db, tenant_id, person, STAFF)
    tenant = db.get(Tenant, tenant_id)
    if who is None or tenant is None:
        return frozenset()
    declared = active_permissions()
    known = [code for code in codes if declared.is_declared(code)]
    return authorized_codes(db, tenant=tenant, party=who, codes=known)


def holds(db: Session, tenant_id: UUID, person: UUID, code: str) -> bool:
    """The kernel's one decision, for a person who is still there."""
    return code in held_of(db, tenant_id, person, (code,))


def _context(
    db: Session, tenant_id: UUID, person: UUID, item: Resource, now: datetime
) -> ListContext:
    """This person's rights over ``item``, the effects' and the read of each
    installed record kind: nothing they don't hold."""
    codes = {item.model.__kind__.read}
    codes.update(c.permission for c in item.data.columns if c.permission)
    codes.update(a.right for a in item.model.__kind__.lifecycle.actions)
    codes.update(e.right for e in effects().values())
    # a box that names a record asks that kind's read; held only if the person's
    codes.update(installed_record_reads())
    for other in linked_kinds(item).values():
        codes.add(other.model.__kind__.read)
        codes.update(c.permission for c in other.data.columns if c.permission)
    # a set's actor is no party; what it may is what it was derived to hold
    actor: Any = None if own_sign_in() else db.get(Party, person)
    if actor is None:
        actor = person_now(db, tenant_id, person, STAFF)
    if str(getattr(actor, "session_ref", "") or "").startswith(SERVICE_REF):
        codes.update(actor.permissions)
    return ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=actor,
        actor_id=str(person),
        now=now,
        permissions=held_of(db, tenant_id, person, codes),
        audience=STAFF,
    )


def fields_offered(ctx: ListContext, item: Resource) -> dict[str, str]:
    """Field name to label: what a condition may test, for this person. A linked
    record's fields are ``link.field``, one step only."""
    out = _own_offered(ctx, item)
    for name, other in linked_kinds(item).items():
        if name in out and ctx.can(other.model.__kind__.read):
            for sub_name, label in _own_offered(ctx, other).items():
                out[f"{name}.{sub_name}"] = f"{out[name]}: {label}"
    return out


def _own_offered(ctx: ListContext, item: Resource) -> dict[str, str]:
    return {
        c.name: c.label or c.name
        for c in item.data.columns
        if not c.private
        and (not c.permission or ctx.can(c.permission))
        and item.data.allows(c.name, Use.LIST)
    }


def actions_offered(ctx: ListContext, item: Resource) -> dict[str, str]:
    """Actions of the record a rule may carry out, for this person."""
    out = {}
    for step in item.model.__kind__.lifecycle.actions:
        if step.by_rule and ctx.can(step.right) and _plain(item, step.code):
            out[step.code] = step.label
    return out


def _plain(item: Resource, code: str) -> bool:
    """That the wired command books nothing, holds no money and needs no person."""
    if moves_value(item.model, code):  # the module's own command, moving value
        return False
    command = _found(item.model, item.model.__kind__, code)
    if command is None or command.booking is not None or command.person_only:
        return False
    return not _writes_money(command)


def actions_withheld(ctx: ListContext, item: Resource) -> list[dict[str, str]]:
    """This person's actions on the record that no rule may run, and why."""
    offered = actions_offered(ctx, item)
    return [
        {"label": str(step.label), "why": _why_not(item, step)}
        for step in item.model.__kind__.lifecycle.actions
        if step.code not in offered and not step.job_only and ctx.can(step.right)
    ]


def _why_not(item: Resource, step: Action) -> str:
    if step.reverses:
        return "Reverses a booking"
    if moves_value(item.model, step.code):
        return "Moves money or stock"
    command = _found(item.model, item.model.__kind__, step.code)
    if command is not None and command.booking is not None:
        return "Books"
    if command is not None and command.person_only:
        return "Needs a person"
    if command is not None and _writes_money(command):
        return "Writes money or stock"
    if step.asks or step.ask or step.adds_lines:
        return "Asks a question"
    if step.sets:
        return "Writes fields"
    if not may_a_rule(Effect(step.code, step.label, step.right, (), _never_run)):
        return "Approves, pays or gives rights"
    return "Its module has not opened it to rules"


def _never_run(*_: Any) -> str:
    raise RuleError("Not an effect.")


def _writes_money(command: Any) -> bool:
    money = {
        t.table for t in command.module.money_tables if t.kind in ("money", "quantity")
    }
    return bool(money & {m.__tablename__ for m in command.writes})


def effects_offered(ctx: ListContext) -> dict[str, Effect]:
    return {code: e for code, e in effects().items() if ctx.can(e.right)}


def rows_of(ctx: ListContext, item: Resource, ids: Sequence[UUID]) -> Mapping[str, Any]:
    spec = item.kind.declared.spec
    return spec.reader.records(ctx, [str(i) for i in ids])


# ── values, the record's and its links' ──────────────────────────────────────


def values_of(
    ctx: ListContext, item: Resource, ids: Sequence[UUID], names: set[str]
) -> dict[str, dict[str, Any]]:
    """Each record's row as this person sees it, with ``link.field`` for the
    linked records they may see."""
    rows = {key: dict(row) for key, row in rows_of(ctx, item, ids).items()}
    links = linked_kinds(item)
    for name in {n.split(".", 1)[0] for n in names if "." in n}:
        other = links.get(name)
        if other is None or not ctx.can(other.model.__kind__.read):
            continue
        wanted = {key: _id(row.get(name)) for key, row in rows.items()}
        found = rows_of(ctx, other, [v for v in set(wanted.values()) if v is not None])
        offered = _own_offered(ctx, other)
        for key, target in wanted.items():
            linked = found.get(str(target))
            if linked is None:
                continue
            for sub_name in offered:
                if sub_name in linked:
                    rows[key][f"{name}.{sub_name}"] = linked[sub_name]
    return rows


def _id(value: Any) -> UUID | None:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except ValueError:
        return None


def _fields_named(conditions: Sequence[Mapping[str, Any]]) -> set[str]:
    return {str(one.get("field")) for one in leaves(conditions)}


# ── saving ──────────────────────────────────────────────────────────────────


def _checked(ctx: ListContext, item: Resource, given: RuleInput) -> None:
    """``ctx`` is the saver's: what they may not do, their rule may not."""
    kind = item.model.__kind__
    if not ctx.can(kind.read):
        raise RuleError("You may not see these records.")
    if not given.name.strip() or len(given.name) > 120:
        raise RuleError("Give the rule a name.")
    if given.event not in EVENTS:
        raise RuleError("Choose when it happens.")
    table = item.model.__table__
    if given.event == "status":
        column = table.columns[kind.lifecycle.column]
        if given.event_value not in getattr(column.type, "enums", ()):
            raise RuleError("Choose the status.")
    offered = fields_offered(ctx, item)
    if given.event == "date":
        held = table.columns.get(given.event_value)
        if given.event_value not in offered or held is None:
            raise RuleError("Choose the date field.")
        if held.type.python_type not in (date, datetime):
            raise RuleError("Choose a date field.")
    if given.event == "schedule" and given.event_value not in PERIODS:
        raise RuleError("Choose every hour, day or week.")
    for one in leaves(given.conditions):
        if one.get("field") not in offered or one.get("op") not in OPERATORS:
            raise RuleError("A condition names a field you may not use.")
        if one.get("was") and (
            one["field"] not in table.columns
            or given.event not in ("changed", "status")
        ):
            raise RuleError("The old value is asked of a change to the record itself.")
    if given.at_time:
        if given.event not in ("date", "schedule"):
            raise RuleError("A time of day belongs to a date or a schedule.")
        if not _TIME.fullmatch(given.at_time):
            raise RuleError("Give the time as HH:MM.")
    if given.effect.startswith("action:"):
        if given.effect.removeprefix("action:") not in actions_offered(ctx, item):
            raise RuleError("A rule may not do that action.")
    else:
        effect = effects_offered(ctx).get(given.effect)
        if effect is None:
            raise RuleError("A rule may not do that.")
        values = given.values or {}
        for field in effect.fields:
            if field.required and not values.get(field.name, "").strip():
                raise RuleError(f"Give: {field.label}.")


_DEFINITION: Final = (
    "name",
    "record_kind",
    "event",
    "event_value",
    "offset_days",
    "conditions",
    "effect",
    "values",
    "position",
    "stop_others",
    "at_time",
    "once",
)


def _definition(given: RuleInput) -> dict[str, Any]:
    timed = given.event in ("date", "schedule")
    return {
        "name": given.name.strip(),
        "record_kind": given.record_kind,
        "event": given.event,
        "event_value": "" if given.event in ("made", "changed") else given.event_value,
        "offset_days": given.offset_days if given.event == "date" else 0,
        "conditions": [dict(c) for c in given.conditions],
        "effect": given.effect,
        "values": dict(given.values or {}),
        "position": given.position,
        "stop_others": given.stop_others,
        "at_time": given.at_time if timed else "",
        "once": given.once,
    }


def _allowed_to(db: Session, tenant_id: UUID, person: UUID, given: RuleInput) -> None:
    """``person`` may change automations and may do what this one says."""
    if not holds(db, tenant_id, person, MANAGE):
        raise RuleError("You may not change automations.")
    item = resources().get(given.record_kind)
    if item is None:
        raise RuleError("Choose the kind of record.")
    _checked(_context(db, tenant_id, person, item, datetime.now(UTC)), item, given)


def _apply(rule: AutomationRule, definition: Mapping[str, Any], version: int) -> None:
    for name in _DEFINITION:
        setattr(rule, name, definition.get(name, False))
    rule.version = version


def latest_version(db: Session, tenant_id: UUID, rule_id: UUID) -> int:
    return (
        db.scalar(
            select(func.max(AutomationRuleVersion.version)).where(
                AutomationRuleVersion.tenant_id == tenant_id,
                AutomationRuleVersion.rule_id == rule_id,
            )
        )
        or 0
    )


def versions_of(
    db: Session, tenant_id: UUID, rule_id: UUID
) -> Sequence[AutomationRuleVersion]:
    return db.scalars(
        select(AutomationRuleVersion)
        .where(
            AutomationRuleVersion.tenant_id == tenant_id,
            AutomationRuleVersion.rule_id == rule_id,
        )
        .order_by(AutomationRuleVersion.version.desc())
        .limit(50)
    ).all()


def draft_of(db: Session, tenant_id: UUID, rule: AutomationRule) -> RuleInput:
    """What the newest saved version says; the rule itself where there is none."""
    newest = next(iter(versions_of(db, tenant_id, rule.id)), None)
    if newest is None:
        return input_of({name: getattr(rule, name) for name in _DEFINITION})
    return input_of(newest.definition)


def input_of(definition: Mapping[str, Any]) -> RuleInput:
    # versions saved before "once" existed do not say it
    kept = {name: definition[name] for name in _DEFINITION if name in definition}
    return RuleInput(**kept)


def _same_step(rule: AutomationRule, definition: Mapping[str, Any]) -> None:
    if any(
        definition[name] != getattr(rule, name)
        for name in ("record_kind", "event", "event_value", "effect")
    ):
        raise RuleError(
            "A step of a ready-made set keeps its record, moment and effect. "
            "Make a rule of your own for another."
        )


def hold_step(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    step: ReadyStep,
    given: RuleInput,
) -> list[str]:
    """``person`` holds every right the step asks and may manage automations;
    the rights, to be agreed for the set's actor."""
    rights = rights_of(step)
    if rights is None:
        raise RuleError("This step is left out in this app.")
    with_edits = rights_of(
        step, tuple(sorted(_fields_named([dict(c) for c in given.conditions])))
    )
    if with_edits is None or with_edits - rights:
        raise RuleError("A condition reads what this step does not ask for.")
    lacking = sorted(
        code for code in {MANAGE, *rights} if not holds(db, tenant_id, person, code)
    )
    if lacking:
        raise RuleError(f"You do not hold: {', '.join(lacking)}.")
    return sorted(rights)


def _delivered(rule: AutomationRule) -> ReadyStep:
    step = step_of(rule.set_code, rule.step_code)
    if step is None:
        raise RuleError("This step is not delivered any more. Switch it off.")
    return step


def save_rule(
    db: Session,
    tenant_id: UUID,
    saver: UUID,
    given: RuleInput,
    *,
    rule_id: UUID | None = None,
    seen_version: int | None = None,
) -> AutomationRule:
    """Save a draft. A published rule goes on doing what it did until the draft
    is published."""
    _allowed_to(db, tenant_id, saver, given)
    definition = _definition(given)
    if rule_id is None:
        rule = AutomationRule(
            id=uuid4(), tenant_id=tenant_id, maker_id=saver, enabled=False
        )
        _apply(rule, definition, 1)
        db.add(rule)
        number = 1
    else:
        rule = rule_of(db, tenant_id, rule_id, lock=True)
        _not_put_away(rule)
        newest = latest_version(db, tenant_id, rule.id) or rule.version
        if newest != seen_version:
            raise RuleError("Somebody else changed this rule. Open it again.")
        number = newest + 1
        if rule.set_code:
            _same_step(rule, definition)
        if rule.published_version is None:
            _apply(rule, definition, number)
            rule.maker_id = saver
    db.flush()
    db.add(
        AutomationRuleVersion(
            id=uuid4(),
            tenant_id=tenant_id,
            rule_id=rule.id,
            version=number,
            definition=definition,
            saved_by=saver,
        )
    )
    db.flush()
    return rule


def publish(
    db: Session, tenant_id: UUID, publisher: UUID, rule_id: UUID, version: int
) -> AutomationRule:
    """Put the newest draft in force, on. The publisher becomes the maker."""
    rule = rule_of(db, tenant_id, rule_id, lock=True)
    _not_put_away(rule)
    if version != latest_version(db, tenant_id, rule.id):
        raise RuleError("Somebody else changed this rule. Open it again.")
    held = db.scalar(
        select(AutomationRuleVersion)
        .where(
            AutomationRuleVersion.tenant_id == tenant_id,
            AutomationRuleVersion.rule_id == rule.id,
            AutomationRuleVersion.version == version,
        )
        .with_for_update()
    )
    if held is None:
        raise RuleError("There is no such version.")
    given = input_of(held.definition)
    _allowed_to(db, tenant_id, publisher, given)
    if rule.set_code:  # it goes on running as the set's actor
        _same_step(rule, held.definition)
        rule.agreed_rights = hold_step(
            db, tenant_id, publisher, _delivered(rule), given
        )
    else:
        rule.maker_id = publisher
    _apply(rule, held.definition, version)
    rule.published_version = version
    rule.enabled = True
    rule.paused_reason = ""
    held.published_by = publisher
    held.published_at = datetime.now(UTC)
    db.flush()
    return rule


def switch(
    db: Session, tenant_id: UUID, person: UUID, rule_id: UUID, *, on: bool
) -> AutomationRule:
    """Off stops a published rule. On is for somebody who may do all it does,
    and they become its maker."""
    rule = rule_of(db, tenant_id, rule_id, lock=True)
    if on:
        _not_put_away(rule)
        if rule.published_version is None:
            raise RuleError("Publish the rule first.")
        given = input_of({name: getattr(rule, name) for name in _DEFINITION})
        _allowed_to(db, tenant_id, person, given)
        if rule.set_code:
            rule.agreed_rights = hold_step(
                db, tenant_id, person, _delivered(rule), given
            )
        else:
            rule.maker_id = person
        rule.paused_reason = ""
    elif not holds(db, tenant_id, person, MANAGE):
        raise RuleError("You may not change automations.")
    rule.enabled = on
    db.flush()
    return rule


def rule_of(
    db: Session, tenant_id: UUID, rule_id: UUID, *, lock: bool = False
) -> AutomationRule:
    query = select(AutomationRule).where(
        AutomationRule.tenant_id == tenant_id, AutomationRule.id == rule_id
    )
    rule = db.scalar(query.with_for_update() if lock else query)
    if rule is None:
        raise RuleError("There is no such rule.")
    return rule


# ── putting away ────────────────────────────────────────────────────────────


def _not_put_away(rule: AutomationRule) -> None:
    if rule.archived_at is not None:
        raise RuleError("This rule is put away. Bring it back first.")


def archive(
    db: Session, tenant_id: UUID, person: UUID, rule_id: UUID
) -> AutomationRule:
    """Put a rule away: off, nothing waiting of it is done, all it did stays."""
    if not holds(db, tenant_id, person, MANAGE):
        raise RuleError("You may not change automations.")
    rule = rule_of(db, tenant_id, rule_id, lock=True)
    if rule.set_code:
        raise RuleError("A step of a ready-made set is switched off on its own page.")
    if rule.archived_at is not None:
        return rule
    now = datetime.now(UTC)
    rule.enabled = False
    rule.archived_at, rule.archived_by = now, person
    for run in db.scalars(
        select(AutomationRun)
        .where(
            AutomationRun.tenant_id == tenant_id,
            AutomationRun.rule_id == rule.id,
            AutomationRun.status == "waiting",
        )
        .with_for_update()
    ):
        _finish(run, "skipped", "The rule was put away.", now)
    db.flush()
    return rule


def bring_back(
    db: Session, tenant_id: UUID, person: UUID, rule_id: UUID
) -> AutomationRule:
    """A put away rule returns, off. Switching it on asks every right again."""
    if not holds(db, tenant_id, person, MANAGE):
        raise RuleError("You may not change automations.")
    rule = rule_of(db, tenant_id, rule_id, lock=True)
    rule.archived_at, rule.archived_by = None, None
    db.flush()
    return rule


# ── the trial ───────────────────────────────────────────────────────────────


def _local(ctx: ListContext) -> datetime:
    return ctx.now.astimezone(company_zone(ctx.db, ctx.tenant_id))


def _matching(ctx: ListContext, item: Resource, rule: Any) -> list[tuple[UUID, str]]:
    """(id, title) of the records that meet the conditions now, as this person
    sees them. A date rule: those whose day is today."""
    model: Any = item.model
    if rule.event == "date":
        day = _local(ctx).date() - timedelta(days=rule.offset_days)
        ids = _ids_on(ctx, item, getattr(model, rule.event_value), day)
    else:
        ids = list(
            ctx.db.scalars(
                select(model.id)
                .where(model.tenant_id == ctx.tenant_id)
                .order_by(model.id)
            )
        )
    return _meeting(ctx, item, ids, rule.conditions)


def _ids_on(ctx: ListContext, item: Resource, column: Any, day: date) -> list[UUID]:
    """The records whose date field falls on ``day``, in the company's time."""
    model: Any = item.model
    query = select(model.id).where(model.tenant_id == ctx.tenant_id)
    if column.type.python_type is datetime:
        start = datetime.combine(day, datetime.min.time(), tzinfo=_local(ctx).tzinfo)
        query = query.where(column >= start, column < start + timedelta(days=1))
    else:
        query = query.where(column == day)
    return list(ctx.db.scalars(query.order_by(model.id)))


def _meeting(
    ctx: ListContext,
    item: Resource,
    ids: Sequence[UUID],
    conditions: Sequence[Mapping[str, Any]],
) -> list[tuple[UUID, str]]:
    title = item.model.__kind__.title
    found = []
    for at in range(0, len(ids), 500):
        part = ids[at : at + 500]
        rows = values_of(ctx, item, part, _fields_named(conditions))
        for record_id in part:
            row = rows.get(str(record_id))
            if row is not None and met(row, conditions):
                found.append((record_id, text_of(row.get(title)) or str(record_id)))
    return found


def trial(db: Session, tenant_id: UUID, person: UUID, given: RuleInput) -> Trial:
    """What the rule would act on if its event happened to each matching record
    now. Nothing is written."""
    if not holds(db, tenant_id, person, MANAGE):
        raise RuleError("You may not change automations.")
    item = resources().get(given.record_kind)
    if item is None:
        raise RuleError("Choose the kind of record.")
    ctx = _context(db, tenant_id, person, item, datetime.now(UTC))
    _checked(ctx, item, given)
    found = _matching(ctx, item, given)
    would = _would(ctx, item, given)
    return Trial(len(found), tuple(title for _, title in found[:20]), would)


def _would(ctx: ListContext, item: Resource, given: RuleInput) -> str:
    if given.effect.startswith("action:"):
        return actions_offered(ctx, item)[given.effect.removeprefix("action:")]
    return effects()[given.effect].label


# ── a past event ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PastEvent:
    id: int | UUID
    when: datetime
    title: str


@dataclass(frozen=True, slots=True)
class Preview:
    title: str
    would: str
    #: Whether the rule would have acted.
    acts: bool
    why: str


def _events(
    ctx: ListContext,
    item: Resource,
    given: RuleInput,
    event_id: str = "",
    since: datetime | None = None,
) -> list[Any]:
    query = select(AuditEvent).where(
        AuditEvent.tenant_id == ctx.tenant_id,
        AuditEvent.entity_type == record_type(item.model.__table__),
        AuditEvent.action
        == (CREATED_ACTION if given.event == "made" else CHANGED_ACTION),
    )
    if event_id:
        query = query.where(cast(AuditEvent.id, String) == event_id)
    if since is not None:
        query = query.where(AuditEvent.occurred_at >= since)
    most = 200 if since is None else LOOK_BACK_EVENTS
    found = ctx.db.scalars(query.order_by(AuditEvent.occurred_at.desc()).limit(most))
    status = item.model.__kind__.lifecycle.column

    def fits(event: Any) -> bool:
        if given.event != "status":
            return True
        return any(
            change.get("field") == status and change.get("new") == given.event_value
            for change in event.details.get("changes", ())
        )

    kept = [event for event in found if fits(event)]
    return kept[:20] if since is None else kept


def past_events(
    db: Session, tenant_id: UUID, person: UUID, given: RuleInput
) -> list[PastEvent]:
    """Recent saves that would have set the rule off, of records this person
    sees."""
    item = resources().get(given.record_kind)
    if item is None or given.event not in ("made", "changed", "status"):
        return []
    if not holds(db, tenant_id, person, MANAGE):
        raise RuleError("You may not change automations.")
    ctx = _context(db, tenant_id, person, item, datetime.now(UTC))
    events = _events(ctx, item, given)
    ids = [i for i in (_id(e.entity_id) for e in events) if i is not None]
    rows = rows_of(ctx, item, list(dict.fromkeys(ids)))
    title = item.model.__kind__.title
    return [
        PastEvent(e.id, e.occurred_at, text_of(rows[e.entity_id].get(title)))
        for e in events
        if e.entity_id in rows
    ]


def preview(
    db: Session, tenant_id: UUID, person: UUID, given: RuleInput, event_id: str
) -> Preview:
    """What the rule would have done at one past save. Nothing is written. The
    changed fields are as they were then; the others as they are now."""
    if not holds(db, tenant_id, person, MANAGE):
        raise RuleError("You may not change automations.")
    item = resources().get(given.record_kind)
    if item is None:
        raise RuleError("Choose the kind of record.")
    ctx = _context(db, tenant_id, person, item, datetime.now(UTC))
    _checked(ctx, item, given)
    event = next(iter(_events(ctx, item, given, event_id)), None)
    record_id = None if event is None else _id(event.entity_id)
    if record_id is None:
        raise RuleError("That event is not there.")
    row = values_of(ctx, item, [record_id], _fields_named(given.conditions)).get(
        str(record_id)
    )
    if row is None:
        raise RuleError("That record is not there for you.")
    row, before = _as_then(ctx, item, row, event)
    acts = met(row, given.conditions, before)
    return Preview(
        text_of(row.get(item.model.__kind__.title)),
        _would(ctx, item, given),
        acts,
        "" if acts else "The conditions are not met.",
    )


def _as_then(
    ctx: ListContext, item: Resource, row: Any, event: Any
) -> tuple[dict[str, Any], dict[str, str]]:
    """The record with what that save changed, and what it held before."""
    row = dict(row)
    before = {name: text_of(value) for name, value in row.items()}
    offered = _own_offered(ctx, item)
    for change in event.details.get("changes", ()):
        name = change.get("field")
        if name not in offered:
            continue
        if "new" in change:
            row[name] = change["new"]
        if "old" in change:
            before[name] = text_of(change["old"])
        else:
            before.pop(name, None)
    return row, before


#: The most saves a look back reads.
LOOK_BACK_EVENTS: Final = 500


@dataclass(frozen=True, slots=True)
class LookBack:
    days: int
    #: Saves that would have set the rule off.
    seen: int
    #: ``(when, the record's title)`` of those it would have acted on.
    acted: tuple[tuple[datetime, str], ...]
    would: str
    #: More saves than are read: the figures are of the latest ones.
    cut: bool


def look_back(
    db: Session, tenant_id: UUID, person: UUID, given: RuleInput, days: int
) -> LookBack:
    """What the rule would have done over the last days. Nothing is done or
    written. Records are as this person sees them."""
    if not holds(db, tenant_id, person, MANAGE):
        raise RuleError("You may not change automations.")
    item = resources().get(given.record_kind)
    if item is None:
        raise RuleError("Choose the kind of record.")
    if given.event not in ("made", "changed", "status", "date"):
        raise RuleError("A schedule has no past to look back on; use the trial run.")
    if not 1 <= days <= 90:
        raise RuleError("Give 1 to 90 days.")
    now = datetime.now(UTC)
    ctx = _context(db, tenant_id, person, item, now)
    _checked(ctx, item, given)
    if given.event == "date":
        return _look_back_dates(ctx, item, given, days)
    events = _events(ctx, item, given, since=now - timedelta(days=days))
    ids = [i for i in (_id(e.entity_id) for e in events) if i is not None]
    rows = values_of(
        ctx, item, list(dict.fromkeys(ids)), _fields_named(given.conditions)
    )
    title = item.model.__kind__.title
    seen, acted = 0, []
    for event in events:
        row = rows.get(str(_id(event.entity_id)))
        if row is None:
            continue
        seen += 1
        then, before = _as_then(ctx, item, row, event)
        if met(then, given.conditions, before):
            acted.append((event.occurred_at, text_of(then.get(title))))
    return LookBack(
        days,
        seen,
        tuple(acted[:50]),
        _would(ctx, item, given),
        len(events) >= LOOK_BACK_EVENTS,
    )


def _look_back_dates(
    ctx: ListContext, item: Resource, given: RuleInput, days: int
) -> LookBack:
    """A date rule over the last days: the records whose day fell then, judged
    as they are now."""
    column = getattr(item.model, given.event_value)
    local = _local(ctx)
    seen, acted = 0, []
    for back in range(days):
        ran = local - timedelta(days=back)
        ids = _ids_on(ctx, item, column, ran.date() - timedelta(given.offset_days))
        seen += len(ids)
        acted.extend(
            (ran, title) for _, title in _meeting(ctx, item, ids, given.conditions)
        )
        if seen >= LOOK_BACK_EVENTS:
            break
    return LookBack(
        days,
        seen,
        tuple(acted[:50]),
        _would(ctx, item, given),
        seen >= LOOK_BACK_EVENTS,
    )


# ── running ─────────────────────────────────────────────────────────────────


def stopped(db: Session, tenant_id: UUID) -> bool:
    """One stop for all rules."""
    return bool(resolve(db, ALL_STOPPED, tenant_id=tenant_id))


def _made_before_switching_on(db: Session, run: AutomationRun) -> bool:
    """Noted before the one stop was last lifted: a save made while all rules
    were stopped, that no round had come to yet."""
    lifted = db.scalar(
        select(DomainSetting.updated_at).where(
            DomainSetting.tenant_id == run.tenant_id,
            DomainSetting.domain == DOMAIN,
            DomainSetting.key == ALL_STOPPED.key,
        )
    )
    return lifted is not None and run.made_at < lifted


def _period(rule: AutomationRule, local: datetime) -> str:
    if rule.event == "date" or rule.event_value == "day":
        return local.date().isoformat()
    if rule.event_value == "week":
        year, week, _ = local.isocalendar()
        return f"{year}-w{week}"
    return local.strftime("%Y-%m-%dT%H")


#: Told of a rule the program stopped; installed where the app sends notices.
Stopped = Callable[[Session, AutomationRule], None]
_told: list[Stopped] = []


def on_stopped(told: Stopped) -> None:
    if told not in _told:
        _told.append(told)


def _pause(db: Session, rule: AutomationRule, why: str) -> None:
    """A rule never stops without saying: the list shows why, and whoever
    manages rules is told."""
    rule.paused_reason = why
    db.flush()
    for told in _told:
        told(db, rule)


_LOST: Final = "Its maker no longer has every right it needs."
_LOST_STEP: Final = (
    "This step is not delivered any more, or a newer version asks another right. "
    "Take the set over."
)


def _lost_words(rule: AutomationRule) -> str:
    return _LOST_STEP if rule.set_code else _LOST


def _lacks(db: Session, ctx: ListContext, item: Resource, rule: AutomationRule) -> bool:
    """Whether the maker may no longer do all the rule does."""
    kind = item.model.__kind__
    if rule.effect.startswith("action:"):
        step = rule.effect.removeprefix("action:")
        right = next((a.right for a in kind.lifecycle.actions if a.code == step), None)
    else:
        effect = effects().get(rule.effect)
        # judged again here: money, approvals, reversals, bank details, rights
        right = None if effect is None or not may_a_rule(effect) else effect.right
    offered = fields_offered(ctx, item)
    if rule.set_code:
        # the actor manages nothing; its step must ask no more than was agreed
        step = step_of(rule.set_code, rule.step_code)
        asks = None if step is None else rights_of(step)
        refused = asks is None or bool(asks - set(rule.agreed_rights))
    else:
        refused = not holds(db, rule.tenant_id, rule.maker_id, MANAGE)
    return (
        refused
        or not ctx.can(kind.read)
        or (right is not None and not ctx.can(right))
        or any(name not in offered for name in _fields_named(rule.conditions))
    )


def _rests(item: Resource) -> bool:
    """The record's module is switched off: the rule waits for it, unpaused."""
    return switched_off(item.model.__table__.schema)


def _acting_on(db: Session, tenant_id: UUID, schemas: frozenset[str]) -> list[str]:
    kinds = [
        code
        for code, item in resources().items()
        if item.model.__table__.schema in schemas
    ]
    number = db.scalar(
        select(func.count())
        .select_from(AutomationRule)
        .where(
            AutomationRule.tenant_id == tenant_id,
            AutomationRule.enabled.is_(True),
            AutomationRule.record_kind.in_(kinds),
        )
    )
    return [f"{number} automation rules rest"] if number else []


left_behind(_acting_on)


def _stop_lost(db: Session, tenant_id: UUID, now: datetime) -> None:
    """Stop the rules whose maker has left or lost a right, due or not."""
    rules = db.scalars(
        select(AutomationRule).where(
            AutomationRule.tenant_id == tenant_id,
            AutomationRule.enabled.is_(True),
            AutomationRule.paused_reason == "",
        )
    ).all()
    for rule in rules:
        item = resources().get(rule.record_kind)
        if item is None or _rests(item):
            continue
        ctx = _context(db, tenant_id, rule.maker_id, item, now)
        if _lacks(db, ctx, item, rule):
            _pause(db, rule, _lost_words(rule))


#: Told of a set whose owner is gone: (db, the set's actor, the week).
Unowned = Callable[[Session, AutomationSetActor, str], None]
_unowned: list[Unowned] = []


def on_unowned(told: Unowned) -> None:
    if told not in _unowned:
        _unowned.append(told)


def _watch_owners(db: Session, tenant_id: UUID, now: datetime) -> None:
    """A set goes on when its owner leaves; whoever manages rules is told at
    once and every week until somebody takes it over."""
    running = set(
        db.scalars(
            select(AutomationRule.maker_id).where(
                AutomationRule.tenant_id == tenant_id,
                AutomationRule.set_code != "",
                AutomationRule.enabled.is_(True),
            )
        )
    )
    if not running or not _unowned:
        return
    year, week, _ = now.isocalendar()
    for actor in db.scalars(
        select(AutomationSetActor).where(
            AutomationSetActor.tenant_id == tenant_id,
            AutomationSetActor.id.in_(running),
        )
    ):
        if person_now(db, tenant_id, actor.owner_id, STAFF) is None:
            for told in _unowned:
                told(db, actor, f"{year}-w{week}")


def raise_timed(db: Session, tenant_id: UUID, now: datetime) -> None:
    """Waiting runs for the date and schedule rules that are due. Each record is
    taken once per period. More than the limit: the rule pauses, and none."""
    _stop_lost(db, tenant_id, now)
    _watch_owners(db, tenant_id, now)
    local = now.astimezone(company_zone(db, tenant_id))
    rules = db.scalars(
        select(AutomationRule).where(
            AutomationRule.tenant_id == tenant_id,
            AutomationRule.enabled.is_(True),
            AutomationRule.paused_reason == "",
            AutomationRule.event.in_(("date", "schedule")),
        )
    ).all()
    limit = resolve(db, RECORD_LIMIT, tenant_id=tenant_id)
    for rule in rules:
        item = resources().get(rule.record_kind)
        if item is None or _rests(item):
            continue
        if rule.event_value != "hour" and local.strftime("%H:%M") < rule.at_time:
            continue
        ctx = _context(db, tenant_id, rule.maker_id, item, now)
        period = _period(rule, local)
        taken = set(
            db.scalars(
                select(AutomationRun.dedupe).where(
                    AutomationRun.tenant_id == tenant_id,
                    AutomationRun.rule_id == rule.id,
                    AutomationRun.dedupe.like(f"{period}:%"),
                )
            )
        )
        if taken and rule.event == "schedule":
            continue  # the period was taken in one go
        try:
            found = _matching(ctx, item, rule)
        except (DomainError, ValueError, KeyError, AttributeError) as problem:
            _pause(db, rule, f"It can't be read any more ({type(problem).__name__}).")
            continue
        if len(found) > limit:
            _pause(db, rule, f"{len(found)} records match; the limit is {limit}.")
            continue
        done = (
            set(
                db.scalars(
                    select(AutomationRun.record_id).where(
                        AutomationRun.tenant_id == tenant_id,
                        AutomationRun.rule_id == rule.id,
                        AutomationRun.once_key.is_not(None),
                    )
                )
            )
            if rule.once or rule.set_code
            else set()
        )
        for record_id, _ in found:
            if f"{period}:{record_id}" in taken or record_id in done:
                continue
            db.add(
                AutomationRun(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    rule_id=rule.id,
                    rule_version=rule.version,
                    record_id=record_id,
                    event_ref=f"{period}:{record_id}",
                    dedupe=f"{period}:{record_id}",
                    chain=[],
                )
            )
    db.flush()


def _lacking(model: type, refused: FieldErrors) -> str:
    """What a run could not fill in, by the fields' names; never a value."""
    table = model.__table__  # type: ignore[attr-defined]
    said = []
    for name, error in refused.errors.items():
        column = table.columns.get(name)
        held = None if column is None else field_of(column)
        label = name.replace("_", " ").capitalize() if held is None else held.label
        said.append(f"{label}: {error.word.default.format(**error.params)}")
    return "; ".join(said)


def _finish(run: AutomationRun, status: str, outcome: str, now: datetime) -> None:
    run.status, run.outcome, run.finished_at = status, outcome, now


def _try_again(db: Session, run: AutomationRun, why: str, now: datetime) -> None:
    """The save was undone: nothing has happened, so it may be tried again.
    This try was counted before its work began."""
    tries = resolve(db, TRIES, tenant_id=run.tenant_id)
    words = f"It failed ({why}), {run.attempts} of {tries}."
    if run.attempts < tries:
        first = resolve(db, RETRY_MINUTES, tenant_id=run.tenant_id)
        run.try_at, run.outcome = now + pause_after(run.attempts, first), words
    else:
        _finish(run, "failed", words, now)


def _do(db: Session, rule: AutomationRule, run: AutomationRun, now: datetime) -> None:
    """One waiting run to its end."""
    if not rule.enabled or rule.paused_reason or rule.version != run.rule_version:
        return _finish(run, "skipped", "The rule was switched off or changed.", now)
    if str(rule.id) in run.chain:
        return _finish(run, "skipped", "It would set itself off again.", now)
    if len(run.chain) >= resolve(db, CHAIN_LIMIT, tenant_id=run.tenant_id):
        return _finish(run, "skipped", "Too many rules one after another.", now)
    item = resources().get(rule.record_kind)
    if item is None:
        return _finish(run, "failed", "This kind of record is not in the app.", now)
    if _rests(item):
        return _finish(run, "skipped", "The module is switched off.", now)
    ctx = _context(db, run.tenant_id, rule.maker_id, item, now)
    kind = item.model.__kind__
    step = rule.effect.removeprefix("action:")
    action = next((a for a in kind.lifecycle.actions if a.code == step), None)
    effect = None
    if rule.effect.startswith("action:"):
        right = None if action is None else action.right
    else:
        effect = effects().get(rule.effect)
        right = None if effect is None else effect.right
    if _lacks(db, ctx, item, rule):
        _pause(db, rule, _lost_words(rule))
        return _finish(run, "skipped", rule.paused_reason, now)
    if right is None or (effect is None and step not in actions_offered(ctx, item)):
        _pause(db, rule, "A rule may no longer do what it says.")
        return _finish(run, "skipped", rule.paused_reason, now)
    delivered = step_of(rule.set_code, rule.step_code) if rule.set_code else None
    still = [
        {"field": name, "op": op, "value": value}
        for name, op, value in (() if delivered is None else delivered.while_)
    ]
    row = values_of(
        ctx, item, [run.record_id], _fields_named([*rule.conditions, *still])
    ).get(str(run.record_id))
    if row is None:
        return _finish(run, "skipped", "The record is not there for its maker.", now)
    if not met(row, rule.conditions, run.before):
        return _finish(run, "skipped", "The conditions are not met.", now)
    if not met(row, still, {}):
        offered = fields_offered(ctx, item)
        words = ", ".join(offered.get(one["field"], one["field"]) for one in still)
        return _finish(run, "skipped", f"It no longer holds: {words}.", now)
    # a step of a set is done once for its own record, whatever its version
    once = ""
    if rule.set_code:
        once = f"set:{rule.step_code}:{run.record_id}"
    elif rule.once:
        once = f"once:{run.record_id}"
    if once and db.scalar(
        select(AutomationRun.id).where(
            AutomationRun.tenant_id == run.tenant_id,
            AutomationRun.rule_id == rule.id,
            AutomationRun.once_key == once,
            AutomationRun.id != run.id,
        )
    ):
        return _finish(run, "skipped", "Done once for this record already.", now)

    person = person_now(db, run.tenant_id, rule.maker_id, STAFF)
    name = getattr(person, "display_name", "") or str(rule.maker_id)
    new_occurrence(db)
    db.info[CHAIN] = [*run.chain, str(rule.id)]
    try:
        with (
            db.begin_nested(),
            acting_for(
                db,
                person_id=rule.maker_id,
                audience=STAFF,
                stored=rule.id,
                label=name if rule.set_code else f"Rule {rule.name} (for {name})",
                tenant_id=run.tenant_id,
            ),
        ):
            key = f"rule-run:{run.id}"
            if once:  # taken in the same save: undone with it
                run.once_key = once
                db.flush()
            # an action or an effect: both run under the rule's guard
            with by_rule() as tried:
                if effect is None:
                    carry_out(
                        ctx,
                        item.model,
                        step,
                        run.record_id,
                        key=Key("form", key),
                        reason=f"Rule: {rule.name}",
                    )
                    said = f"{action.label}: done."  # type: ignore[union-attr]
                else:
                    about = About(
                        kind.code,
                        run.record_id,
                        text_of(row.get(kind.title)),
                        rule.id,
                        rule.name,
                    )
                    said = effect.run(ctx, about, rule.values, key)
                db.flush()  # what it only added is judged too
            if tried:  # it swallowed the refusal
                raise RuleWriteRefused(refused_words(tried[0]))
    except RuleWriteRefused as refusal:
        _pause(db, rule, str(refusal))
        _finish(run, "skipped", str(refusal), now)
    except FieldErrors as refused:
        # what is missing stays missing: trying again changes nothing
        _finish(run, "failed", _lacking(item.model, refused), now)
    except DomainError as refusal:
        # somebody else holds the record: nothing was refused, so it comes again
        if getattr(refusal, "code", "") == "busy":
            _try_again(db, run, "somebody else was changing it", now)
        else:
            _finish(run, "failed", str(refusal), now)
    except Exception as problem:  # one rule's fault is its own; the next runs
        _try_again(db, run, type(problem).__name__, now)
    else:
        _finish(run, "done", said, now)
    finally:
        db.info.pop(CHAIN, None)


#: A short transaction of its own, for one run.
Transaction = Callable[[], AbstractContextManager[Session]]


def run_due(
    transaction: Transaction, tenant_id: UUID, *, now: datetime, most: int = 100
) -> int:
    """Raise what is timed, then do what waits, oldest event first and by the
    rules' order within one event, each run in a transaction of its own (its
    locks and its failure are its own). Returns how many runs were settled."""
    with transaction() as db:
        raise_timed(db, tenant_id, now)
        halted = stopped(db, tenant_id)
    settled = 0
    # While all are stopped, everything waiting is dropped now, so that nothing
    # of it is left to happen at once when they are switched on.
    while halted or settled < most:
        # the try is counted in a save of its own before the work: a worker
        # killed in the middle leaves it counted, and the run steps aside
        with transaction() as db:
            run_id = _claim(db, tenant_id, now)
        if run_id is None:
            break
        try:
            with transaction() as db:
                _work(db, tenant_id, run_id, now)
        except Exception as problem:
            # the whole save of this run broke: said in a save of its own
            logger.exception("automations: the save of a run failed")
            with transaction() as db:
                _count_broken(db, tenant_id, run_id, type(problem).__name__, now)
        settled += 1
    return settled


def _count_broken(
    db: Session, tenant_id: UUID, run_id: UUID, why: str, now: datetime
) -> None:
    run = _waiting_run(db, tenant_id, run_id)
    if run is not None:
        _try_again(db, run, why, now)


def _waiting_run(db: Session, tenant_id: UUID, run_id: UUID) -> AutomationRun | None:
    return db.scalar(
        select(AutomationRun)
        .where(
            AutomationRun.tenant_id == tenant_id,
            AutomationRun.id == run_id,
            AutomationRun.status == "waiting",
        )
        .with_for_update(skip_locked=True)
    )


def _held_back(tenant_id: UUID, now: datetime) -> Any:
    """An earlier rule of the same event that stops the others waits for a
    later try: what comes after it waits with it."""
    first = aliased(AutomationRun)
    stopping = aliased(AutomationRule)
    return (
        exists()
        .where(
            first.tenant_id == tenant_id,
            first.event_ref == AutomationRun.event_ref,
            first.status == "waiting",
            first.try_at > now,
            stopping.id == first.rule_id,
            stopping.stop_others.is_(True),
            stopping.position <= AutomationRule.position,
            stopping.id != AutomationRule.id,
        )
        .correlate(AutomationRun, AutomationRule)
    )


def _claim(db: Session, tenant_id: UUID, now: datetime) -> UUID | None:
    """The first run that waits and is due, with this try counted and its next
    moment set; None when there is none."""
    halted = stopped(db, tenant_id)
    # while all are stopped, what waits for a later try is dropped too
    due = (
        ()
        if halted
        else (
            or_(AutomationRun.try_at.is_(None), AutomationRun.try_at <= now),
            ~_held_back(tenant_id, now),
        )
    )
    found = db.execute(
        select(AutomationRun, AutomationRule)
        .join(AutomationRule, AutomationRule.id == AutomationRun.rule_id)
        .where(
            AutomationRun.tenant_id == tenant_id,
            AutomationRun.status == "waiting",
            *due,
        )
        .order_by(
            AutomationRun.made_at,
            AutomationRun.event_ref,
            AutomationRule.position,
            AutomationRule.name,
        )
        .limit(1)
        .with_for_update(of=AutomationRun, skip_locked=True)
    ).first()
    if found is None:
        return None
    run = found[0]
    # counted while all are stopped too: a run whose save breaks each time must
    # not be taken again without end
    tries = resolve(db, TRIES, tenant_id=tenant_id)
    if run.attempts >= tries:
        # every try was used up without a word: the program was stopped
        why = f"It failed (the program was stopped), {run.attempts} of {tries}."
        _finish(run, "failed", why, now)
    else:
        run.attempts += 1
        first = resolve(db, RETRY_MINUTES, tenant_id=tenant_id)
        run.try_at = now + pause_after(run.attempts, first)
    db.flush()
    return run.id


def _work(db: Session, tenant_id: UUID, run_id: UUID, now: datetime) -> None:
    """The claimed run to its end, or back to waiting."""
    run = _waiting_run(db, tenant_id, run_id)
    if run is None:
        return
    rule = db.get(AutomationRule, run.rule_id)
    if rule is None:
        return
    halted = stopped(db, tenant_id)
    stopper = db.scalar(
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
    days = resolve(db, WAIT_DAYS, tenant_id=tenant_id)
    made = run.made_at if run.made_at.tzinfo else run.made_at.replace(tzinfo=UTC)
    if halted or _made_before_switching_on(db, run):
        _finish(run, "skipped", STOPPED_OUTCOME, now)
    elif now - made > timedelta(days=days):
        _finish(run, "skipped", f"Too late: it waited more than {days} days.", now)
    elif stopper is not None:
        _finish(run, "skipped", f"Stopped by the rule {stopper}.", now)
    else:
        _do(db, rule, run, now)
    db.flush()


__all__ = [
    "ALL_STOPPED",
    "MANAGE",
    "READ",
    "STOPPED_OUTCOME",
    "Preview",
    "RuleError",
    "RuleInput",
    "Trial",
    "actions_offered",
    "archive",
    "bring_back",
    "effects_offered",
    "fields_offered",
    "hold_step",
    "linked_kinds",
    "met",
    "on_stopped",
    "on_unowned",
    "past_events",
    "pause_after",
    "preview",
    "publish",
    "raise_timed",
    "resources",
    "rule_of",
    "run_due",
    "save_rule",
    "stopped",
    "switch",
    "trial",
]
