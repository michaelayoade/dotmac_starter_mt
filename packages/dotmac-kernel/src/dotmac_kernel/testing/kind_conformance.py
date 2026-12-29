"""The cases every record kind answers, made from its definition.

`kind_cases` gives, for one resource, every road with and without each right and
with the right lost halfway, and Michael's points for records and their lines:
rights of lines and their record, another organisation, invalid parents, child
deletion, two changes at once, history, export and import, locked records.

Each case carries the fault that must make it fail (`Case.plant`): run it as it
is, then run it planted and see it refuse to pass (`assert_case`). Roads the
definition doesn't know (a background job, a rule) are added by their module
with `add_road`, and a status that needs steps to reach with `reach`.

Records are made by `samples`, through the product's own actions. A module
writes tests of its own business rules only.

A status an action starts from is reached along the declared actions; `reach`
only where that can't, `answers` where a question has no made value. A
`StatusByAction` during a case fails it under that name, also when the code
caught it. Each step is pressed as the page does and through the kind's API: the
status is the declared one after, the action left its audit line, and a step
that books leaves an entry (where `set_books` gave the organisation its books).

A step only a job may take (``job_only``) is pressed by the module's job that
declares its right: a person with every right isn't offered it and is refused,
the job does it and is named in the history, and the same call outside a job is
refused. With no such job the step is its module's to move (``follows=``); with
neither, nothing may do it and the case fails.

A step taken on a cause (``follows=``) is a case of its own (`caused_cases`),
with a recipe that lets the cause happen (a kind without a history is asked for
the status and the refused cause, not for an audit line); a decision's vote is
`vote_case`.
"""

from __future__ import annotations

import csv
import io
import sys
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import mapperlib

from dotmac_kernel import (
    audit_record,
    commands,
    doctype_resource,
    list_action,
    record_actions,
)
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_columns import declaration_of, is_private
from dotmac_kernel.booking import bound_ledger, has_books
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_export import kernel_export_road
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.doctype import Use, field_of, kind_of, none
from dotmac_kernel.doctype_resource import (
    Resource,
    get_db,
    import_rows,
    line_rows,
    require_tenant,
    require_user_auth,
    save,
    send,
)
from dotmac_kernel.exceptions import ForbiddenError, NotFoundError
from dotmac_kernel.jobs import JobSpec, resolve_job_handler
from dotmac_kernel.list_action import (
    ActionForbidden,
    ActionNotFound,
    run_action,
)
from dotmac_kernel.list_export import ExportForbidden, ExportRefused
from dotmac_kernel.lists import (
    ActionRefused,
    FieldErrors,
    ListContext,
    RecordChanged,
    action_field_options,
    rights_of,
)
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.records import RecordRegistry
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.commands import planted, together
from dotmac_kernel.testing.list_conformance import (
    ContextFor,
    _query,
    assert_declared_list,
    sample_of,
)
from dotmac_kernel.testing.samples import rights_of_kind

#: How a road says no. Anything else is a fault and fails the case.
REFUSALS: tuple[type[BaseException], ...] = (
    ActionForbidden,
    ActionNotFound,
    ActionRefused,
    FieldErrors,
    QueryRefused,
    ExportForbidden,
    ExportRefused,
    PermissionError,
)
_MANY = 10_000


@dataclass(frozen=True)
class World:
    """The database a run uses: two organisations and a way in."""

    #: Opens a context of one organisation for a person holding these rights,
    #: and commits when the block ends without error.
    context: ContextFor
    organisation: UUID
    other_organisation: UUID
    records: RecordRegistry


@dataclass(frozen=True)
class Road:
    """One way to reach a record. ``prepare`` is what a person does first
    (opens the page, asks for the file); ``finish`` does it and says whether
    anything was seen or changed. A refusal raises one of `REFUSALS`."""

    name: str
    rights: frozenset[str]
    prepare: Callable[[ListContext, str], Any]
    finish: Callable[[ListContext, str, Any], bool]


@dataclass(frozen=True)
class Case:
    id: str
    run: Callable[[World], None]
    plant: Callable[[], AbstractContextManager[None]]


_ROADS: dict[str, list[Road]] = {}
_REACH: dict[tuple[str, str], Callable[[ListContext, str], None]] = {}


#: How an automation rule carries an action out: ``(ctx, kind, record, action)``.
RuleRunner = Callable[[ListContext, str, str, str], None]
_RULE_RUNNER: list[RuleRunner] = []


def set_rule_runner(run: RuleRunner) -> None:
    _RULE_RUNNER[:] = [run]


def add_road(kind_code: str, road: Road) -> None:
    """A further way to the records of a kind."""
    _ROADS.setdefault(kind_code, []).append(road)


def reach(
    kind_code: str, action_code: str, make: Callable[[ListContext, str], None]
) -> None:
    """Bring a new record to a status the action starts from."""
    _REACH[(kind_code, action_code)] = make


_ANSWERS: dict[tuple[str, str], Callable[[ListContext, str], dict[str, str]]] = {}


def answers(
    kind_code: str,
    action_code: str,
    make: Callable[[ListContext, str], dict[str, str]],
) -> None:
    """What the action's questions are answered with, where no value can be made."""
    _ANSWERS[(kind_code, action_code)] = make


def stepped_kinds() -> dict[str, type]:
    """Every mapped record kind that has actions, whether or not it is a resource."""
    out: dict[str, type] = {}
    for registry in list(mapperlib._all_registries()):
        for mapper in registry.mappers:
            kind = kind_of(mapper.local_table)
            if kind is not None and kind.lifecycle.actions:
                out[kind.code] = mapper.class_
    return out


class StatusRefused(AssertionError):
    """StatusByAction was raised: something writes a status past its action."""


@contextmanager
def _status_watched() -> Iterator[list[str]]:
    """Every `StatusByAction` made while the block runs, caught later or not."""
    raised: list[str] = []
    original = audit_record.StatusByAction.__init__

    def noting(self: Any, *args: Any, **kwargs: Any) -> None:
        raised.append(str(args[0]) if args else "a status changes by its actions")
        original(self, *args, **kwargs)

    with planted(audit_record.StatusByAction, "__init__", noting):
        yield raised


# -- what the roads do ------------------------------------------------------
@contextmanager
def _api(ctx: ListContext, item: Resource) -> Iterator[tuple[TestClient, str]]:
    """The kind's own API routes, as this person: the context's session, and its
    rights as what the route's own authorisation answers."""
    app = FastAPI()
    app.include_router(item.api)
    app.dependency_overrides[get_db] = lambda: ctx.db
    app.dependency_overrides[require_tenant] = lambda: SimpleNamespace(id=ctx.tenant_id)
    app.dependency_overrides[require_user_auth] = lambda: SimpleNamespace(
        id=UUID(ctx.actor_id)
    )
    path = next(
        route.path
        for route in item.api.routes
        if isinstance(route, APIRoute) and route.name.endswith("_create")
    )
    with planted(
        doctype_resource,
        "authorized_codes",
        lambda db, tenant, party, codes: frozenset(c for c in codes if ctx.can(c)),
    ):
        yield TestClient(app), path


def _api_answer(status: int) -> bool:
    if status in (401, 403, 404, 409, 422):
        return False
    assert status < 300, f"the API answered {status}"
    return True


def _api_read(ctx: ListContext, item: Resource, record_id: str) -> str | None:
    """The version the API gives; raises `ActionNotFound` when it gives none."""
    with _api(ctx, item) as (client, path):
        answer = client.get(f"{path}/{record_id}")
    if not _api_answer(answer.status_code):
        raise ActionNotFound("read")
    return answer.json()["version"]


