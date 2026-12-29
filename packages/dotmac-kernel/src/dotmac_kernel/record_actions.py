"""The actions of a record, carried out from its definition.

A kind declares its statuses and actions (`dotmac_kernel.doctype.steps`,
`action`, `reverse`): who may, from which status, with which reason.
`actions_of` makes one command of each on the command road, so each is locked,
read again, judged, saved once and written to the audit. The status changes
nowhere else (`audit_record`). A module adds to an action only what the
definition cannot say: what else it locks and changes (`Step`).

Reversing is one rule for every kind that posts, never written per kind:

* the exact opposite entry is added by the ledger, pointing to the original;
* it is done on the document, once, taking the whole of it;
* everything the document did is undone in the same save, or nothing is;
* what came later goes first, and the refusal says what and where;
* it is dated in a month the ledger still takes;
* it has its own right and a reason, and no job, schedule or rule asks it.

The record's status and whether it is in the books stay two facts
(`Answer.state`, `Answer.in_books`). A reversed record must no longer block its
outside number: the module's unique rule holds in the live states only.

**One entry point.** A page, the API, an import and later an automation all
carry out an action with `carry_out`; `offers` lists the actions of one record
with why one cannot be done now.

A kind with steps and no money works from its definition alone: its manifest
gets the names and rights (`record_defaults`), and nothing is wired by hand. A
module calls `actions_of` only to add what is special. A kind that holds money or
posts is wired by its module, which lists `names_of(its code, the model)` in its
manifest's ``commands`` and ``audit_actions``, declares each right and places its
tables in ``lock_order``; an action of such a kind nobody wired is not there to
be done.
"""

from __future__ import annotations

from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_kernel import asked_actions
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.booking import Booking
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.chosen import chosen_by_person
from dotmac_kernel.command_guard import rule_closed
from dotmac_kernel.commands import (
    DONE,
    Answer,
    Command,
    Equality,
    Ground,
    Key,
    Locked,
    Move,
    _permitted,
    _signed_in,
    lock_together,
    named_by_a_need,
    named_function,
    pressing,
    refuse_silent_rule,
    run_command,
    stated_result,
    why_not,
)
from dotmac_kernel.contributions import (
    ContributionError,
    followers,
    loaded_modules,
)
from dotmac_kernel.dataset_query import _ids_to_act
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.doctype import (
    Action,
    FileAnswer,
    Kind,
    choices_of,
    field_of,
    kind_named,
    kind_of,
    kinds_by_table,
    lines_of,
)
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.lists import (
    FIELD_ERROR_WORDS,
    MAY_SHOW_ONCE,
    FieldError,
    FieldErrors,
    ListContext,
)
from dotmac_kernel.models import Base
from dotmac_kernel.modules import ModuleManifest, ModuleRegistryError
from dotmac_kernel.money import MoneyError, currency
from dotmac_kernel.needs import blank
from dotmac_kernel.record_defaults import command_name, owner_of
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_follow_ups import follow_up
from dotmac_kernel.record_secrets import HiddenAnswer, put_secret
from dotmac_kernel.settings_resolver import SettingSpec, resolve
from dotmac_kernel.suggestions import Suggested
from dotmac_kernel.transactions import conflict_savepoint


@dataclass(frozen=True)
class Act:
    """The input of an action: the whole record, never an amount of it."""

    record_id: UUID
    reason: str = ""
    #: The date of a reversal's entry.
    day: date | None = None
    #: Values of the fields that change in this action only.
    values: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Later:
    """Something that came later and must be reversed first."""

    what: str
    kind: str = ""
    record_id: UUID | None = None


class LaterFirst(ConflictError):
    def __init__(self, things: Sequence[Later]) -> None:
        named = ", ".join(thing.what for thing in things)
        super().__init__(f"Reverse these first: {named}.", code="later_first")
        self.things = tuple(things)


@dataclass(frozen=True)
class Step:
    """What a module adds to one declared action."""

    #: Models written besides the record itself.
    writes: tuple[type, ...] = ()
    #: The other rows to lock, from (session, tenant, record id). Reads only.
    also: Callable[[Session, UUID, UUID], Mapping[type, Iterable[UUID]]] | None = None
    #: Changes the locked rows and returns new ones; for a reversal, undoes
    #: everything the record did (or marks a part that cannot be undone).
    rule: Callable[[Locked, Any, Act, datetime], Sequence[Any]] | None = None
    #: A business reason it cannot be done now.
    blocked: Callable[[Locked, Any], str | None] | None = None
    #: Offered only while it says yes: an organisation that does without the
    #: thing is not shown it. A press is refused too.
    offered: Callable[[ListContext], bool] | None = None
    #: For a reversal: what came later, read from the locked rows.
    later: Callable[[Locked, Any], Sequence[Later]] | None = None
    #: The entry a posting action makes. A reversal needs none.
    booking: Booking | None = None
    stamp: Callable[[Any], tuple[str | None, datetime | None]] | None = None
    equalities: tuple[Equality, ...] = ()
    opens: tuple[type, ...] = ()
    person_only: bool = False
    #: For a reversal: a bank or provider report may ask it.
    on_report: bool = False
    #: Its rule writes outside the database: it can't be previewed.
    outside: bool = False
    #: Shown before it is done although it books and asks nothing: its rule
    #: keeps records a person should see first. It declares what it writes, so
    #: the start check covers it.
    previews: bool = False
    #: See `commands.Command.grounds` and its three companions; the content is
    #: said from the locked rows and the record.
    grounds: tuple[str, ...] = ()
    ground_content: Callable[[Locked, Any], str] | None = None
    ground_for: str = ""
    ground_refused: str = ""
    #: Only the ground does it: no person is shown a button that always refuses.
    ground_only: bool = False
    #: See `commands.Command.then`.
    then: bool = False


@dataclass(frozen=True, slots=True)
class Offer:
    code: str
    label: str
    needs_reason: bool
    #: None when it can be done now.
    why_not: str | None


def _declared(model: type) -> Kind:
    kind = kind_of(model.__table__)  # type: ignore[attr-defined]
    if kind is None or not kind.record_actions:
        raise ModuleRegistryError(f"{model.__name__} declares no actions")
    return kind


def names_of(module_code: str, model: type) -> tuple[str, ...]:
    """The command and audit names of the record's actions, for the manifest."""
    kind = _declared(model)
    actions = kind.record_actions
    return tuple(command_name(module_code, kind, a.code) for a in actions)


def _own_right(kind: Kind, action: Action) -> None:
    others = {a.right for a in kind.lifecycle.actions if a.code != action.code}
    if action.right in others | {kind.read, kind.change}:
        raise ModuleRegistryError(f"{kind.code}: reversing asks a right of its own")


def _write_lines(locked: Locked, model: Any, action: Action, value: Act) -> None:
    """Each line's values, on lines of this record only, as last read."""
    of = _declared(model).parent
    mine = {
        row.id: row for row in locked.all(model) if getattr(row, of) == value.record_id
    }
    for given in value.values.get("lines") or ():
        row = mine.get(given.get("id"))
        written = set(given) - {"id", "version"}
        if row is None or not written <= set(action.line_sets):
            raise BadRequestError(f"Not a line of this record: {action.label}.")
        seen = given.get("version")
        if seen and row.updated_at is not None and seen != row.updated_at.isoformat():
            raise ConflictError("A line changed since it was read.", code="changed")
        for name in written:
            setattr(row, name, given[name])


