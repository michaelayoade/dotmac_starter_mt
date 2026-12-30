"""The commands an action asks of other records, run by the kernel.

``asks={"module.kind.action": asked(on="reference", fill={...})}`` runs that
action on the record the reference names, on each line's with ``on="lines.x"``;
``asks={"module.kind.create": asked(fill={...})}`` makes a new record by the
asked kind's own create. Each keeps its own right, questions and refusals, and
all are saved or none. ``fill`` answers the asked questions from this record's
fields; the rest are asked on one screen with the action's own.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import select

from dotmac_kernel.commands import DONE, Answer, Command, Key, run_together
from dotmac_kernel.contributions import loaded_modules
from dotmac_kernel.doctype import (
    LINES,
    Action,
    Asked,
    field_of,
    kind_named,
    kind_of,
    kinds_by_table,
    lines_of,
)
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.list_action import ActionRefused, FieldErrors
from dotmac_kernel.lists import FIELD_ERROR_WORDS, ActionField, ListContext
from dotmac_kernel.modules import ModuleRegistryError
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import STAFF

CREATE = "create"
#: The prefix a record's own field has among an action's boxes.
_SETS = "set__"


def resource_of(module: str, kind_code: str) -> Any:
    from dotmac_kernel.doctype_resource import all_resources

    for item in all_resources():
        if item.code.split(".")[0] == module and item.model.__kind__.code == kind_code:
            return item
    return None


def _declared_action(item: Any, code: str) -> Action | None:
    steps = item.model.__kind__.lifecycle.actions
    return next((one for one in steps if one.code == code), None)


def _form_fields(item: Any, code: str) -> tuple[ActionField, ...]:
    """The boxes of the asked kind's create form or action."""
    spec = item.kind.declared.spec
    try:
        return tuple(spec.action(code).fields)
    except KeyError:
        return ()


def unfilled(command: str, said: Asked) -> tuple[Any, tuple[ActionField, ...]]:
    """The asked resource and the boxes this action doesn't answer itself."""
    module, kind_code, code = command.split(".")
    item = resource_of(module, kind_code)
    if item is None:
        return None, ()
    given = {name for name, _ in said.fill}
    fields = tuple(
        one
        for one in _form_fields(item, code)
        if one.name.removeprefix(_SETS) not in given
    )
    return item, fields


def _columns(model: Any, said: Asked) -> tuple[Any, tuple[str, ...], bool]:
    """The model the references stand on, their names, and whether per line."""
    per_line = any(name.startswith(LINES) for name in said.on)
    names = tuple(name.removeprefix(LINES) for name in said.on)
    if per_line:
        model = lines_of(model.__kind__.code, names)
    return model, names, per_line


def check(model: Any, action: Action, *, own: bool) -> None:
    """At start: every asked command can be run as declared, or nothing starts."""
    for name in action.asks:
        # asked for a person in the background, a job would be running
        _, kind_code, code = name.split(".")
        asked = kind_named(kind_code)
        if asked and any(
            a.code == code and a.job_only for a in asked[0].lifecycle.actions
        ):
            raise ModuleRegistryError(
                f"{model.__kind__.code}.{action.code}: {name}: a job's step is "
                "asked by nobody"
            )
    if not action.runs:
        return
    where = f"{model.__kind__.code}.{action.code}"

    def refuse(why: str) -> None:
        raise ModuleRegistryError(f"{where}: {why}")

    if own:
        refuse("a module's own command runs what it asks: name the commands only")
    running = loaded_modules().codes
    for command, said in action.runs:
        module, kind_code, code = command.split(".")
        item = resource_of(module, kind_code)
        if item is None:
            if module in running:
                refuse(f"{command}: there is no such kind")
            continue  # its module isn't composed: nothing to ask
        fields = _form_fields(item, code)
        if code == CREATE:
            if said.on:
                refuse(f"{command} makes a new record: it names no reference")
            if not fields and not _has_create(item):
                refuse(f"{command}: the kind has no create")
        else:
            target = _declared_action(item, code)
            if target is None:
                refuse(f"{command}: there is no such action")
            from dotmac_kernel.record_actions import runs_on_the_road

            if not runs_on_the_road(item.model, code):
                refuse(f"{command}: it is a module's own command; the module asks it")
            if not said.on:
                refuse(f"{command}: say which record, on=")
            assert target is not None
            if any(type(a).__name__ == "HiddenAnswer" for _, a in target.ask):
                refuse(f"{command}: a hidden value is given on its own action")
        source, names, _ = _columns(model, said)
        for name in names:
            column = source.__table__.c.get(name)
            held = None if column is None else field_of(column)
            if held is None or held.link != kind_code:
                refuse(f"{command}: {name!r} is no reference to {kind_code}")
        boxes = {one.name.removeprefix(_SETS) for one in fields}
        if unknown := sorted({n for n, _ in said.fill} - boxes):
            refuse(f"{command} asks nothing called {unknown}")
        if missing := sorted({c for _, c in said.fill if c not in source.__table__.c}):
            refuse(f"{command}: there is no field {missing}")


def _has_create(item: Any) -> bool:
    try:
        item.kind.declared.spec.action(CREATE)
    except KeyError:
        return False
    return True


def check_all(own: Any) -> None:
    """``check`` for every declared action; ``own(model, code)`` says whether a
    module's own command carries it."""
    for kind, model in kinds_by_table().values():
        for action in kind.lifecycle.actions:
            check(model, action, own=own(model, action.code))