def _api_change(
    ctx: ListContext, item: Resource, record_id: str, version: str | None
) -> bool:
    box = _new_box(item)
    _, new = box.value(_held(ctx, item, record_id, box.name), 0)
    with _api(ctx, item) as (client, path):
        answer = client.patch(
            f"{path}/{record_id}",
            json={box.name: new},
            headers={
                "Idempotency-Key": f"kit:{uuid.uuid4().hex}",
                "If-Match": version or "",
            },
        )
    return _api_answer(answer.status_code)


def _version(ctx: ListContext, item: Resource, record_id: str) -> str | None:
    current = item.kind.declared.spec.version
    if current is None or current.read is None:
        return None
    return current.read(ctx, record_id)


@dataclass(frozen=True)
class _Box:
    """A box of the change form that can take another value than it holds.
    ``value(held, which)``: what the form sends and what the API is told;
    ``which`` 0 and 1 are two different new values."""

    name: str
    text: bool
    value: Callable[[object, int], tuple[str, object]]
    #: History names the field and withholds what it holds.
    private: bool = False


def _text_box(column: sa.Column[Any], said: Any) -> _Box | None:
    if not isinstance(column.type, sa.String) or column.type.length == 3:
        return None
    if said.choices or said.link or said.outside or said.form:
        return None

    def value(held: object, which: int) -> tuple[str, object]:
        new = f"Changed {uuid.uuid4().hex[:6]}"
        return new, new

    return _Box(column.name, True, value)


def _number_box(column: sa.Column[Any], said: Any) -> _Box | None:
    if not isinstance(column.type, sa.Integer | sa.Numeric):
        return None
    least = said.least if said.least is not None else 1
    wanted = [n for n in range(least, least + 4) if said.most is None or n <= said.most]

    def value(held: object, which: int) -> tuple[str, object]:
        other = [str(n) for n in wanted if held is None or n != held]
        return other[which], other[which]

    return _Box(column.name, False, value) if len(wanted) >= 3 else None


def _date_box(column: sa.Column[Any], said: Any) -> _Box | None:
    if not isinstance(column.type, sa.Date | sa.DateTime):
        return None
    timed = isinstance(column.type, sa.DateTime)

    def value(held: object, which: int) -> tuple[str, object]:
        at = held if isinstance(held, date) else datetime.now(UTC).date()
        later = date(at.year, at.month, at.day) + timedelta(days=1 + which)
        new = f"{later.isoformat()}T10:00" if timed else later.isoformat()
        return new, new

    return _Box(column.name, False, value)


def _tick_box(column: sa.Column[Any], said: Any) -> _Box | None:
    if not isinstance(column.type, sa.Boolean):
        return None

    def value(held: object, which: int) -> tuple[str, object]:
        # a tick has one other value, for both
        return ("" if held else "1"), not held

    return _Box(column.name, False, value)


def _choice_box(column: sa.Column[Any], said: Any) -> _Box | None:
    if not said.choices or len(set(said.choices)) < 2:
        return None

    def value(held: object, which: int) -> tuple[str, object]:
        now = str(getattr(held, "value", held))
        other = [c for c in said.choices if c != now]
        new = other[which % len(other)]
        return new, new

    return _Box(column.name, False, value)


def _new_box(item: Resource) -> _Box:
    """A box of the change form that takes another valid value: free words
    first, then a number, a day, a tick or another choice; a private one only
    where there is no other."""
    spec = item.kind.declared.spec
    columns = item.model.__table__.columns
    offered = [
        (column, column.info["dotmac_field"])
        for one in spec.action("change").fields
        if (column := columns.get(one.name)) is not None
        and column.info.get("dotmac_field")
    ]
    makers = (_text_box, _number_box, _date_box, _tick_box, _choice_box)
    for private in (False, True):
        for make in makers:
            for column, said in offered:
                if said.link or said.outside or said.is_currency or said.reference:
                    continue
                if is_private(column) != private:
                    continue
                if box := make(column, said):
                    return replace(box, private=private)
    raise samples.NoSample(f"{item.code}: no box that can take another value")


def _held(ctx: ListContext, item: Resource, record_id: str, name: str) -> Any:
    """What the record holds in that column; None where this organisation has no
    such record, so that the road itself does the refusing."""
    table = item.model.__table__
    query = sa.select(table.c[name]).where(table.c.id == UUID(record_id))
    return ctx.db.scalar(query)


def _exported(ctx: ListContext, item: Resource, ids: tuple[str, ...]) -> list[dict]:
    reader: Any = item.kind.declared.spec.reader
    result = reader.export(
        ctx,
        _query(),
        file_type="csv",
        person_id=UUID(ctx.actor_id),
        columns=None,
        picked=(),
        ids=ids,
        road=kernel_export_road,
    )
    return list(csv.DictReader(io.StringIO(result.body.decode("utf-8-sig"))))


def _import_row(ctx: ListContext, item: Resource) -> dict[str, str]:
    values = samples.values_for(ctx, item, by_maker=True)
    heading = {}
    for said, name in item.headings.items():
        heading.setdefault(name, said)
    return {heading[name]: value for name, value in values.items() if name in heading}


def _action_values(
    item: Resource, code: str, ctx: ListContext, record_id: str
) -> dict[str, str]:
    action = item.kind.declared.spec.action(code)
    said = _ANSWERS.get((item.model.__kind__.code, code))
    given = dict(said(ctx, record_id)) if said else {}
    made = {
        f.name: _answer_of(ctx, item, code, f, by_maker=True)
        for f in action.fields
        if f.required and f.name not in given
    }
    return made | given


def _answer_of(
    ctx: ListContext,
    item: Resource,
    code: str,
    field: Any,
    *,
    by_maker: bool = False,
) -> str:
    """A made answer of the question's own kind. Which choice, record or amount
    a module's rules accept only it knows: `answers` says it then."""
    if field.kind == "date" or field.value_type == "date":
        return ctx.now.date().isoformat()
    if field.kind == "number" or field.value_type in ("integer", "decimal", "money"):
        return str(field.min_value or 1)
    if field.kind == "select":
        if offered := action_field_options(ctx, field):
            return offered[0][0]
        raise samples.NoSample(
            f"{item.code}.{code}.{field.name}: nothing to choose; give answers"
        )
    if field.kind == "record":
        if by_maker and samples.made_by_list(field.record):
            return samples.press_new(ctx, field.record)
        target = (
            samples.resource_named(field.record)
            if by_maker
            else samples.resource_of_kind(field.record)
        )
        if target is None:
            raise samples.NoSample(
                f"{item.code}.{code}.{field.name}: no way to make a {field.record}"
            )
        if not by_maker:
            return samples.make_record(ctx, target)
        maker = replace(ctx, permissions=rights_of_kind(target))
        return samples.make_record(maker, target, by_maker=True, below=True)
    if field.kind == "checkbox":
        return "1"
    if field.kind == "email":
        return "sample@example.org"
    return f"Sample {field.name}"


def press(ctx: ListContext, kind_code: str, action_code: str, record_id: str) -> None:
    """For a recipe: take one step as the page does, with the kit's answers."""
    item = samples.resource_of_kind(kind_code)
    if item is None:
        raise samples.NoSample(f"no kind {kind_code!r}")
    full = replace(ctx, permissions=rights_of_kind(item))
    life = item.model.__kind__.lifecycle
    step = next((a for a in life.actions if a.code == action_code), None)
    if step is None:
        _press(full, item, action_code, record_id)
    else:
        _carry(full, item, step, record_id)