def _refuse_for_rules(
    name: str,
    module: ModuleManifest,
    writes: tuple[type, ...],
    action: Action,
    step: Step,
    booking: Booking | None,
) -> None:
    """An action marked ``by_rule`` books nothing, reverses nothing, needs no
    person and writes no table that holds money or stock."""
    if booking is not None or action.reverses or action.line_sets or step.person_only:
        raise ModuleRegistryError(
            f"{name}: no rule may run what books or needs a person"
        )
    held = rule_closed(module)
    tables = {m.__tablename__ for m in writes}  # type: ignore[attr-defined]
    if found := sorted(held & tables):
        raise ModuleRegistryError(f"{name}: no rule may write {found}")


def _command(
    model: type, module: ModuleManifest, kind: Kind, action: Action, step: Step
) -> Command:
    column = kind.lifecycle.column
    name = command_name(module.code, kind, action.code)
    if step.rule is not None:
        refuse_silent_rule(name, step.rule)
    record_model: Any = model
    booking = step.booking
    line_model: Any = (
        lines_of(kind.code, action.line_sets) if action.line_sets else None
    )
    extra_writes = (line_model,) if line_model is not None else ()
    writes = tuple(dict.fromkeys((model, *step.writes, *extra_writes)))
    if (
        not step.outside
        and not action.works_out
        and (
            step.previews
            or step.booking
            or action.reverses
            or action.line_sets
            or action.adds_lines
            or action.asks
        )
    ):
        _PREVIEWED.add((model, action.code))
    if booking is not None or step.booking:
        _BOOKS.add((model, action.code))
    if action.reverses:
        _own_right(kind, action)
        if booking is not None:
            raise ModuleRegistryError(f"{name}: a reversal's booking is not written")
        booking = Booking(kind=kind.code, reverses=True)
        written = {
            found.code
            for item in writes
            if (found := kind_of(item.__table__)) is not None  # type: ignore[attr-defined]
        }
        if missing := sorted(set(action.opens_again) - written):
            raise ModuleRegistryError(f"{name}: writes nothing of {missing}")
    elif booking is not None and booking.kind != kind.code:
        raise ModuleRegistryError(f"{name}: a record books under its own kind")
    if step.grounds and (action.runs or action.adds_lines):
        raise ModuleRegistryError(
            f"{name}: an action that runs others or makes lines takes no ground"
        )
    if action.by_rule:
        _refuse_for_rules(name, module, writes, action, step, booking)

    def find(db: Session, tenant_id: UUID, value: Act) -> Mapping[type, Any]:
        found_id = db.scalar(
            select(record_model.id).where(
                record_model.tenant_id == tenant_id,
                record_model.id == value.record_id,
            )
        )
        if found_id is None:
            raise NotFoundError("The record is not there.")
        found: dict[type, Any] = {}
        if step.also is not None:
            found.update(step.also(db, tenant_id, value.record_id))
        found[model] = [*found.get(model, ()), value.record_id]
        if line_model is not None:
            of = getattr(line_model, _declared(line_model).parent)
            found[line_model] = [
                *found.get(line_model, ()),
                *db.scalars(
                    select(line_model.id).where(
                        line_model.tenant_id == tenant_id, of == value.record_id
                    )
                ),
            ]
        return found

    def this(locked: Locked, value: Act) -> Any:
        return next(r for r in locked.all(model) if r.id == value.record_id)

    def blocked(locked: Locked, value: Act) -> ConflictError | None:
        record = this(locked, value)
        if step.later is not None and (things := step.later(locked, record)):
            return LaterFirst(things)
        if step.blocked is not None and (why := step.blocked(locked, record)):
            return ConflictError(why, code="blocked")
        return None

    def rule(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
        record = this(locked, value)
        if action.works_out is not None:  # locked: still what was shown?
            from dotmac_kernel.action_preview import confirm_worked

            confirm_worked(action.code, str(value.record_id))
        known = {*action.own_sets, *(name for name, _ in action.ask)}
        if line_model is not None:
            known.add("lines")
        if extra := sorted(set(value.values) - known):
            raise BadRequestError(f"Not part of {action.label}: {', '.join(extra)}.")
        added = [] if step.rule is None else step.rule(locked, record, value, now)
        for key, given in value.values.items():
            if key in action.own_sets:  # an answer is not the record's
                setattr(record, key, given)
        if line_model is not None:
            _write_lines(locked, line_model, action, value)
        if action.to:
            setattr(record, column, action.to)
        return list(added)

    refusals = {
        state: f"This is {state}. {action.label} needs: "
        f"{', '.join(action.from_states)}."
        for state in choices_of(model.__table__).get(column, ())  # type: ignore[attr-defined]
        if state not in action.from_states
    }
    said = step.ground_content

    return Command(
        name=name,
        module=module,
        # an outsider's action has no right of the staff's
        permission=action.right
        or next(
            kind.audience_right(said.audience, action.code)
            for said in kind.shown
            if action.code in said.actions
        ),
        action=name,
        record=model,
        find=find,
        rule=rule,
        writes=writes,
        stamp=step.stamp or (lambda _row: (None, None)),
        carried=not column and _is_act(model, action.code),
        move=None
        if not column
        else Move(
            record_id=lambda value: value.record_id,
            end=action.to or None,
            from_states=action.from_states,
            refusals=refusals,
            column=column,
        ),
        equalities=step.equalities,
        opens=step.opens,
        booking=booking,
        blocked=blocked,
        needs_reason=action.reason or action.reverses,
        person_only=step.person_only or action.reverses,
        job_only=action.job_only,
        on_report=step.on_report,
        grounds=step.grounds,
        ground_content=None
        if said is None
        else lambda locked, value: said(locked, this(locked, value)),
        ground_for=step.ground_for,
        ground_refused=step.ground_refused,
        ground_only=step.ground_only,
        then=step.then,
    )


#: Actions that ask, whose module's rule reads the answers.
_ANSWERED: set[tuple[type, str]] = set()


def _unanswered(model: type, action: Action) -> bool:
    """It asks, and nothing wired reads the answers: it can't be done."""
    held = (model, action.code)
    if _is_act(model, action.code):
        return held not in _OWN
    asked = [a for _, a in action.ask if not isinstance(a, HiddenAnswer)]
    return bool(asked) and held not in _ANSWERED and held not in _OWN


def _check_lines(
    ctx: ListContext,
    model: type,
    action: Action,
    values: Mapping[str, Any],
    errors: dict[str, FieldError],
) -> None:
    """Money on a line has no more decimals than the line's currency."""
    line_model: Any = lines_of(_declared(model).code, action.line_sets)
    for given in values.get("lines") or ():
        row: Any = ctx.db.get(line_model, given.get("id"))
        for name in action.line_sets:
            said = field_of(line_model.__table__.c[name])
            amount = given.get(name)
            if said is None or not said.currency or amount is None or row is None:
                continue
            try:
                places = currency(str(getattr(row, said.currency))).minor_units
            except MoneyError:
                errors["lines"] = FieldError(FIELD_ERROR_WORDS["no_currency"])
                continue
            if Decimal(amount) != Decimal(amount).quantize(Decimal(1).scaleb(-places)):
                errors["lines"] = FieldError(FIELD_ERROR_WORDS["not_offered"])


def _check_suggested(
    ctx: ListContext,
    model: type,
    name: str,
    asked: Suggested,
    record_id: UUID,
    values: Mapping[str, Any],
    errors: dict[str, FieldError],
) -> None:
    """Chosen from a fresh answer, with the record locked until the save."""
    table: Any = model
    ctx.db.execute(
        select(table.id)
        .where(table.tenant_id == ctx.tenant_id, table.id == record_id)
        .with_for_update()
    )
    given = values.get(name)
    chosen = given if asked.many else [given]
    if not given:
        if not asked.many or isinstance(given, list):
            errors[name] = FieldError(FIELD_ERROR_WORDS["required"])
        return
    now = {one.value for one in asked.of(ctx, record_id)}
    most = asked.most
    if isinstance(most, SettingSpec):
        most = resolve(ctx.db, most, tenant_id=ctx.tenant_id)
    if asked.many and isinstance(chosen, list):
        if len(chosen) < asked.least:
            errors[name] = FieldError(FIELD_ERROR_WORDS["required"])
            return
        if most is not None and len(chosen) > int(most):
            errors[name] = FieldError(FIELD_ERROR_WORDS["not_offered"])
            return
    if not isinstance(chosen, list) or any(one not in now for one in chosen):
        errors[name] = FieldError(FIELD_ERROR_WORDS["not_offered"])


def _linked_answers(
    action: Action, values: Mapping[str, Any]
) -> list[tuple[str, Any, str]]:
    """``(question, column's declaration, value)`` of each record chosen."""
    out = []
    for name, asked in action.ask:
        if isinstance(asked, Suggested | HiddenAnswer | FileAnswer):
            continue
        if not values.get(name):
            continue
        said = field_of(asked.column)
        if said is not None and (said.link or said.outside):
            out.append((name, said, str(values[name])))
    return out


def _may_lock(ctx: ListContext, table: Any) -> bool:
    """A lock needs a right to change some column; a table the app only reads or
    adds to is looked at again without one."""
    if ctx.db.get_bind().dialect.name != "postgresql":
        return True
    named = f"{table.schema or 'public'}.{table.name}"
    return bool(ctx.db.scalar(select(func.has_any_column_privilege(named, "UPDATE"))))


def _home_of(model: type) -> str:
    """The module whose boxes a record's questions are."""
    from dotmac_kernel.doctype_resource import _data_code

    return _data_code(_declared(model)).partition(".")[0]


def _still_offered(
    ctx: ListContext, chosen: list[tuple[str, Any, str]], home: str = ""
) -> None:
    """Asked again with each chosen record locked until the save."""
    # Both import this module.
    from dotmac_kernel.doctype_resource import _linked_data
    from dotmac_kernel.record_kind import _Links

    errors: dict[str, FieldError] = {}
    for name, said, value in chosen:
        target = said.link or said.outside.kind
        found = kind_named(target)
        choices = _Links(_linked_data(target, said), only=dict(said.only), home=home)
        known = bool(choices.named(ctx, [value]))
        if known and found is not None and _may_lock(ctx, found[1]):
            table = found[1]
            mine = (
                [table.c.tenant_id == ctx.tenant_id] if "tenant_id" in table.c else []
            )
            ctx.db.execute(
                select(table.c.id)
                .where(table.c.id == UUID(value), *mine)
                .with_for_update(read=True)
            )
            known = bool(choices.named(ctx, [value]))
        if not known:
            errors[name] = FieldError(FIELD_ERROR_WORDS["not_found"])
    if errors:
        raise FieldErrors(errors)


def _added_here(ctx: ListContext, model: type, record_id: UUID, value: Any) -> bool:
    """A file answer names only a file this person added to this record."""
    from dotmac_kernel.doctype_resource import _data_code

    road = record_files_road()
    if road is None or road.removable is None:
        return False
    try:
        file_id = UUID(str(value))
    except ValueError:
        return False
    return file_id in road.removable(ctx, _data_code(_declared(model)), record_id)


def _check_answers(
    ctx: ListContext,
    model: type,
    action: Action,
    record_id: UUID,
    values: Mapping[str, Any],
) -> None:
    """Every road's answers: given where needed, one of what may be chosen, and
    money in the record's currency."""
    # Both import this module.
    from dotmac_kernel.doctype_resource import _linked_data
    from dotmac_kernel.record_kind import _Links

    errors: dict[str, FieldError] = {}
    # a field the action writes is needed, unless it says otherwise
    for name in action.own_sets:
        # a yes/no left unticked is an answer
        if isinstance(model.__table__.c[name].type, sa.Boolean):  # type: ignore[attr-defined]
            continue
        if name not in action.optional and blank(values.get(name)):
            errors[name] = FieldError(FIELD_ERROR_WORDS["required"])
    if action.line_sets:
        _check_lines(ctx, model, action, values, errors)
    for name, asked in action.ask:
        if isinstance(asked, HiddenAnswer):
            continue  # taken out before anything else sees the answers
        if isinstance(asked, FileAnswer):
            if not values.get(name):
                if name not in action.optional:
                    errors[name] = FieldError(FIELD_ERROR_WORDS["required"])
            elif not _added_here(ctx, model, record_id, values[name]):
                errors[name] = FieldError(FIELD_ERROR_WORDS["not_found"])
            continue
        if isinstance(asked, Suggested):
            may_skip = name in action.optional
            if not (may_skip and not values.get(name)):
                _check_suggested(ctx, model, name, asked, record_id, values, errors)
            continue
        said = field_of(asked.column)
        assert said is not None
        value = values.get(name)
        if blank(value) and name not in action.optional:
            errors[name] = FieldError(FIELD_ERROR_WORDS["required"])
            continue
        if value is None or value == "":
            continue
        target = said.link or (said.outside.kind if said.outside else "")
        if target:
            choices = _Links(
                _linked_data(target, said),
                only=dict(said.only),
                home=_home_of(model),
            )
            if not choices.named(ctx, [str(value)]):
                errors[name] = FieldError(FIELD_ERROR_WORDS["not_found"])
        elif said.currency:
            row: Any = ctx.db.get(model, record_id)
            code = None if row is None else getattr(row, said.currency)
            try:
                places = currency(str(code or "")).minor_units
            except MoneyError:
                errors[name] = FieldError(FIELD_ERROR_WORDS["no_currency"])
                continue
            amount = Decimal(value)
            if amount != amount.quantize(Decimal(1).scaleb(-places)):
                errors[name] = FieldError(FIELD_ERROR_WORDS["not_offered"])
    if errors:
        raise FieldErrors(errors)
    _ask_record_check(ctx, model, action, record_id, values)


#: A record's own check, by its model, as its resource composes it.
_CHECKS: dict[type, Callable[[ListContext, UUID, Mapping[str, Any]], None]] = {}


def set_record_check(
    model: type, check: Callable[[ListContext, UUID, Mapping[str, Any]], None]
) -> None:
    _CHECKS[model] = check


def _ask_record_check(
    ctx: ListContext,
    model: type,
    action: Action,
    record_id: UUID,
    values: Mapping[str, Any],
) -> None:
    """What a change of the form asks of the record, for the fields this step
    writes. Never of a step that takes something back or ends it: one marked
    ``even_off``, a reversal, or a step into a status nothing leaves."""
    check = _CHECKS.get(model)
    written = {
        name: values[name] for name in action.own_sets if not blank(values.get(name))
    }
    if check is None or not written or action.even_off or action.reverses:
        return
    life = _declared(model).lifecycle
    if action.to and not any(action.to in a.from_states for a in life.actions):
        return
    check(ctx, record_id, written)


#: (kind, action) to the command that carries it out.
_WIRED: dict[tuple[str, str], Command] = {}
_OFFERED: dict[tuple[type, str], Callable[[ListContext], bool]] = {}


def offered_now(model: type, code: str, ctx: ListContext) -> bool:
    """Whether the module offers this action to this organisation."""
    said = _OFFERED.get((model, code))
    return said is None or said(ctx)


def actions_of(
    model: type, *, module: ModuleManifest, steps: Mapping[str, Step] | None = None
) -> dict[str, Command]:
    """One command for each declared action, by its code."""
    kind = _declared(model)
    given = dict(steps or {})
    declared = {a.code for a in kind.record_actions}
    if unknown := sorted(set(given) - declared):
        raise ModuleRegistryError(f"{kind.code} declares no action {unknown}")
    table = model.__table__  # type: ignore[attr-defined]
    for action in kind.record_actions:
        for name, asked in action.ask:
            if not isinstance(asked, HiddenAnswer):
                continue
            column = table.c.get(asked.into.key)
            said = None if column is None else field_of(column)
            if asked.into.class_ is not model or said is None or not said.secret:
                raise ModuleRegistryError(
                    f"{kind.code}.{action.code}: {name!r} goes into a hidden value "
                    "of its own record"
                )
    built = {
        a.code: _command(model, module, kind, a, given.get(a.code, Step()))
        for a in kind.record_actions
    }
    _OFFERED.update(
        ((model, code), step.offered)
        for code, step in given.items()
        if step.offered is not None
    )
    _ANSWERED.update(
        (model, a.code)
        for a in kind.record_actions
        if a.ask and given.get(a.code, Step()).rule is not None
    )
    for code, command in built.items():
        before = _WIRED.get((kind.code, code))
        if before is not None and before.module.code != module.code:
            raise ModuleRegistryError(f"{command.name}: another module wired it")
        _WIRED[(kind.code, code)] = command
    return built


def wired_commands() -> tuple[Command, ...]:
    """Every wired action's command, for an application's start."""
    return tuple(_WIRED.values())


def _is_act(model: type, code: str) -> bool:
    return any(a.code == code for a in _declared(model).acts)


def _found(model: type, kind: Kind, code: str) -> Command | None:
    """What a module wired; otherwise, for a plain kind, the definition's own."""
    command = _WIRED.get((kind.code, code))
    if command is not None:
        return command
    owner = owner_of(kind)
    action = next((a for a in kind.record_actions if a.code == code), None)
    if owner is None or action is None:
        return None
    command = _command(model, owner, kind, action, Step())
    _WIRED[(kind.code, code)] = command
    return command


def _wired(model: type, code: str) -> Command:
    command = _found(model, _declared(model), code)
    if command is None:
        raise NotFoundError("There is no such action.")
    return command


def _declared_for(kind: Kind, audience: str) -> tuple[str, ...]:
    return next((s.actions for s in kind.shown if s.audience == audience), ())


def _theirs(ctx: ListContext, model: type, record_id: UUID, code: str) -> None:
    """Refused as not there unless the asker's audience sees this record and may
    do ``code`` on it."""
    kind = _declared(model)
    person: Any = signed_in_person(ctx.db)
    record_model: Any = model
    viewer = Viewer(person.id, ctx.can, ctx.audience, db=ctx.db)
    said = next(s for s in kind.shown if s.audience == ctx.audience)
    seen = _ids_to_act(
        kind.code, TenantScope(ctx.tenant_id), viewer, said.need_for(code)
    )
    if seen is None or not ctx.db.scalar(
        select(record_model.id).where(
            record_model.tenant_id == ctx.tenant_id,
            record_model.id == record_id,
            *(record_model.id.in_(ids) for ids in seen),
        )
    ):
        raise NotFoundError("The record is not there.")


def _for_asker(
    ctx: ListContext, model: type, command: Command, code: str, record_id: UUID
) -> Command:
    """The command as this person may ask it. Staff: as it is. Anyone else: only
    an action their audience is given, under their own right, on a record that is
    theirs, seen again once it is locked."""
    if ctx.audience == STAFF:
        return command
    kind = _declared(model)
    person: Any = signed_in_person(ctx.db)
    if (
        code not in _declared_for(kind, ctx.audience)
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
    ):
        raise NotFoundError("There is no such action.")
    theirs = partial(_theirs, ctx, model, record_id, code)

    # Before anything answers, so another's record is never told apart.
    theirs()

    def blocked(locked: Locked, value: Any) -> ConflictError | None:
        # imported here: the resources are built on the actions
        from dotmac_kernel.doctype_resource import lock_named

        lock_named(ctx, model, record_id)
        theirs()
        return None if command.blocked is None else command.blocked(locked, value)

    return replace(
        command,
        permission=kind.audience_right(ctx.audience, code),
        blocked=blocked,
    )


def _hidden_answers(
    model: type, action: Action, values: dict[str, Any]
) -> list[tuple[str, str]]:
    """``(column, value)`` of each hidden answer, taken out of ``values`` so that
    no fingerprint, rule, refusal or log ever holds it."""
    from dotmac_kernel.doctype_resource import refused_secret

    out: list[tuple[str, str]] = []
    errors: dict[str, FieldError] = {}
    for name, asked in action.ask:
        if not isinstance(asked, HiddenAnswer):
            continue
        value = str(values.pop(name, "") or "")
        if not value.strip():
            if name not in action.optional:
                errors[name] = FieldError(FIELD_ERROR_WORDS["required"])
        elif refused_secret(value):
            errors[name] = FieldError(FIELD_ERROR_WORDS["not_offered"])
        else:
            out.append((asked.into.key, value))
    if errors:
        raise FieldErrors(errors)
    return out


def _sealing(
    model: type, command: Command, record_id: UUID, given: list[tuple[str, str]]
) -> Command:
    """The command, with the hidden answers sealed into the record it locked."""

    def rule(locked: Locked, value: Any, now: datetime) -> Sequence[Any]:
        added = command.rule(locked, value, now)
        record = next(r for r in locked.all(model) if r.id == record_id)
        for column, plain in given:
            put_secret(record, column, plain)
            said = field_of(model.__table__.c[column])  # type: ignore[attr-defined]
            assert said is not None
            setattr(record, said.changed, now)
        return added

    return replace(command, rule=rule)


def _asked_again(
    ctx: ListContext,
    command: Command,
    chosen: list[tuple[str, Any, str]],
    home: str,
) -> Command:
    """The command, with what was chosen looked at once more after its lock."""

    def blocked(locked: Locked, value: Any) -> ConflictError | None:
        _still_offered(ctx, chosen, home)
        return None if command.blocked is None else command.blocked(locked, value)

    return replace(command, blocked=blocked)


def carry_out(
    ctx: ListContext,
    model: type,
    code: str,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """Carry out the declared action ``code`` of one record, once. The same call
    for a page, the API, an import and an automation; the caller's transaction
    saves. Refusals are those of `commands.run_command`."""
    typed = dict(values or {})
    answers = typed.pop("asked", None)
    new_lines = typed.pop("new_lines", None)
    declared = _declared(model).record_actions
    asked_for = next((a for a in declared if a.code == code), None)
    given = [] if asked_for is None else _hidden_answers(model, asked_for, typed)
    act = Act(record_id, reason, day, typed)
    if any(
        item.code == code and without_its_module(item)
        for item in _declared(model).record_actions
    ):
        raise NotFoundError("There is no such action.")
    # "not offered" refuses on this road too: automations and other modules
    if not offered_now(model, code, ctx):
        raise NotFoundError("There is no such action.")
    if column := _declared(model).row_right:
        row: Any = ctx.db.get(model, record_id)
        if row is None or not ctx.can(getattr(row, column) or ""):
            raise NotFoundError("The record is not there.")
    make = _MAKES.get((model, code))
    held = _TAKEN.get()
    if make is not None and held is None:
        raise ForbiddenError("The file is taken on the record's page.")
    if ctx.audience == STAFF and _is_act(model, code):
        raise NotFoundError("There is no such action.")
    command = _wired(model, code)
    own = _OWN.get((command.record, code))
    command = _for_asker(ctx, model, command, code, record_id)
    action = next(a for a in _declared(model).record_actions if a.code == code)
    if _unanswered(model, action):
        raise NotFoundError("There is no such action.")
    if own is not None and own.first is not None:  # before the record is locked
        own.first(ctx, record_id)
    _check_answers(ctx, model, action, record_id, act.values)
    chosen = _linked_answers(action, act.values)
    if chosen and (own is None or own.inside):
        command = _asked_again(ctx, command, chosen, _home_of(model))
    if given:
        command = _sealing(model, command, record_id, given)
    if ctx.audience != STAFF:
        # The date something is booked on is the organisation's to choose, and a
        # module's own command is the staff's.
        if day is not None:
            raise ForbiddenError("Only staff choose the date.")
        if own is not None:
            if ctx.audience not in own.audiences:
                raise NotFoundError("There is no such action.")
            _lock_theirs(ctx, model, command, record_id, key, code)
    if new_lines and not action.adds_lines:
        raise BadRequestError(f"{action.label} makes no lines.")
    # the lines and the command stand or fall together
    with (
        pressing(
            (_declared(model).code, code, record_id),
            marked=bool(action.even_off or action.reverses),
            reported=command.on_report and key.kind == "message",
            named=partial(
                named_by_a_need,
                _declared(model).code,
                code,
                f"{_declared(model).code}.{code}"
                if (wired := _WIRED.get((_declared(model).code, code))) is None
                else wired.name,
            ),
        ),
        conflict_savepoint(ctx.db) if action.adds_lines else nullcontext(),
        # last, so its flush is inside the others
        chosen_by_person(ctx, (typed, new_lines)),
    ):
        if action.adds_lines:
            from dotmac_kernel.doctype_resource import add_lines

            add_lines(ctx, model, action.added_fields, record_id, new_lines, key.value)
        if own is not None and own.inside:
            command = _by_its_function(
                ctx, model, command, own, record_id, key, reason, day, act.values
            )
            answer = run_command(ctx, command, act, key)
        elif own is None and action.runs:
            answer = asked_actions.carry(
                ctx, model, action, record_id, command, act, key, answers, day
            )
        elif own is None:
            if answers:
                raise BadRequestError(f"{action.label} asks nothing of another record.")
            answer = run_command(ctx, command, act, key)
        else:
            if chosen:
                _still_offered(ctx, chosen, _home_of(model))
            # the module's own command; it asks every right its parts ask
            answer = own.run(
                ctx, record_id, key=key, reason=reason, day=day, values=act.values
            )
    if answer.outcome == DONE:  # not for a repeat of the same request
        if make is not None and held is not None:
            held.append(make(ctx, record_id, act.values))
        if given:
            from dotmac_kernel.doctype_resource import tell_secret_written

            for column, _ in given:
                tell_secret_written(ctx, model, record_id, column)
        _tell_after(ctx, model, code, answer.record_id, key)
    return answer


def _tell_after(
    ctx: ListContext, model: type, code: str, record_id: UUID, key: Key
) -> None:
    """What follows a done action: automations, messages."""
    for observer in (*_AFTER, *followers("action")):
        follow_up(
            ctx.db,
            ctx.tenant_id,
            f"{_declared(model).code}: {code}",
            partial(observer, ctx, model, code, record_id, key),
            record_id=record_id,
            record_type=getattr(model, "__table__").fullname,  # noqa: B009
        )


def carry_on_ground(
    ctx: ListContext,
    model: type,
    code: str,
    record_id: UUID,
    run_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """The declared action ``code``, on the ground it names, without its right:
    for the owner's own code after a decision (`commands.Ground`). Refused for
    an action its module carries out itself or that runs others, so nothing of
    it is left out without a word."""
    command = _wired(model, code)
    action = next(a for a in _declared(model).record_actions if a.code == code)
    if (
        not command.grounds
        or (command.record, code) in _OWN
        or (model, code) in _MAKES
        or action.runs
        or action.adds_lines
        or ctx.audience != STAFF
    ):
        raise ForbiddenError("This is not carried out on a decision.")
    act = Act(record_id, reason, day, dict(values or {}))
    _check_answers(ctx, model, action, record_id, act.values)
    ground = Ground(command.grounds[0], run_id)
    answer = run_command(ctx, command, act, key, ground=ground)
    if answer.outcome == DONE:
        _tell_after(ctx, model, code, answer.record_id, key)
    return answer


def runs_on_the_road(model: type, code: str) -> bool:
    """Whether another action may run this one: a command of the road, with no
    module's own command in its place."""
    command = _found(model, _declared(model), code)
    elsewhere = (model, code) in _OWN or (model, code) in _MAKES
    elsewhere = elsewhere or any(
        a.code == code and a.adds_lines for a in _declared(model).record_actions
    )
    return command is not None and not elsewhere


def lock_rows(model: type, code: str, ctx: ListContext, ids: Sequence[str]) -> None:
    """Every chosen row of a booking run, locked first and in the one order: the
    rows then run one by one and two people's presses don't stop each other."""
    command = _wired(model, code)
    calls = [
        (command, Act(UUID(record_id)), Key("form", f"lock:{record_id}"))
        for record_id in ids
    ]
    lock_together(ctx, calls)


def check_given() -> None:
    """At start: what an action hands over (a file, a value shown once) can't be
    previewed, also where the preview was declared after it was given."""
    for model, code in sorted(_MAKES, key=lambda pair: pair[1]):
        if previewable(model, code):
            raise ModuleRegistryError(f"{code}: what it hands over can't be previewed")


def check_bulk(valued: Collection[str]) -> None:
    """At start: an action over ticked rows moves no money or stock. ``valued``
    names the tables the modules declare as holding either."""
    for (_, code), command in sorted(_WIRED.items()):
        model: Any = command.record
        kind = _declared(model)
        action = next((a for a in kind.lifecycle.actions if a.code == code), None)
        if action is None or not action.bulk:
            continue
        own = _OWN.get((model, code))
        written = {
            m.__table__.name  # type: ignore[attr-defined]
            for m in command.writes
            if m is not model
        }
        never = (
            action.reverses
            or (model, code) in _MAKES
            or any(isinstance(asked, HiddenAnswer) for _, asked in action.ask)
        )
        books = (model, code) in _BOOKS or (own is not None and own.moves_value)
        if action.books_in_bulk:
            # a module's own command locks what it likes: its rows can't be
            # taken first in one order, so it stays one by one
            if (
                never
                or not books
                or own is not None
                # another module's rows aren't locked first: each row would fail
                or action.runs
                or not previewable(model, code)
            ):
                raise ModuleRegistryError(
                    f'{kind.code}.{code}: bulk="booking" is for an action that '
                    "books and can be shown first; reversals stay one by one"
                )
        elif never or books or previewable(model, code) or written & set(valued):
            raise ModuleRegistryError(
                f"{kind.code}.{code}: what books, moves money or stock, writes "
                "lines, takes a secret or gives a file is done one at a time"
            )


def has_own(model: type, code: str) -> bool:
    return (model, code) in _OWN


def asked_call(
    ctx: ListContext,
    model: type,
    code: str,
    record_id: UUID,
    values: Mapping[str, Any],
    day: date | None,
) -> tuple[Command, Act]:
    """The command and input of one asked action, judged as if asked itself."""
    action = next(a for a in _declared(model).record_actions if a.code == code)
    command = _wired(model, code)
    act = Act(record_id, "", day, dict(values))
    _check_answers(ctx, model, action, record_id, act.values)
    if chosen := _linked_answers(action, act.values):
        command = _asked_again(ctx, command, chosen, _home_of(model))
    return command, act


def asked_command(ctx: ListContext, model: type, code: str, record_id: UUID) -> Command:
    """For a module's own command (`carried_by`): the declared action's command
    as this asker may run it, the same as `carry_out` takes. Staff: as it is.
    A named audience: under their own right, on a record that is theirs."""
    return _for_asker(ctx, model, _wired(model, code), code, record_id)


def _lock_theirs(
    ctx: ListContext,
    model: type,
    command: Command,
    record_id: UUID,
    key: Key,
    code: str,
) -> None:
    """Before a module's own command runs for someone who is not staff: their
    audience's right to the action, and the record locked and seen to be theirs
    once more. The lock lasts until the save."""
    if not _permitted(ctx, command, _signed_in(ctx, key)):
        raise ForbiddenError("You do not have the right to do this.")
    record_model: Any = model
    ctx.db.execute(
        select(record_model.id)
        .where(record_model.tenant_id == ctx.tenant_id, record_model.id == record_id)
        .with_for_update()
    )
    # the rows that make it theirs can't end before the save; here, so as not
    # to import in a circle
    from dotmac_kernel.doctype_resource import lock_named

    lock_named(ctx, model, record_id)
    _theirs(ctx, model, record_id, code)


#: Models a command writes; a function where a partner bound later adds to them.
Writes = Sequence[type[Base]] | Callable[[], Sequence[type[Base]] | None]


@dataclass(frozen=True, slots=True)
class _Own:
    run: Callable[..., Answer]
    why_not: Callable[[ListContext, UUID, Callable[[], str | None]], str | None] | None
    moves_value: bool
    audiences: frozenset[str] = frozenset()
    previews: bool = False
    inside: bool = False
    also_locks: tuple[str, ...] = ()
    first: Callable[[ListContext, UUID], None] | None = None
    writes: Writes = ()

    def written(self) -> Sequence[type[Base]] | None:
        """``None`` where it doesn't say."""
        return (self.writes() if callable(self.writes) else self.writes) or None


def _by_its_function(
    ctx: ListContext,
    model: type,
    command: Command,
    own: _Own,
    record_id: UUID,
    key: Key,
    reason: str,
    day: date | None,
    values: Mapping[str, Any],
) -> Command:
    """The command, with the module's function as its rule."""

    def rule(locked: Locked, value: Any, now: datetime) -> Sequence[Any]:
        own.run(
            ctx,
            record_id,
            key=key,
            reason=reason,
            day=day,
            values=values,
        )
        return ()

    money = {t.table.rpartition(".")[2] for t in command.module.money_tables}
    table = model.__tablename__  # type: ignore[attr-defined]
    changed = replace(command, rule=rule, loads=table not in money)
    if not own.also_locks:
        return changed

    def find(db: Any, tenant_id: UUID, value: Any) -> dict[type, set[UUID]]:
        found = {m: set(ids) for m, ids in command.find(db, tenant_id, value).items()}
        for name in own.also_locks:
            if other := values.get(name):
                found.setdefault(model, set()).add(UUID(str(other)))
        return found

    return replace(changed, find=find)


def books(model: type, code: str) -> bool:
    """Whether the declared action books or reverses: an entry, what follows in
    its ``then``, or a module's own command that moves value."""
    command = _WIRED.get((_declared(model).code, code))
    action = next(a for a in _declared(model).record_actions if a.code == code)
    own = _OWN.get((model, code))
    return (
        action.reverses
        or (own is not None and own.moves_value)
        or (
            command is not None
            and bool(command.booking or command.more_bookings or command.then)
        )
    )


def check_even_off() -> None:
    """At start: a step that a need names and that books or ends something says
    ``even_off``, yes or no: code may press it with something missing."""
    kinds = {kind.code: (kind, model) for kind, model in kinds_by_table().values()}
    for declared, _ in list(kinds.values()):
        for need in declared.must:
            if need.checked_in_code:  # its own check says what code gets
                continue
            for named in need.at:
                at, code = (declared.code, named)
                if "." in named:
                    _, at, code = named.split(".")
                if at not in kinds:
                    continue  # its module isn't here
                kind, of = kinds[at]
                action = next((a for a in kind.record_actions if a.code == code), None)
                if action is None or action.reverses or action.even_off is not None:
                    continue
                ends = bool(action.to) and not any(
                    action.to in a.from_states for a in kind.lifecycle.actions
                )
                if ends or books(of, code) or moves_value(of, code):
                    raise ModuleRegistryError(
                        f"{declared.code}: a need names {at}.{code}, which books "
                        "or ends something: it says even_off=True or False"
                    )


def check_statuses() -> list[str]:
    """At start: ``follows`` and ``may_start`` are never for money. Returns what
    moves or is booked beside a plain press, for the log."""
    found = [
        f"{command.name}: then" for _, command in sorted(_WIRED.items()) if command.then
    ]
    for kind, model in kinds_by_table().values():
        follows = [a for a in kind.lifecycle.actions if a.follows]
        if not follows and not kind.lifecycle.may_start:
            continue
        owner = owner_of(kind)
        if owner is None:  # its module isn't composed: nothing moves it
            continue
        table = model.__tablename__  # type: ignore[attr-defined]
        if table in rule_closed(owner):
            raise ModuleRegistryError(
                f"{kind.code}: follows and may_start are not for money, approvals, "
                "banking or payroll"
            )
        if kind.lifecycle.may_start:
            found.append(f"{kind.code}: may start {list(kind.lifecycle.may_start)}")
        for action in follows:
            if books(model, action.code):
                raise ModuleRegistryError(
                    f"{kind.code}.{action.code}: follows is not for a step that books"
                )
            found.append(f"{kind.code}.{action.code}: follows {list(action.follows)}")
    return found


#: The road's own commands that are previewed, with what each declares it writes.
_PREVIEWED: set[tuple[type, str]] = set()
_BOOKS: set[tuple[type, str]] = set()


def previewed_actions() -> tuple[tuple[type, str, tuple[str, ...], bool], ...]:
    """``(model, action, asked commands, books)`` of every previewed action."""
    out = []
    for model, code in set(_PREVIEWED) | set(_OWN):
        if not previewable(model, code):
            continue
        action = next(a for a in _declared(model).record_actions if a.code == code)
        own = _OWN.get((model, code))
        books = (
            (model, code) in _BOOKS
            or action.reverses
            or (own is not None and own.moves_value)
        )
        out.append((model, code, action.asks, books))
    return tuple(out)


def tables_written(model: type, code: str) -> tuple[Any, ...] | None:
    """The tables this action and the commands it asks declare they write;
    ``None`` where one is a module's own command that says none."""
    found: list[type] = []
    asked_steps = [(model, code)]
    action = next(a for a in _declared(model).record_actions if a.code == code)
    for asked in action.asks:
        module, kind_code, action_code = asked.split(".")
        item = asked_actions.resource_of(module, kind_code)
        if item is None:  # its module isn't composed: the action isn't offered
            continue
        if action_code != asked_actions.CREATE:
            asked_steps.append((item.model, action_code))
        elif item.own[0] and not item.create_writes:
            return None
        else:
            lines = (one.model for one in item.lines)
            found += item.create_writes or (item.model, *lines)
    for of, step in asked_steps:
        command = _WIRED.get((_declared(of).code, step))
        own = _OWN.get((of, step))
        said = None if own is None else own.written()
        if command is None or (own is not None and said is None):
            return None
        found += (*command.writes, *(said or ()))
    return tuple(dict.fromkeys(one.__table__ for one in found))  # type: ignore[attr-defined]


def previewable(model: type, code: str) -> bool:
    """Whether this action is shown before it is done: one that books, writes
    lines or asks another module. A module's own command says so itself."""
    if any(
        a.code == code and a.works_out is not None
        for a in model.__kind__.lifecycle.actions
    ):
        return False  # its answer is worked out, not tried
    own = _OWN.get((model, code))
    return (model, code) in _PREVIEWED if own is None else own.previews


_OWN: dict[tuple[type, str], _Own] = {}


@dataclass(frozen=True, slots=True)
class GivenFile:
    """A file an action hands to the person who did it. It is kept nowhere."""

    name: str
    content_type: str
    body: bytes


@dataclass(frozen=True, slots=True)
class ShownOnce:
    """A value an action shows to the person who did it: a new key, a one-time
    code. In the answer to that post and nowhere else: not in history, a log, an
    address or a second load. Given by ``gives_file`` or ``give``."""

    label: str
    value: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class OutsidePage:
    """A page outside to send the person on to, shown as a button with the name
    of where it leads. Made by `outside_page` only."""

    name: str
    url: str = field(repr=False)


#: ``(db, tenant_id, url)``: the name of the connection that gave this address,
#: or None.
#: ``(db, tenant_id, url)``, and the delivery that was answered where the caller
#: knows it, so that only that one is read.
AddressRoad = Callable[..., "str | None"]

_ADDRESSES: list[AddressRoad] = []


def install_outside_addresses(road: AddressRoad) -> None:
    """For the module that holds the outside connections."""
    if road not in _ADDRESSES:
        _ADDRESSES.append(road)


def outside_page(
    db: Session, tenant_id: UUID, url: str, delivery_id: UUID | None = None
) -> OutsidePage:
    """The button to ``url``, only where a connection gave that very address:
    never one typed into a question, or sent by the person themselves."""
    if url.startswith("https://"):
        for road in _ADDRESSES:
            known = () if delivery_id is None else (delivery_id,)
            if name := road(db, tenant_id, url, *known):
                return OutsidePage(name, url)
    raise ConflictError("That address did not come from a connection.")


_MAKES: dict[tuple[type, str], Callable[..., GivenFile | ShownOnce]] = {}
_TAKEN: ContextVar[list[GivenFile | ShownOnce | OutsidePage] | None] = ContextVar(
    "taken", default=None
)


def gives_file(
    model: type,
    code: str,
    make: Callable[[ListContext, UUID, Mapping[str, Any]], GivenFile | ShownOnce],
) -> None:
    """The action ``code``'s outcome is a file: ``make(ctx, record_id, values)``,
    built in the same save and handed back once, in the answer to the post that
    did it. The action keeps its own right, reason and line in history. It has no
    address, a repeat of the post gives no file, and no other road (API, rows,
    import, automation, another action) carries it out."""
    command = _wired(model, code)
    if previewable(model, code):
        raise ModuleRegistryError(f"{command.name}: a file can't be previewed")
    _MAKES[(model, code)] = make


def give(code: str, build: Callable[[], GivenFile | ShownOnce | OutsidePage]) -> None:
    """From a plain action's command: what ``build()`` makes is the answer to
    the post. Refused on a road that takes no file (the API, rows, a rule)."""
    from dotmac_kernel.list_action import ActionForbidden

    held = _TAKEN.get()
    if held is None:
        raise ActionForbidden(code)
    made = build()
    if isinstance(made, ShownOnce) and MAY_SHOW_ONCE.get() is False:
        raise ActionForbidden(code)  # its declaration has to say shows_once
    held.append(made)


def give_if_shown(code: str, label: str, value: str) -> None:
    """A value for whoever pressed, where this road can show one: the staff page
    of an action that says ``shows_once``. Elsewhere it is shown to nobody."""
    if _TAKEN.get() is not None and MAY_SHOW_ONCE.get() is not False:
        give(code, lambda: ShownOnce(label, value))


@contextmanager
def taking() -> Iterator[list[GivenFile | ShownOnce | OutsidePage]]:
    """Around the staff page's post: where the file of the action lands."""
    held: list[GivenFile | ShownOnce | OutsidePage] = []
    token = _TAKEN.set(held)
    try:
        yield held
    finally:
        _TAKEN.reset(token)


def carried_by(
    model: type,
    code: str,
    run: Callable[..., Answer],
    *,
    why_not: (
        Callable[[ListContext, UUID, Callable[[], str | None]], str | None] | None
    ) = None,
    moves_value: bool = True,
    audiences: Sequence[str] = (),
    previews: bool = False,
    outside: bool = False,
    inside: bool = False,
    also_locks: Sequence[str] = (),
    first: Callable[[ListContext, UUID], None] | None = None,
    writes: Writes = (),
) -> None:
    """The declared action ``code`` is carried out by the module's own command,
    for one that is more than one command of the road: a receipt and its stock.
    From then on page, API, bulk and automation go by it and nothing beside it.

    ``run(ctx, record_id, *, key, reason, day, values)`` asks every right of
    what it does, saves all or nothing and returns the record's answer (its
    signature says ``-> Answer``, or the start refuses it); it does not call
    `carry_out`. ``why_not(ctx, record_id, plain)`` says why it can't be done now,
    where ``plain()`` is the road's own judgement. ``moves_value``:
    it moves money or stock, so no rule carries it out.

    It is the staff's unless ``audiences`` names others, and only an audience the
    kind is ``shown_to`` with this action. The kernel asks their right and locks
    a record that is theirs before ``run``; ``run`` judges ``ctx.audience`` and
    gives them nothing that is staff's (another day, a price, another record).

    ``previews``: it may be run and rolled back to show what it does, so all it
    writes is rows; ``writes`` then names every model it writes itself, for the
    start to check that each has a history (without one the preview is refused).
    What the ledger writes for it, the ledger says. ``outside``: it writes files
    or calls out; never both.

    ``inside``: ``run`` writes the status itself and is run as the rule of the
    action's own command (its right, lock, from and to, once per press, audit
    line); the command then checks that the right status stands. Its answer is
    not used. ``also_locks`` (with ``inside``): linked answers naming other
    records of this kind that ``run`` changes; they are locked together with
    this one, in id order, so two such presses can't wait on each other.

    ``first(ctx, record_id)``: rows that others take before this record's (the
    subscription before its change request). It is called before anything locks
    the record, on the page and on every other road. It only reads and holds."""
    if previews and outside:
        raise ModuleRegistryError(
            f"{model.__name__} {code}: writes outside, so it can't be previewed"
        )
    command = _wired(model, code)
    if _is_act(model, code) and (not audiences or inside or previews):
        raise ModuleRegistryError(
            f"{command.name}: an outsider's action names who does it, and its "
            "function carries it out"
        )
    if command.grounds:  # a ground runs the command alone, not this function
        raise ModuleRegistryError(
            f"{command.name}: carried by its module's function, so it takes no ground"
        )
    hidden = any(
        isinstance(asked, HiddenAnswer)
        for action in _declared(model).record_actions
        if action.code == code
        for _, asked in action.ask
    )
    if hidden:  # the road seals them; a module's own command would not get them
        raise ModuleRegistryError(f"{command.name}: a hidden answer goes by the road")
    kind = _declared(model)
    if moves_value and any(a.code == code and a.by_rule for a in kind.record_actions):
        raise ModuleRegistryError(f"{command.name}: no rule may run what moves value")
    if (command.record, code) in _OWN:
        raise ModuleRegistryError(f"{command.name}: already carried by a command")
    if not inside and stated_result(run) != "Answer":
        raise ModuleRegistryError(
            f"{command.name}: {named_function(run)} carries it out and doesn't "
            "say it returns the record's Answer"
        )
    if inside:
        action = next(a for a in kind.record_actions if a.code == code)
        if not action.to or action.runs or action.adds_lines:
            raise ModuleRegistryError(
                f"{command.name}: inside=True is for a function that moves the "
                "status and nothing the definition runs itself"
            )
    if not inside and any(
        a.code == code and a.job_only for a in kind.lifecycle.actions
    ):
        raise ModuleRegistryError(  # only the command's road asks for the job
            f"{command.name}: a job's step is carried out inside=True"
        )
    if also_locks:
        asked = next(a for a in kind.record_actions if a.code == code).ask
        if not inside or set(also_locks) - {name for name, _ in asked}:
            raise ModuleRegistryError(
                f"{command.name}: also_locks names answers of an inside action"
            )
    if unknown := [a for a in audiences if code not in _declared_for(kind, a)]:
        raise ModuleRegistryError(
            f"{command.name}: {kind.code} does not show this action to {unknown}"
        )
    _OWN[(command.record, code)] = _Own(
        run,
        why_not,
        moves_value,
        frozenset(audiences),
        previews,
        inside,
        tuple(also_locks),
        first,
        writes,
    )


def take_first(ctx: ListContext, model: type, code: str, record_id: UUID) -> None:
    """Hold what the action's module takes before the record (``carried_by``)."""
    own = _OWN.get((model, code))
    if own is not None and own.first is not None:
        own.first(ctx, record_id)


def moves_value(model: type, code: str) -> bool:
    """Whether the module's own command for this action moves money or stock."""
    own = _OWN.get((model, code))
    return own is not None and own.moves_value


Observer = Callable[[ListContext, type, str, UUID, Key], None]
_AFTER: list[Observer] = []


def after_action(observer: Observer) -> None:
    """``observer(ctx, model, action, record_id, key)`` is called when an action
    was done, in the same transaction. It never stops the action: what it cannot
    do is undone on its own and shown on the health page as not done."""
    if observer not in _AFTER:
        _AFTER.append(observer)


def without_its_module(action: Any) -> bool:
    """An action that says ``needs=True`` and asks a module that isn't running."""
    if not action.needs:
        return False
    try:
        running = loaded_modules().codes
    except ContributionError:  # nothing composed: a test of the definition
        return False
    return any(asked.split(".", 1)[0] not in running for asked in action.asks)


def _asked_why_not(
    ctx: ListContext, model: type, action: Action, record_id: UUID
) -> str | None:
    if not asked_actions.rights(ctx, action):
        return "You do not have the right to everything this does."
    record = ctx.db.get(model, record_id)
    try:
        for _, said in action.runs:
            asked_actions.targets(ctx, model, record, said)
    except ConflictError as refusal:
        return str(refusal)
    return None


def offers(ctx: ListContext, model: type, record_id: UUID) -> list[Offer]:
    """Each wired action of one record, with why it cannot be done now."""
    found = []
    kind = _declared(model)
    mine = kind.lifecycle.actions if ctx.audience == STAFF else kind.record_actions
    for action in mine:
        command = _found(model, kind, action.code)
        if (
            command is None
            or action.job_only  # offered to nobody
            or command.ground_only
            or without_its_module(action)
            or _unanswered(model, action)
            or (
                ctx.audience != STAFF
                and action.code not in _declared_for(kind, ctx.audience)
            )
        ):
            continue
        own = _OWN.get((command.record, action.code))
        if (
            own is not None
            and ctx.audience != STAFF
            and ctx.audience not in own.audiences
        ):
            continue
        command = _for_asker(ctx, model, command, action.code, record_id)
        plain = partial(why_not, ctx, command, Act(record_id))
        said = (
            plain()
            if own is None or own.why_not is None
            else own.why_not(ctx, record_id, plain)
        )
        if said is None and action.runs:
            said = _asked_why_not(ctx, model, action, record_id)
        found.append(Offer(action.code, action.label, command.needs_reason, said))
    return found


__all__ = [
    "Act",
    "Later",
    "LaterFirst",
    "Offer",
    "Step",
    "Writes",
    "actions_of",
    "after_action",
    "asked_command",
    "books",
    "carried_by",
    "carry_on_ground",
    "check_statuses",
    "carry_out",
    "moves_value",
    "names_of",
    "wired_commands",
    "offers",
    "previewable",
    "ShownOnce",
    "OutsidePage",
    "install_outside_addresses",
    "outside_page",
    "without_its_module",
    "give_if_shown",
    "take_first",
]