def _running(command: str) -> bool:
    module, kind_code, _ = command.split(".")
    try:
        running = loaded_modules().codes
    except Exception:  # nothing composed: a test of the definition
        return True
    return module in running and resource_of(module, kind_code) is not None


def rights(ctx: ListContext, action: Action) -> bool:
    """Whether this person holds the right of everything the action runs."""
    for command, _ in action.runs:
        if not _running(command):
            continue
        module, kind_code, code = command.split(".")
        item = resource_of(module, kind_code)
        if code == CREATE:
            right: Any = item.kind.declared.spec.action(CREATE).permission
        else:
            target = _declared_action(item, code)
            assert target is not None
            right = target.right
        needed = (right,) if isinstance(right, str) else tuple(right)
        if not all(ctx.can(one) for one in needed):
            return False
    return True


def targets(
    ctx: ListContext, model: Any, record: Any, said: Asked
) -> list[tuple[UUID | None, Any]]:
    """``(the record asked, the row its answers are filled from)``. A new record
    has none. No reference filled, or more than one, refuses the action."""
    if not said.on:
        return [(None, record)]
    source, names, per_line = _columns(model, said)
    rows: Sequence[Any] = [record]
    if per_line:
        above = getattr(source, source.__kind__.parent)
        rows = ctx.db.scalars(
            select(source).where(source.tenant_id == ctx.tenant_id, above == record.id)
        ).all()
    out: list[tuple[UUID | None, Any]] = []
    for row in rows:
        filled = [n for n in names if getattr(row, n) is not None]
        if len(filled) != 1:
            words = " or ".join(n.removesuffix("_id").replace("_", " ") for n in names)
            why = f"Say which {words} first." if not filled else f"Only one: {words}."
            raise ConflictError(why, code="asked_reference")
        out.append((getattr(row, filled[0]), row))
    if not out:
        raise ConflictError("There are no lines to do it for.", code="asked_reference")
    return out


def _answers(
    ctx: ListContext, row: Any, said: Asked, typed: Mapping[str, str]
) -> dict[str, str]:
    """What was typed, and over it what the declaration fills: a filled answer
    is never taken from the caller."""
    from dotmac_kernel.record_kind import _as_typed

    given = dict(typed)
    for name, column in said.fill:
        value = getattr(row, column)
        given.pop(name, None)
        if value is not None:
            given[name] = _as_typed(value, isinstance(value, bool), ctx)
    return given


def _typed(action: Action, answers: object) -> Mapping[str, Mapping[str, str]]:
    """The asked commands' answers as given, each only for what is not filled."""
    given = answers or {}
    declared = dict(action.runs)
    refused = FieldErrors({"asked": FIELD_ERROR_WORDS["not_offered"]})
    if not isinstance(given, Mapping) or set(given) - set(declared):
        raise refused
    for command, values in given.items():
        if not _running(command):
            raise refused
        boxes = {one.name for one in unfilled(command, declared[command])[1]}
        if not isinstance(values, Mapping) or set(values) - boxes:
            raise refused
    return given


def carry(
    ctx: ListContext,
    model: Any,
    action: Action,
    record_id: UUID,
    command: Command,
    act: Any,
    key: Key,
    answers: object,
    day: date | None,
) -> Answer:
    """The action's command and everything it asks, in one save."""
    from dotmac_kernel.record_actions import asked_call

    if ctx.audience != STAFF:
        raise ForbiddenError("This action asks what is the staff's.")
    typed = _typed(action, answers)
    record = ctx.db.get(model, record_id)
    calls: list[tuple[Command, Any, Key]] = [(command, act, key)]
    makes: list[tuple[str, Any, dict[str, str]]] = []
    for number, (name, said) in enumerate(action.runs):
        if not _running(name):
            continue
        module, kind_code, code = name.split(".")
        item = resource_of(module, kind_code)
        for index, (target, row) in enumerate(targets(ctx, model, record, said)):
            given = _answers(ctx, row, said, typed.get(name, {}))
            once = Key(key.kind, f"{key.value}:{number}.{index}")
            if target is None:
                makes.append((once.value, item, given))
                continue
            values = {n.removeprefix(_SETS): v for n, v in given.items()}
            calls.append(
                (*asked_call(ctx, item.model, code, target, values, day), once)
            )
    with conflict_savepoint(ctx.db):
        done = run_together(ctx, calls)
        answer = done[0]
        if answer.outcome != DONE:
            if any(other.outcome == DONE for other in done[1:]):
                raise ConflictError("This was already done.", code="asked_done")
            return answer
        for once, item, given in makes:
            _make(ctx, item, given, once)
    return answer


def _make(ctx: ListContext, item: Any, given: Mapping[str, str], key: str) -> None:
    """The asked kind's own create: its right, its questions, its refusals."""
    from dotmac_kernel.doctype_resource import send

    try:
        send(ctx, item, CREATE, None, given, None, key=key)
    except FieldErrors as refused:
        own = [
            e.word
            for e in refused.errors.values()
            if e.word not in FIELD_ERROR_WORDS.values()
        ]
        if own:  # the asked kind's own word, which this form doesn't declare
            raise ActionRefused(own[0]) from None
        raise FieldErrors(
            {f"asked.{name}": error for name, error in refused.errors.items()}
        ) from None


def kind_title(model: Any) -> str:
    kind = kind_of(model.__table__)
    return "" if kind is None else kind.name


__all__ = ["CREATE", "carry", "check", "check_all", "rights", "targets", "unfilled"]