def _press(ctx: ListContext, item: Resource, code: str, record_id: str) -> None:
    """The action as the page carries it out."""
    run_action(
        ctx,
        item.kind.declared.spec,
        code,
        record_id,
        _action_values(item, code, ctx, record_id),
        _version(ctx, item, record_id),
        key=f"kit:{uuid.uuid4().hex}",
    )


def _job_of(item: Resource, step: Any) -> str | None:
    """The job of the record's module that acts with the step's right."""
    module = item.code.partition(".")[0]
    holding = active_permissions().jobs_holding(step.right)
    return next((name for name in holding if name.startswith(f"{module}.")), None)


def _carry_as(
    ctx: ListContext, item: Resource, step: Any, record_id: str, kind_of_key: str
) -> None:
    """The step on the road of code (`record_actions.carry_out`), as ``ctx``."""
    said = _ANSWERS.get((item.model.__kind__.code, step.code))
    record_actions.carry_out(
        ctx,
        item.model,
        step.code,
        UUID(record_id),
        key=commands.Key(kind_of_key, f"kit:{uuid.uuid4().hex}"),
        reason="Sample reason" if step.reason or step.reverses else "",
        day=ctx.now.date() if step.reverses else None,
        values=dict(said(ctx, record_id)) if said else {},
    )


def _carry(ctx: ListContext, item: Resource, step: Any, record_id: str) -> None:
    """Take one step as whoever may: a person by the page, a job's step by the
    job, without a person."""
    if not step.job_only:
        _press(ctx, item, step.code, record_id)
        return
    job = _job_of(item, step)
    if job is None:
        raise samples.NoSample(
            f"{item.code}.{step.code}: no job takes it; give a recipe (reach)"
        )
    with audit_record.job_run(job):
        as_job = replace(ctx, actor=None, actor_id=job, permissions=frozenset())
        _carry_as(as_job, item, step, record_id, "job")
        ctx.db.flush()


def _press_api(ctx: ListContext, item: Resource, code: str, record_id: str) -> None:
    """The same action through the kind's API."""
    values = _action_values(item, code, ctx, record_id)
    version = _version(ctx, item, record_id)
    answer = _post_action(ctx, item, code, record_id, values, version)
    assert answer.status_code < 300, (
        f"the API answered {answer.status_code}: {answer.text[:300]}"
    )


def _post_action(
    ctx: ListContext,
    item: Resource,
    code: str,
    record_id: str,
    values: Mapping[str, str],
    version: object,
) -> Any:
    with _api(ctx, item) as (client, path):
        return client.post(
            f"{path}/{record_id}/{code}",
            json=values,
            headers={
                "Idempotency-Key": f"kit:{uuid.uuid4().hex}",
                "If-Match": str(version),
            },
        )


def _api_refuses(world: World, item: Resource, step: Any) -> None:
    """The kind's API takes the step from nobody without its right."""
    rights = rights_of_kind(item)
    record_id = _make(world, item)
    with world.context(world.organisation, rights) as ctx:
        _step_road(item, step).prepare(ctx, record_id)
        values = _action_values(item, step.code, ctx, record_id)
        version = _version(ctx, item, record_id)
        before = _status(ctx, item, record_id)
    without = rights - set(rights_of(step.right))
    with world.context(world.organisation, without) as ctx:
        answer = _post_action(ctx, item, step.code, record_id, values, version)
        assert answer.status_code in (
            401,
            403,
            404,
        ), f"without {step.right} the API answered {answer.status_code}"
    with world.context(world.organisation, rights) as ctx:
        _expect(_status(ctx, item, record_id), before, "a refused step moved it")


def _status(ctx: ListContext, item: Resource, record_id: str) -> str:
    held = _row(ctx, item, record_id)[item.model.__kind__.lifecycle.column]
    return str(getattr(held, "value", held))


def _walk(ctx: ListContext, item: Resource, record_id: str, step: Any) -> None:
    """Bring a new record to a status ``step`` starts from, along the declared
    actions, from the status it has. No way is a failure: the action can't be
    proved to work."""
    life = item.model.__kind__.lifecycle
    born = _status(ctx, item, record_id)
    paths: dict[str, list[str]] = {born: []}
    waiting = [born]
    while waiting:
        state = waiting.pop(0)
        if state in step.from_states:
            for code in paths[state]:
                taken = next(a for a in life.actions if a.code == code)
                _carry(ctx, item, taken, record_id)
            return
        for other in life.actions:
            if other.job_only and _job_of(item, other) is None:
                continue  # its module moves it: no road for the kit
            if other.to and state in other.from_states and other.to not in paths:
                paths[other.to] = [*paths[state], other.code]
                waiting.append(other.to)
    raise samples.NoSample(
        f"{item.code}.{step.code}: no declared actions lead from {born} to "
        f"{', '.join(step.from_states)}; give a recipe (reach)"
    )


def roads_of(item: Resource, records: RecordRegistry) -> list[Road]:
    """The roads the definition gives a kind, and those its module added."""
    kind = item.model.__kind__
    spec = item.kind.declared.spec
    reader: Any = spec.reader
    codes = {action.code for action in spec.actions}
    read = frozenset({kind.read})

    searched = [
        column.name
        for column in item.model.__table__.columns
        if (said := field_of(column)) is not None and said.uses & Use.SEARCH
    ]

    def seen(ctx: ListContext, record_id: str, held: Any) -> bool:
        return record_id in reader.ids(ctx, _query(), limit=_MANY)

    def search_words(ctx: ListContext, record_id: str) -> str:
        rows = reader.rows(ctx, _query(), limit=_MANY)
        row = next(r for r in rows if r["id"] == record_id)
        return next(str(row[name]) for name in searched if row.get(name))

    out = [
        Road("list", read, lambda ctx, r: None, seen),
        Road(
            "page",
            read,
            lambda ctx, r: None,
            lambda ctx, r, _: records.load(ctx, item.record.kind, r) is not None,
        ),
    ]
    if not kind.screen_only:  # declared without an API: see `_screen_cases`
        out.append(
            Road(
                "api read",
                read,
                lambda ctx, r: None,
                lambda ctx, r, _: _api_read(ctx, item, r) is not None or True,
            )
        )
    if searched:
        out.append(
            Road(
                "search",
                read,
                search_words,
                lambda ctx, r, words: (
                    r in reader.ids(ctx, _query(search=words), limit=_MANY)
                ),
            )
        )
    if kind.export_right:
        out.append(
            Road(
                "export",
                read | {kind.export_right},
                lambda ctx, r: None,
                lambda ctx, r, _: bool(_exported(ctx, item, (r,))),
            )
        )
    if "change" in codes:

        def change(ctx: ListContext, record_id: str, held: Any) -> bool:
            key = f"kit:{uuid.uuid4().hex}"
            box = _new_box(item)
            new, _ = box.value(_held(ctx, item, record_id, box.name), 0)
            send(ctx, item, "change", record_id, {box.name: new}, held, key=key)
            return True

        out.append(
            Road(
                "form",
                read | {kind.change},
                lambda ctx, r: _version(ctx, item, r),
                change,
            )
        )
        if not kind.screen_only:
            out.append(
                Road(
                    "api change",
                    read | {kind.change},
                    lambda ctx, r: _api_read(ctx, item, r),
                    lambda ctx, r, held: _api_change(ctx, item, r, held),
                )
            )
    if "create" in codes and kind.import_right:

        def take_in(ctx: ListContext, record_id: str, row: Any) -> bool:
            made, refused = import_rows(ctx, item, [row], key=f"kit:{uuid.uuid4().hex}")
            if refused:
                raise ActionRefused(refused[0].word)
            return bool(made)

        out.append(
            Road(
                "import",
                read | {kind.change, kind.import_right},
                lambda ctx, r: _import_row(ctx, item),
                take_in,
            )
        )
    for step in kind.lifecycle.actions:
        if step.job_only:  # nobody's road: its step case says who takes it
            continue
        out.append(_step_road(item, step))
        if step.by_rule:
            out.append(_rule_road(item, step))
    return out + _ROADS.get(kind.code, [])


def _rule_road(item: Resource, step: Any) -> Road:
    """The same step, carried out by an automation rule."""
    kind = item.model.__kind__
    by_hand = _step_road(item, step)

    def finish(ctx: ListContext, record_id: str, held: Any) -> bool:
        if not _RULE_RUNNER:
            raise samples.NoSample(
                f"{item.code}.{step.code}: a rule may run it and nothing says how"
            )
        _RULE_RUNNER[0](ctx, kind.code, record_id, step.code)
        return True

    return Road(f"rule {step.code}", by_hand.rights, by_hand.prepare, finish)


def _step_road(item: Resource, step: Any) -> Road:
    kind = item.model.__kind__
    spec = item.kind.declared.spec

    def prepare(ctx: ListContext, record_id: str) -> Any:
        held = _held(ctx, item, record_id, kind.lifecycle.column)
        # None: this organisation has no such record. Nothing is walked there,
        # so that the press itself does the refusing
        if held is not None and str(getattr(held, "value", held)) not in (
            step.from_states
        ):
            full = replace(ctx, permissions=rights_of_kind(item))
            if way := _REACH.get((kind.code, step.code)):
                way(full, record_id)
            else:
                _walk(full, item, record_id, step)
        return _version(ctx, item, record_id)

    def finish(ctx: ListContext, record_id: str, held: Any) -> bool:
        if step.job_only:
            _carry(ctx, item, step, record_id)
            return True
        run_action(
            ctx,
            spec,
            step.code,
            record_id,
            _action_values(item, step.code, ctx, record_id),
            held,
            key=f"kit:{uuid.uuid4().hex}",
        )
        return True

    return Road(
        f"action {step.code}", frozenset({kind.read, step.right}), prepare, finish
    )


# -- planted faults ---------------------------------------------------------
@contextmanager
def _any_right() -> Iterator[None]:
    with planted(ListContext, "can", lambda self, permission: True):
        yield


@contextmanager
def _no_right() -> Iterator[None]:
    with planted(ListContext, "can", lambda self, permission: False):
        yield


@contextmanager
def _sees_everything() -> Iterator[None]:
    with planted(doctype_resource, "_may_see", lambda ctx, code, record_id: True):
        yield


@contextmanager
def _no_version_check() -> Iterator[None]:
    with (
        planted(
            list_action,
            "_require_current",
            lambda ctx, target, seen: target.current.read(ctx, target.record_id or ""),
        ),
        planted(doctype_resource, "own_version", lambda row: "same"),
    ):
        yield


@contextmanager
def _no_history() -> Iterator[None]:
    with planted(audit_record, "_change", lambda column, **_: {}):
        yield


@contextmanager
def _nothing_locks() -> Iterator[None]:
    held = doctype_resource.kind_named

    def unlocked(code: str) -> Any:
        found = held(code)
        if found is None:
            return None
        return replace(found[0], lifecycle=none("planted")), found[1]

    with planted(doctype_resource, "kind_named", unlocked):
        yield


@contextmanager
def _one_company() -> Iterator[None]:
    """Both organisations are the same one: nothing keeps them apart."""
    World.other_organisation = property(lambda self: self.organisation)  # type: ignore[assignment]
    try:
        yield
    finally:
        del World.other_organisation


@contextmanager
def _file_changes() -> Iterator[None]:
    """A file that doesn't say the same the second time."""
    held, calls = _exported, []

    def changed(ctx: ListContext, item: Resource, ids: tuple[str, ...]) -> list[dict]:
        rows = held(ctx, item, ids)
        if calls:
            rows = [{heading: f"{v}x" for heading, v in row.items()} for row in rows]
        calls.append(ids)
        return rows

    with planted(sys.modules[__name__], "_exported", changed):
        yield


# -- the cases ----------------------------------------------------------------
def _make(world: World, item: Resource, organisation: UUID | None = None) -> str:
    with world.context(organisation or world.organisation, rights_of_kind(item)) as ctx:
        return samples.make_record(ctx, item, by_maker=True)


def _allowed(road: Road, ctx: ListContext, record_id: str, held: Any) -> bool:
    try:
        return road.finish(ctx, record_id, held)
    except REFUSALS:
        return False


def _road_cases(item: Resource, name: str, rights_asked: frozenset[str]) -> list[Case]:
    def attempt(world: World, without: str = "", after: str = "") -> bool:
        road = next(r for r in roads_of(item, world.records) if r.name == name)
        record_id = _make(world, item)
        rights = rights_of_kind(item)
        with world.context(world.organisation, rights - {without}) as ctx:
            try:
                held = road.prepare(ctx, record_id)
            except (StopIteration, *REFUSALS):
                return False
            now = replace(ctx, permissions=ctx.permissions - {after})
            return _allowed(road, now, record_id, held)

    out = [
        Case(
            f"{item.code}:{name}:allowed",
            lambda world: _expect(attempt(world), True, "refused with every right"),
            _no_right,
        )
    ]
    for right in sorted(rights_asked):
        out.append(
            Case(
                f"{item.code}:{name}:without:{right}",
                lambda world, r=right: _expect(
                    attempt(world, without=r), False, f"allowed without {r}"
                ),
                _any_right,
            )
        )
        out.append(
            Case(
                f"{item.code}:{name}:lost:{right}",
                lambda world, r=right: _expect(
                    attempt(world, after=r), False, f"allowed after {r} was lost"
                ),
                _any_right,
            )
        )
    return out


def _expect(got: object, wanted: object, what: str) -> None:
    assert got == wanted, what


@contextmanager
def _nothing_opens_statuses() -> Iterator[None]:
    """A status written outside a command, as a function beside the road does."""
    with planted(commands, "_steps_by_action", lambda *a, **k: nullcontext()):
        yield


@contextmanager
def _nothing_is_done() -> Iterator[None]:
    with planted(sys.modules[__name__], "run_action", lambda *a, **k: None):
        yield


def _lines_of_record(ctx: ListContext, record_id: str) -> dict[Any, str]:
    rows = ctx.db.execute(
        sa.select(AuditEvent.id, AuditEvent.action).where(
            AuditEvent.tenant_id == ctx.tenant_id,
            AuditEvent.entity_id == record_id,
        )
    )
    return {row.id: row.action for row in rows}


def _done_as_declared(
    ctx: ListContext,
    item: Resource,
    step: Any,
    record_id: str,
    before: Mapping[Any, str],
    road: str,
) -> None:
    kind = item.model.__kind__
    if step.to:
        _expect(_status(ctx, item, record_id), step.to, f"the status after it ({road})")
    new = [
        action
        for key, action in _lines_of_record(ctx, record_id).items()
        if key not in before
    ]
    wired = record_actions._wired(item.model, step.code)
    if (item.model, step.code) in record_actions._OWN:
        # a module's own command may write its own line
        assert new, f"{item.code}.{step.code} ({road}): no audit line"
    else:
        _expect(new.count(wired.action), 1, f"audit lines of the action ({road})")
    if (
        has_books()
        and not step.reverses
        and (item.model, step.code) in record_actions._BOOKS
    ):
        entry = bound_ledger().booked(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner=wired.module.code,
            kind=kind.code,
            document_id=UUID(record_id),
        )
        assert entry, f"{item.code}.{step.code} ({road}): no entry stands"


def _step_case(item: Resource, step: Any) -> Case:
    def run(world: World) -> None:
        rights = rights_of_kind(item)
        presses = [("page", _press)]
        if not item.model.__kind__.screen_only:
            presses.append(("API", _press_api))
        for road, press in presses:
            record_id = _make(world, item)
            with world.context(world.organisation, rights) as ctx:
                _step_road(item, step).prepare(ctx, record_id)
                before = _lines_of_record(ctx, record_id)
                press(ctx, item, step.code, record_id)
                _done_as_declared(ctx, item, step, record_id, before, road)
        if not item.model.__kind__.screen_only:
            _api_refuses(world, item, step)

    return Case(
        f"{item.code}:action {step.code}:status",
        run,
        _nothing_opens_statuses if step.to else _nothing_is_done,
    )


@contextmanager
def _job_only_not_asked() -> Iterator[None]:
    original = commands._by_hand

    def unasked(command: Any, actor_type: str, key: Any, value: Any) -> None:
        original(replace(command, job_only=False), actor_type, key, value)

    with planted(commands, "_by_hand", unasked):
        yield


def _person_refused(
    ctx: ListContext, item: Resource, step: Any, record_id: str
) -> None:
    """A person holding every right: not offered, and no press moves it."""
    offered = record_actions.offers(ctx, item.model, UUID(record_id))
    assert step.code not in {o.code for o in offered}, "a person is offered it"
    before = _status(ctx, item, record_id)
    version = _version(ctx, item, record_id)
    point = ctx.db.begin_nested()
    try:
        run_action(
            ctx,
            item.kind.declared.spec,
            step.code,
            record_id,
            {},
            version,
            key=f"kit:{uuid.uuid4().hex}",
        )
    except (ForbiddenError, NotFoundError, *REFUSALS):
        point.rollback()
    else:
        raise AssertionError("the page took a job's step from a person")
    if not item.model.__kind__.screen_only:
        answer = _post_action(ctx, item, step.code, record_id, {}, version)
        assert answer.status_code >= 400, "the API took a job's step from a person"
    # the job's own call, made where no job runs
    point = ctx.db.begin_nested()
    try:
        _carry_as(ctx, item, step, record_id, "form")
    except ForbiddenError as refusal:
        point.rollback()
        _expect(str(refusal), "Only the system records this.", "the refusal")
    else:
        raise AssertionError("taken outside a job")
    _expect(_status(ctx, item, record_id), before, "a refused step moved it")


def _job_step_case(item: Resource, step: Any) -> Case:
    job = _job_of(item, step)

    def run(world: World) -> None:
        assert job or step.follows, (
            f"{item.code}.{step.code}: nothing may do it: no job and no follows="
        )
        rights = rights_of_kind(item)
        record_id = _make(world, item)
        with world.context(world.organisation, rights) as ctx:
            _step_road(item, step).prepare(ctx, record_id)
            _person_refused(ctx, item, step, record_id)
            if job is None:
                return
            before = _lines_of_record(ctx, record_id)
            _carry(ctx, item, step, record_id)
            _done_as_declared(ctx, item, step, record_id, before, "job")
            new = set(_lines_of_record(ctx, record_id)) - set(before)
            actors = ctx.db.execute(
                sa.select(AuditEvent.actor_type, AuditEvent.actor_id).where(
                    AuditEvent.tenant_id == ctx.tenant_id, AuditEvent.id.in_(new)
                )
            ).all()
            assert actors, "the job's step left no history"
            _expect({tuple(a) for a in actors}, {("system", job)}, "who, in history")

    said = "" if job else " (follows its module)"
    return Case(
        f"{item.code}:action {step.code}:status{said}", run, _job_only_not_asked
    )


def _company_cases(item: Resource) -> list[Case]:
    def across(world: World) -> None:
        record_id = _make(world, item)
        rights = rights_of_kind(item)
        with world.context(world.other_organisation, rights) as ctx:
            unbuilt: list[str] = []
            for road in roads_of(item, world.records):
                if road.name == "import":
                    continue
                try:
                    held = road.prepare(ctx, record_id)
                except (KeyError, StopIteration, *REFUSALS):
                    continue
                except samples.NoSample as said:
                    unbuilt.append(f"{road.name}: {said}")
                    continue
                # pressed: only the product's own refusals count (`_allowed`)
                try:
                    allowed = _allowed(road, ctx, record_id, held)
                except samples.NoSample as said:
                    unbuilt.append(f"{road.name}: {said}")
                    continue
                assert not allowed, road.name
            # straight in the database: the row rule, not the application
            table = item.model.__table__
            touched = ctx.db.execute(
                sa.update(table)
                .where(table.c.id == UUID(record_id))
                .values(tenant_id=ctx.tenant_id)
            ).rowcount
            assert touched == 0, "another organisation's row was written"
        if unbuilt:  # said after the others were judged
            raise samples.NoSample("; ".join(unbuilt))

    return [Case(f"{item.code}:company", across, _one_company)]


def _parent_cases(item: Resource) -> list[Case]:
    kind = item.model.__kind__
    if not kind.parent or "create" not in {
        a.code for a in item.kind.declared.spec.actions
    }:
        return []

    def invalid(world: World) -> None:
        rights = rights_of_kind(item)
        above = samples.resource_of_kind(
            item.model.__table__.columns[kind.parent].info["dotmac_field"].link
        )
        assert above is not None, "a parent with no resource"
        stranger = _make(world, above, world.other_organisation)
        with world.context(world.organisation, rights) as ctx:
            wrong = samples.make_record(ctx, item, by_maker=True)
            for what, value in (
                ("unknown", str(uuid.uuid4())),
                ("empty", ""),
                ("another organisation's", stranger),
                ("wrong kind", wrong),
            ):
                values = samples.values_for(
                    ctx, item, given={kind.parent: value}, by_maker=True
                )
                try:
                    send(
                        ctx,
                        item,
                        "create",
                        None,
                        values,
                        None,
                        key=f"kit:{uuid.uuid4().hex}",
                    )
                except REFUSALS:
                    continue
                raise AssertionError(f"a parent that is {what} was taken")

    return [Case(f"{item.code}:invalid-parent", invalid, _sees_everything)]


def _change_cases(item: Resource) -> list[Case]:
    if "change" not in {a.code for a in item.kind.declared.spec.actions}:
        return []

    def twice(world: World) -> None:
        record_id = _make(world, item)
        rights = rights_of_kind(item)
        box = _new_box(item)
        with world.context(world.organisation, rights) as ctx:
            seen = _version(ctx, item, record_id)
            was = _row(ctx, item, record_id)[box.name]
        new = (
            ("First", "Second")
            if box.text
            else (box.value(was, 0)[0], box.value(was, 1)[0])
        )

        def saving(words: str) -> Callable[[], None]:
            def run() -> None:
                with world.context(world.organisation, rights) as ctx:
                    key = f"kit:{uuid.uuid4().hex}"
                    change = {box.name: words}
                    send(ctx, item, "change", record_id, change, seen, key=key)

            return run

        first, second, waited = together(
            saving(new[0]),
            saving(new[1]),
            at="_require_current",
            of=list_action,
        )
        assert first.error is None, f"the first save failed: {first.error!r}"
        assert waited, "the second save did not wait for the first"
        assert isinstance(second.error, RecordChanged), (
            "both changes from one version were saved"
        )

    def history(world: World) -> None:
        record_id = _make(world, item)
        rights = rights_of_kind(item)
        box = _new_box(item)
        name = box.name
        with world.context(world.organisation, rights) as ctx:
            seen = _version(ctx, item, record_id)
            was = _row(ctx, item, record_id)[name]
            new = "Later" if box.text else box.value(was, 0)[0]
            send(ctx, item, "change", record_id, {name: new}, seen, key="kit:h")
        with world.context(world.organisation, rights) as ctx:
            now = _row(ctx, item, record_id)[name]
            assert now != was, "the change was not saved"
            lines = ctx.db.scalars(
                sa.select(AuditEvent).where(
                    AuditEvent.tenant_id == ctx.tenant_id,
                    AuditEvent.entity_id.contains(record_id),
                )
            ).all()
            told = [
                change
                for line in lines
                for change in (line.details or {}).get("changes", [])
                if (
                    change.get("field") == name
                    and change.get("private")
                    and "new" not in change
                    if box.private
                    else "Later" in str(change) and name in str(change)
                    if box.text
                    else change.get("field") == name
                    and change.get("new") == audit_record._plain(now)
                )
            ]
            assert told, "history does not say what changed"
            assert all(line.actor_id for line in lines), "history does not say who"

    return [
        Case(f"{item.code}:two-changes", twice, _no_version_check),
        Case(f"{item.code}:history", history, _no_history),
    ]


def _round_trip_cases(item: Resource) -> list[Case]:
    kind = item.model.__kind__
    codes = {a.code for a in item.kind.declared.spec.actions}
    if not (kind.export_right and kind.import_right and "create" in codes):
        return []

    def round_trip(world: World) -> None:
        rights = rights_of_kind(item)
        record_id = _make(world, item)
        unique = set(doctype_resource._unique_fields(item.model.__table__))
        with world.context(world.organisation, rights) as ctx:
            (out,) = _exported(ctx, item, (record_id,))
            row = {h: v for h, v in out.items() if h in item.headings}
            fresh = _import_row(ctx, item)
            row.update({h: v for h, v in fresh.items() if item.headings[h] in unique})
            assert row, "the file holds nothing an import can take"
            made, refused = import_rows(ctx, item, [row], key="kit:trip")
            assert made and not refused, f"its own file was refused: {refused}"
            (back,) = _exported(ctx, item, (made[0],))
            for heading, value in row.items():
                if item.headings[heading] not in unique:
                    assert back[heading] == value, f"{heading} came back different"
            for line in item.lines:
                before = len(line_rows(ctx, line, record_id))
                after = len(line_rows(ctx, line, made[0]))
                assert after == before, f"{line.code}: lines lost in the round trip"

    return [Case(f"{item.code}:export-import", round_trip, _file_changes)]


def _line_cases(item: Resource) -> list[Case]:
    out: list[Case] = []
    for line in item.lines:
        out += _one_line_cases(item, line)
    return out


def _one_line_cases(item: Resource, line: Resource) -> list[Case]:
    code = line.model.__kind__.code
    parent_read = item.model.__kind__.read

    def parent_right(world: World) -> None:
        record_id = _make(world, item)
        rights = rights_of_kind(item) - {parent_read}
        with world.context(world.organisation, rights) as ctx:
            assert not line_rows(ctx, line, record_id), "lines seen without record"
            reader: Any = line.kind.declared.spec.reader
            try:
                found = reader.ids(ctx, _query(), limit=_MANY)
            except REFUSALS:
                return
            assert not found, "lines listed without the record's right"

    def removed(world: World) -> None:
        record_id = _make(world, item)
        rights = rights_of_kind(item)
        with world.context(world.organisation, rights) as ctx:
            (row,) = line_rows(ctx, line, record_id)
            gone = {"id": row["id"], "version": row["version"], "remove": "1"}
            save(
                ctx,
                item,
                record_id,
                {},
                {code: [gone]},
                _version(ctx, item, record_id),
                key="kit:remove",
            )
            assert not line_rows(ctx, line, record_id), "the line is still there"
            told = ctx.db.scalars(
                sa.select(AuditEvent).where(
                    AuditEvent.tenant_id == ctx.tenant_id,
                    AuditEvent.entity_id.contains(record_id),
                )
            ).all()
            assert any(row["id"] in str(line.details) for line in told), (
                "history does not keep the removed line"
            )

    @contextmanager
    def keeps_no_history() -> Iterator[None]:
        with planted(doctype_resource, "_history_of_removed", lambda *args: None):
            yield

    out = [
        Case(f"{line.code}:parent-right", parent_right, _any_right),
        Case(f"{line.code}:removed", removed, keeps_no_history),
    ]
    return out


def _locking_step(item: Resource) -> Any:
    life = item.model.__kind__.lifecycle
    return next(
        (
            a
            for a in life.actions
            if life.start in a.from_states
            and a.to != life.start
            and not (a.job_only and _job_of(item, a) is None)
        ),
        None,
    )


def _lock_record(ctx: ListContext, item: Resource, record_id: str) -> None:
    """Take the record out of its first status, as a person would."""
    road = _step_road(item, _locking_step(item))
    road.finish(ctx, record_id, road.prepare(ctx, record_id))


def _locked_case(
    item: Resource,
    name: str,
    attempt: Callable[[ListContext, str], None],
    plant: Callable[[], AbstractContextManager[None]],
) -> Case:
    def run(world: World) -> None:
        record_id = _make(world, item)
        rights = rights_of_kind(item)
        with world.context(world.organisation, rights) as ctx:
            _lock_record(ctx, item, record_id)
        with world.context(world.organisation, rights) as ctx:
            step = ctx.db.begin_nested()
            try:
                attempt(ctx, record_id)
                ctx.db.flush()
            except (*REFUSALS, IntegrityError):
                step.rollback()
                return
            step.rollback()
        raise AssertionError(f"{name}: a locked record was changed")

    return Case(f"{item.code}:locked:{name}", run, plant)


@contextmanager
def _never_locked() -> Iterator[None]:
    """The record is left in its first status."""
    with planted(sys.modules[__name__], "_lock_record", lambda ctx, item, r: None):
        yield


def _unlocked(item: Resource) -> Callable[[], AbstractContextManager[None]]:
    """The definition says the kind has no statuses to be locked in."""

    @contextmanager
    def plant() -> Iterator[None]:
        model: Any = item.model
        held = model.__kind__
        model.__kind__ = replace(held, lifecycle=none("planted"))
        try:
            with _nothing_locks():
                yield
        finally:
            model.__kind__ = held

    return plant


def _locked_cases(item: Resource) -> list[Case]:
    """A record past its first status, changed by every road."""
    step = _locking_step(item)
    if step is None:
        return []
    life = item.model.__kind__.lifecycle
    spec = item.kind.declared.spec
    codes = {a.code for a in spec.actions}
    out: list[Case] = []
    if "change" in codes:

        def by_form(ctx: ListContext, record_id: str) -> None:
            seen = _version(ctx, item, record_id)
            key = f"kit:{uuid.uuid4().hex}"
            box = _new_box(item)
            was = _row(ctx, item, record_id)[box.name]
            new = "Late" if box.text else box.value(was, 0)[0]
            send(ctx, item, "change", record_id, {box.name: new}, seen, key=key)

        def by_api(ctx: ListContext, record_id: str) -> None:
            seen = _api_read(ctx, item, record_id)
            if not _api_change(ctx, item, record_id, seen):
                raise ActionRefused("locked")

        out.append(_locked_case(item, "change", by_form, _unlocked(item)))
        if not item.model.__kind__.screen_only:
            out.append(_locked_case(item, "api change", by_api, _unlocked(item)))

    def delete(ctx: ListContext, record_id: str) -> None:
        table = item.model.__table__
        ctx.db.execute(sa.delete(table).where(table.c.id == UUID(record_id)))

    out.append(_locked_case(item, "delete", delete, _never_locked))
    again = next((a for a in life.actions if step.to not in a.from_states), None)
    if again is not None:

        def act(ctx: ListContext, record_id: str) -> None:
            run_action(
                ctx,
                spec,
                again.code,
                record_id,
                _action_values(item, again.code, ctx, record_id),
                _version(ctx, item, record_id),
                key=f"kit:{uuid.uuid4().hex}",
            )

        out.append(_locked_case(item, f"action {again.code}", act, _never_locked))
    for line in item.lines:
        out += _locked_line_cases(item, line)
    return out


def _locked_line_cases(item: Resource, line: Resource) -> list[Case]:
    code = line.model.__kind__.code

    def saving(part: Callable[[ListContext, str], dict[str, str]]) -> Any:
        def attempt(ctx: ListContext, record_id: str) -> None:
            save(
                ctx,
                item,
                record_id,
                {},
                {code: [part(ctx, record_id)]},
                _version(ctx, item, record_id),
                key=f"kit:{uuid.uuid4().hex}",
            )

        return attempt

    def added(ctx: ListContext, record_id: str) -> dict[str, str]:
        return samples.line_values(ctx, line, item, by_maker=True)

    def changed(ctx: ListContext, record_id: str) -> dict[str, str]:
        row = line_rows(ctx, line, record_id)[0]
        new = samples.line_values(ctx, line, item, by_maker=True)
        return {**new, "id": row["id"], "version": row["version"]}

    def removed(ctx: ListContext, record_id: str) -> dict[str, str]:
        row = line_rows(ctx, line, record_id)[0]
        return {"id": row["id"], "version": row["version"], "remove": "1"}

    out = [
        _locked_case(item, f"{code} {name}", saving(part), _unlocked(item))
        for name, part in (
            ("added", added),
            ("changed", changed),
            ("removed", removed),
        )
    ]
    if line.model.__kind__.import_right:

        def take_in(ctx: ListContext, record_id: str) -> None:
            parent = line.model.__kind__.parent
            values = samples.values_for(
                ctx, line, given={parent: record_id}, by_maker=True
            )
            heading = {name: said for said, name in line.headings.items()}
            row = {heading[n]: v for n, v in values.items() if n in heading}
            _, refused = import_rows(ctx, line, [row], key=f"kit:{uuid.uuid4().hex}")
            if refused:
                raise ActionRefused(refused[0].word)

        out.append(_locked_case(item, f"{code} imported", take_in, _unlocked(item)))
    return out


# -- jobs ---------------------------------------------------------------------
def _run_job(ctx: ListContext, module: str, job: JobSpec) -> None:
    """The job's handler, called as a runner calls it."""
    handler = resolve_job_handler(job)
    now = datetime.now(UTC)
    handler(
        ctx.db,
        TenantScope(ctx.tenant_id),
        SimpleNamespace(
            tenant_id=ctx.tenant_id,
            module_code=module,
            job_code=job.code,
            generation=1,
            timer_id=uuid.uuid4(),
            idempotency_key=f"kit:{uuid.uuid4().hex}",
            attempt=1,
            scheduled_for=now,
            started_at=now,
        ),
    )


def _row(ctx: ListContext, item: Resource, record_id: str) -> dict[str, Any]:
    table = item.model.__table__
    found = ctx.db.execute(sa.select(table).where(table.c.id == UUID(record_id)))
    return dict(found.mappings().one())


def _job_case(item: Resource, module: str, job: JobSpec) -> Case:
    """A job touches neither another organisation's records nor a locked one,
    and what it changes says in history who did it."""

    def run(world: World) -> None:
        rights = rights_of_kind(item)
        own, stranger = _make(world, item), _make(world, item, world.other_organisation)
        locked = _make(world, item) if _locking_step(item) else None
        if locked:
            with world.context(world.organisation, rights) as ctx:
                _lock_record(ctx, item, locked)
        held = {}
        for organisation, record_id in (
            (world.other_organisation, stranger),
            (world.organisation, locked),
            (world.organisation, own),
        ):
            if record_id:
                with world.context(organisation, rights) as ctx:
                    held[record_id] = (organisation, _row(ctx, item, record_id))
        with world.context(world.organisation, rights) as ctx:
            _run_job(ctx, module, job)
        for record_id, (organisation, before) in held.items():
            with world.context(organisation, rights) as ctx:
                after = _row(ctx, item, record_id)
                if record_id != own:
                    assert after == before, "the job changed a record it must not"
                elif after != before:
                    told = ctx.db.scalar(
                        sa.select(sa.func.count())
                        .select_from(AuditEvent)
                        .where(
                            AuditEvent.tenant_id == ctx.tenant_id,
                            AuditEvent.entity_id.contains(record_id),
                            AuditEvent.actor_type.is_not(None),
                        )
                    )
                    assert told, "history does not say the job did it"

    @contextmanager
    def reaches_across() -> Iterator[None]:
        held = _row
        seen: list[str] = []

        def differs(ctx: ListContext, item: Resource, record_id: str) -> dict:
            row = held(ctx, item, record_id)
            if record_id in seen:
                row = {**row, "id": "changed"}
            seen.append(record_id)
            return row

        with planted(sys.modules[__name__], "_row", differs):
            yield

    return Case(f"{item.code}:job:{job.code}", run, reaches_across)


def _list_case(item: Resource) -> Case:
    """The list kit, on a sample read off records made here."""

    def run(world: World) -> None:
        rights = rights_of_kind(item)
        ids = [_make(world, item) for _ in range(2)]
        stranger = _make(world, item, world.other_organisation)
        sample = sample_of(
            item.kind.declared,
            context=world.context,
            rights=rights,
            organisation=world.organisation,
            ids=ids,
            other_organisation=world.other_organisation,
            strangers=[stranger],
        )
        with world.context(world.organisation, rights) as ctx:
            # earlier cases left records too: the sample is what the list holds
            reader: Any = item.kind.declared.spec.reader
            everything = reader.ids(ctx, _query(), limit=_MANY)
        assert_declared_list(
            item.kind.declared,
            item.data,
            context=world.context,
            sample=replace(sample, ids=frozenset(everything)),
        )

    return Case(f"{item.code}:list-kit", run, _any_right)


def _screen_cases(item: Resource) -> list[Case]:
    """A kind declared screen-only is served by no API route."""
    if not item.model.__kind__.screen_only:
        return []

    def run(world: World) -> None:
        paths = [route.path for route in item.api.routes if hasattr(route, "path")]
        _expect(paths, [], "API routes")

    @contextmanager
    def served() -> Iterator[None]:
        held = list(item.api.routes)
        item.api.add_api_route("/planted", lambda: None)
        try:
            yield
        finally:
            item.api.routes[:] = held

    return [Case(f"{item.code}:api:none", run, served)]


def kind_cases(
    item: Resource, records: RecordRegistry, jobs: Mapping[str, Any] | None = None
) -> list[Case]:
    """Every case of one resource. Over nothing it fails."""
    out = [
        case
        for road in roads_of(item, records)
        for case in _road_cases(item, road.name, road.rights)
    ]
    out += [
        (_job_step_case if step.job_only else _step_case)(item, step)
        for step in item.model.__kind__.lifecycle.actions
    ]
    out += _screen_cases(item)
    out += _company_cases(item)
    out += _parent_cases(item)
    out += _change_cases(item)
    out += _round_trip_cases(item)
    out += _line_cases(item)
    out += _locked_cases(item)
    out.append(_list_case(item))
    module = item.code.partition(".")[0]
    out += [
        _job_case(item, module, job)
        for job in (jobs or {}).get(module, ())
        if str(getattr(job.plane, "value", job.plane)) == "tenant"
    ]
    assert out, f"{item.code}: no case, so nothing is proven"
    return out


@contextmanager
def _rights_as_given() -> Iterator[None]:
    """A command asks the database what the person holds. The kit's person is
    given rights by the context, as its API road already answers them."""
    original = commands._permitted

    def permitted(ctx: ListContext, command: Any, actor_type: str) -> bool:
        if actor_type != "user":
            return original(ctx, command, actor_type)
        # a right nobody declared is refused live, so here too
        active_permissions().require(command.permission)
        return ctx.can(command.permission)

    with planted(commands, "_permitted", permitted):
        yield


def assert_case(case: Case, world: World) -> None:
    """The case passes, and fails with its protection taken out."""
    with _rights_as_given(), _status_watched() as raised:
        try:
            case.run(world)
        finally:
            if raised:
                raise StatusRefused(f"{case.id}: StatusByAction: {raised[0]}")
    with _rights_as_given(), case.plant():
        try:
            case.run(world)
        except Exception:
            return
    raise AssertionError(f"{case.id}: passed with its protection taken out")


@contextmanager
def arranged(*models: type) -> Iterator[None]:
    """For a recipe only: put a record in the status a case starts from, where
    the way there is not what is proven. Never around the press or the cause."""
    tables = [model.__table__ for model in models]  # type: ignore[attr-defined]
    with audit_record._steps_by_action(tables, tables):
        yield


#: (kind, action, cause) -> what causes it; the record's id is returned.
_CAUSED: dict[tuple[str, str, str], Callable[[World], str]] = {}


def caused(
    kind_code: str, action_code: str, cause: str, make: Callable[[World], str]
) -> None:
    """For a step taken on a cause (``follows=``), nobody pressing it: ``make``
    builds a record of the first organisation, lets the cause happen by the
    owner's own code (the event, the job), saves, and returns the record's id."""
    _CAUSED[(kind_code, action_code, cause)] = make


def _audit_details(ctx: ListContext, model: type, record_id: str) -> list[dict]:
    table = model.__table__  # type: ignore[attr-defined]
    names = {table.name, audit_record.record_type(table)}
    return [
        dict(event.details or {})
        for event in ctx.db.scalars(
            sa.select(AuditEvent).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.entity_type.in_(names),
                AuditEvent.entity_id == record_id,
            )
        )
    ]


def _status_of(ctx: ListContext, model: type, record_id: str) -> str:
    column = kind_of(model.__table__).lifecycle.column  # type: ignore[attr-defined,union-attr]
    row = ctx.db.get(model, UUID(record_id))
    said = None if row is None else getattr(row, column)
    return str(getattr(said, "value", said))


@contextmanager
def _without(model: type, step: Any, cause: str) -> Iterator[None]:
    """Only this step on this cause is refused; what the recipe needs before it
    goes on, and the case says so when it never came to the cause."""
    asked: list[str] = []
    real = audit_record._may_follow

    def may(module: Any, held: type, action: Any, said: str) -> bool:
        if held is model and action.code == step.code and said == cause:
            asked.append(said)
            return False
        return real(module, held, action, said)

    with planted(audit_record, "_may_follow", may):
        yield
    assert asked, f"{step.code} on {cause}: fell before its cause was asked"


def _keeps_history(model: type) -> bool:
    """What the kind's own declaration says: a kind without a history by decision
    writes no line that could name the cause."""
    declared = declaration_of(model.__table__)  # type: ignore[attr-defined]
    return declared is not None and declared.record


def _caused_case(model: type, step: Any, cause: str) -> Case:
    code = model.__kind__.code  # type: ignore[attr-defined]

    def run(world: World) -> None:
        make = _CAUSED.get((code, step.code, cause))
        if make is None:
            raise samples.NoSample(
                f"{code}.{step.code}: give a recipe for the cause {cause!r} (caused)"
            )
        record_id = make(world)
        with world.context(world.organisation, frozenset()) as ctx:
            _expect(_status_of(ctx, model, record_id), step.to, "the status")
            if _keeps_history(model):
                said = [d.get("cause") for d in _audit_details(ctx, model, record_id)]
                assert cause in said, f"no audit line of the record names {cause!r}"

    return Case(
        f"{code}:follows {step.code}:{cause}",
        run,
        lambda: _without(model, step, cause),
    )


def caused_cases() -> list[Case]:
    """Every cause every composed kind declares."""
    return [
        _caused_case(model, step, cause)
        for _, model in sorted(stepped_kinds().items())
        for step in model.__kind__.lifecycle.actions  # type: ignore[attr-defined]
        for cause in step.follows
    ]


@dataclass(frozen=True)
class Vote:
    """An item waiting for one person's vote."""

    model: type
    record_id: str
    #: The status after the vote.
    after: str
    #: Opens a context signed in as the voter, holding no right of the owner.
    voter: Callable[[], AbstractContextManager[ListContext]]
    #: Gives the vote by the road the approval screens use.
    cast: Callable[[ListContext], None]


def vote_case(case_id: str, make: Callable[[World], Vote]) -> Case:
    """A decision moves the record for somebody without the owner's right, and
    the audit line names the ground it ran on."""

    def run(world: World) -> None:
        vote = make(world)
        with vote.voter() as ctx:
            vote.cast(ctx)
        with vote.voter() as ctx:
            found = _status_of(ctx, vote.model, vote.record_id)
            _expect(found, vote.after, "the status")
            lines = _audit_details(ctx, vote.model, vote.record_id)
            assert any("ground" in d for d in lines), "no audit line names the ground"

    return Case(case_id, run, _nothing_opens_statuses)


def records_of(manifests: Mapping[str, Any]) -> RecordRegistry:
    """The registry of the installed modules' records."""
    return RecordRegistry(
        (code, record)
        for code, manifest in manifests.items()
        for record in manifest.records
    )


__all__ = [
    "REFUSALS",
    "Case",
    "Road",
    "StatusRefused",
    "Vote",
    "World",
    "add_road",
    "answers",
    "arranged",
    "assert_case",
    "caused",
    "caused_cases",
    "kind_cases",
    "press",
    "reach",
    "records_of",
    "rights_of_kind",
    "roads_of",
    "set_rule_runner",
    "stepped_kinds",
    "vote_case",
]
