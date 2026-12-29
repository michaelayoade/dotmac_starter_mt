"""Valid records made from the definitions, for the shared kits.

A value is made from what the field says (type, length, choices), and what a
record links to is made first. A module gives a sample of its own only where a
business rule refuses the made one::

    own_sample("invoice", lambda ctx, n: {"due": "2026-02-01"})

The kit's own cases ask with ``by_maker=True``: each record linked to is then
made by somebody who may make that kind (the person the case is about never
gets those rights), an optional link below the record itself stays empty, and a
needed choice takes the first answer offered. A walk asks without it, and makes
everything as the person it hired.

A walk also asks ``as_opened``: a tick box, a link that may be empty and a date
that may be empty, where it doesn't say them, stay as the form opens them:
unticked and empty unless the field or a setting says otherwise. A walk that
wants one ticked or filled says so.

A date nobody says is `day_of`: the company's day by its own clock, the same for
that company from the first ask on. No date here is written down.

A press takes only what the page offers. A given name the form has no box for,
or a box it needs left out, is refused here in words (`NotOffered`): dropped
quietly, a walk would go on and fail somewhere else, or not at all.

Everything is made through the product's own actions, never by an insert, so a
sample can't be a record the product could not hold. All data is made up.

`way_of` answers how the kit's cases make one of a kind: by its New; by the
action on its own list that stands for New (`new_is`); on a staff member's own
page; or born with the record it is a line of. A kind with none of these is not
made here.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from dotmac_kernel import audit_record
from dotmac_kernel.contributions import ContributionError, installed_datasets
from dotmac_kernel.datasets import OWN, named_data
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import field_of, kind_named, kind_of
from dotmac_kernel.doctype_resource import (
    Resource,
    all_resources,
    create_own,
    save,
)
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.list_action import run_action
from dotmac_kernel.list_of import _record_rights
from dotmac_kernel.lists import (
    ActionSpec,
    ListContext,
    ListSpec,
    action_field_options,
    asked_fields,
    rights_of,
)
from dotmac_kernel.portal_auth import open_rights
from dotmac_kernel.record_actions import _wired
from dotmac_kernel.record_forms import names_a_questionnaire
from dotmac_kernel.record_kind import _Links
from dotmac_kernel.record_secrets import HiddenAnswer
from dotmac_kernel.signed_in import SignedInPerson

#: A module's own values for one kind, over the made ones.
OwnSample = Callable[[ListContext, int], Mapping[str, str]]
_OWN: dict[str, OwnSample] = {}
#: A currency a module's money rules accept in a sample.
CURRENCY = "USD"
_COUNT = itertools.count(1)
_TOO_DEEP = 8
#: Set by `without_saving`: every New is asked for, nothing is saved.
_UNSAVED: ContextVar[bool] = ContextVar("unsaved_samples", default=False)


@contextmanager
def without_saving() -> Iterator[None]:
    """`make_record` goes its whole way, each New's ``offered()`` and every box
    it needs, and saves nothing: the id it answers is made up. No database."""
    token = _UNSAVED.set(True)
    try:
        yield
    finally:
        _UNSAVED.reset(token)


def unsaved() -> bool:
    """Whether `without_saving` is on: a sample that reads back what it made
    answers a made-up id then."""
    return _UNSAVED.get()


#: company -> the day its samples are dated, fixed at the first ask.
_DAYS: dict[UUID, date] = {}


def day_of(ctx: ListContext) -> date:
    """The day a date nobody says is filled with: the company's own, by the
    time of the first ask, and that one from then on. A walk that runs over
    midnight keeps it, while the product's today moves on."""
    if _UNSAVED.get():  # no database to say the company's zone, nothing is kept
        return datetime.now(UTC).date()
    found = _DAYS.get(ctx.tenant_id)
    if found is None:
        found = _DAYS[ctx.tenant_id] = company_day(ctx.db, ctx.tenant_id, ctx.now)
    return found


class NoSample(AssertionError):
    """The kit can't make a valid record; the module has to give a sample."""


class NotOffered(AssertionError):
    """A press with what the page doesn't offer, or without what it needs."""


def pressed(
    what: str,
    *,
    offered: Iterable[str],
    given: Mapping[str, Any],
    needed: Iterable[str] = (),
) -> None:
    """Refuse a press the page could not send."""
    held = {name for name, value in given.items() if value not in (None, "")}
    boxes = ", ".join(sorted(offered)) or "nothing"
    if extra := sorted(set(given) - set(offered)):
        raise NotOffered(
            f"{what}: the page does not offer {', '.join(extra)}; it offers {boxes}"
        )
    if short := sorted(set(needed) - held):
        raise NotOffered(
            f"{what}: the page needs {', '.join(short)}; "
            f"given: {', '.join(sorted(held)) or 'nothing'}"
        )


def record_action_boxes(model: type, code: str) -> tuple[set[str], set[str]]:
    """What the page of a record offers for one of its actions, and what of it
    it needs: the fields the action writes, its questions and the reason."""
    kind = kind_of(model.__table__)  # type: ignore[attr-defined]
    action = (
        None
        if kind is None
        else next((a for a in kind.record_actions if a.code == code), None)
    )
    if action is None:
        raise NotOffered(f"{model.__name__}: the page has no action {code}")
    try:
        command = _wired(model, code)
    except NotFoundError:
        command = None
    offered = {*action.own_sets, *(name for name, _ in action.ask)}
    needed = {
        name
        for name in action.own_sets
        if name not in action.optional
        and not isinstance(
            model.__table__.c[name].type,
            sa.Boolean,  # type: ignore[attr-defined]
        )
    }
    needed |= {
        name
        for name, asked in action.ask
        if name not in action.optional and not isinstance(asked, HiddenAnswer)
    }
    if action.line_sets:
        offered.add("lines")
    if action.adds_lines:
        offered.add("new_lines")
    if action.runs:
        offered.add("asked")
    if (
        command.needs_reason
        if command is not None
        else action.reason or action.reverses
    ):
        offered.add("reason")
        needed.add("reason")
    # the page asks a day only for a step that reverses; a step that books takes
    # today, so a day given to one would be a box no person is shown
    if action.reverses:
        offered.add("day")
    return offered, needed


def list_action_boxes(
    ctx: ListContext, action: ActionSpec, record_id: str | None
) -> tuple[set[str], set[str]]:
    """The boxes of a list's action as this person's form draws them, and those
    of them that may not be left empty."""
    fields = asked_fields(ctx, action, record_id)
    return (
        {f.name for f in fields},
        {f.name for f in fields if f.required and f.kind != "checkbox"},
    )


def own_sample(kind_code: str, make: OwnSample) -> None:
    _OWN[kind_code] = make


#: For the kit's own cases only: a walk that makes such a record is not touched.
_KIT: dict[str, OwnSample] = {}
_AROUND: dict[str, Callable[[], AbstractContextManager[Any]]] = {}
#: Rights the kit's person holds beside those the record itself asks.
_KIT_RIGHTS: dict[str, tuple[str, ...]] = {}


def kit_sample(
    kind_code: str,
    make: OwnSample,
    *,
    around: Callable[[], AbstractContextManager[Any]] | None = None,
    rights: tuple[str, ...] = (),
) -> None:
    """A module's values for the kit's cases (``by_maker``). ``around`` holds
    while the record is made: an outside system answered, nothing of the
    product's own. ``rights``: what the value given asks of the kit's person,
    added for this kind only."""
    _KIT[kind_code] = make
    if rights:
        _KIT_RIGHTS[kind_code] = rights
    if around is not None:
        _AROUND[kind_code] = around


def around(item: Resource) -> AbstractContextManager[Any]:
    """What holds while the kit's cases make or send one of this kind: the
    outside system its sample stands in for, where it has one."""
    return _AROUND.get(item.model.__kind__.code, nullcontext)()


@dataclass(frozen=True)
class _ByList:
    """A kind whose New is on a list declared by hand: no resource makes it."""

    spec: ListSpec
    values: OwnSample
    found: Callable[[ListContext, str], str] | None


_BY_LIST: dict[str, _ByList] = {}


def new_by(
    kind_codes: tuple[str, ...],
    spec: ListSpec,
    values: OwnSample,
    *,
    found: Callable[[ListContext, str], str] | None = None,
) -> None:
    """How the kit makes a linked record of a kind without a resource: the
    list's own declared New is pressed with these values. ``found`` reads the
    id that is linked to off the record the press made."""
    for code in kind_codes:
        _BY_LIST[code] = _ByList(spec, values, found)


def made_by_list(kind_code: str) -> bool:
    return kind_code in _BY_LIST


def press_new(ctx: ListContext, kind_code: str) -> str:
    """A new record by that list's New, as somebody who may press it."""
    said = _BY_LIST[kind_code]
    action = said.spec.action("create")
    rights = {said.spec.read, *rights_of(action.permission), *_box_reads(action)}
    maker = _with_actor(replace(ctx, permissions=frozenset(rights)))
    values = dict(said.values(maker, next(_COUNT)))
    if _UNSAVED.get():
        if not maker.can(action.permission):
            raise NotOffered(f"{kind_code}: its list's New is not for this person")
        if action.offered is not None:
            pressed(
                f"{kind_code}.create",
                offered=action.offered(maker, None),
                given=values,
                needed=[
                    f.name
                    for f in action.fields
                    if f.required and f.kind != "checkbox" and f.name not in values
                ],
            )
        return str(uuid.uuid4())
    done = run_action(
        maker,
        said.spec,
        "create",
        "",
        values,
        None,
        key=f"sample:{uuid.uuid4().hex}",
    )
    record_id = str(done.record_id)
    return record_id if said.found is None else said.found(maker, record_id)


#: kind -> the action on its own list that makes one.
_NEW_IS: dict[str, str] = {}
#: Who stands for a member of staff on their own pages.
_PERSON: list[Callable[[ListContext], UUID]] = []


def new_is(kind_code: str, action_code: str) -> None:
    """The kind has no action called ``create``: this one, on its own list, is
    its New."""
    _NEW_IS[kind_code] = action_code


#: Lines their head's New does not make.
_BORN_APART: set[str] = set()


def born_apart(kind_code: str) -> None:
    """The kind is a line of a record that something else than making that
    record adds, so making the head gives none."""
    _BORN_APART.add(kind_code)


#: The kind `own_person` makes a record of, where it says so.
_PERSON_KIND: list[str] = []


def own_person(make: Callable[[ListContext], UUID], *, makes: str = "") -> None:
    """A person of the staff, made for a record sent on their own page. ``makes``:
    the kind whose record makes them, asked for by `without_saving`."""
    _PERSON[:] = [make]
    _PERSON_KIND[:] = [makes] if makes else []


def head_of(item: Resource) -> Resource | None:
    """The record the kind is a line of."""
    return next(
        (r for r in all_resources() if any(x.code == item.code for x in r.lines)),
        None,
    )


def way_of(item: Resource) -> str | None:
    """How one of these is made: ``new``, ``list``, ``own``, ``line``; None
    where nothing declared says."""
    if _new_of(item) is not None:
        return "new"
    if item.model.__kind__.code in _NEW_IS:
        return "list"
    head = head_of(item)
    sent = [s.audience for s in item.model.__kind__.shown if s.creates]
    if sent:  # made on a person's own page; only a staff member is signed in
        if OWN not in sent or item.sent_by is None:
            return None
        return "own" if head is None or way_of(head) == "own" else None
    if item.model.__kind__.code in _BORN_APART:
        return None
    if head is not None and way_of(head) is not None:
        return "line"
    return None


def cannot_make(item: Resource, seen: tuple[str, ...] = ()) -> str:
    """Why the declarations say the kit can't make one; empty where they don't.
    No way of its own, or a box that needs a record with none. What only a run
    can tell (the choices a list offers, the business rules) is not judged."""
    how = way_of(item)
    if how is None:
        return "no declared way"
    head = head_of(item)
    if how == "line" or (how == "own" and head is not None):
        assert head is not None
        if said := cannot_make(head, (*seen, item.code)):
            return said
    if how in ("line", "own"):
        return ""
    code = _NEW_IS.get(item.model.__kind__.code, "create")
    parts = [(item, code)]
    if how == "new":
        parts += [(x, "create") for x in item.lines if _new_of(x) is not None]
    for part, action_code in parts:
        action = next(
            a for a in part.kind.declared.spec.actions if a.code == action_code
        )
        parent = part.model.__kind__.parent if part is not item else ""
        for field in action.fields:
            column = part.model.__table__.columns.get(field.name)
            said = None if column is None else field_of(column)
            if said is None or not (said.link or said.outside) or field.name == parent:
                continue
            linked = said.link or said.outside.kind  # type: ignore[union-attr]
            if not (field.required or not column.nullable):
                continue
            target = resource_of_kind(linked)
            if target is None:
                if not made_by_list(linked):
                    return f"needs a {linked}"
            elif target is not item and target.code not in (*seen, item.code):
                if cannot_make(target, (*seen, item.code)):
                    return f"needs a {linked}"
    return ""


def resource_of_kind(kind_code: str) -> Resource | None:
    return next(
        (r for r in all_resources() if r.model.__kind__.code == kind_code), None
    )


def _value(column: sa.Column[Any], n: int, day: date) -> str:
    said = field_of(column)
    held = column.type
    if names_a_questionnaire(column):  # chosen from the declared ones, or none
        return ""
    if said is not None and said.choices:
        return said.choices[0]
    if said is not None and said.is_currency:
        return CURRENCY
    if said is not None and said.form == "email":
        return f"sample{n}@example.org"
    if said is not None and said.form == "phone":
        return f"+1555{n:07d}"
    if isinstance(held, sa.Boolean):
        return "1"
    if isinstance(held, sa.Integer):
        return str(max(1, (said.least if said else None) or 1))
    if isinstance(held, sa.Numeric):
        return str(max(1, (said.least if said else None) or 1))
    if isinstance(held, sa.DateTime):
        return f"{day.isoformat()}T10:00"
    if isinstance(held, sa.Date):
        return day.isoformat()
    length = getattr(held, "length", None) or 40
    # the number stays when the column is short: unique fields stay unique
    tail = str(n)
    return f"Sample {tail}"[:length] if length >= len(tail) + 7 else tail[-length:]


def _no_word_fits(field: Any, said: Any) -> bool:
    """A box of a column that a made-up word is refused in: an id with no key
    (``reference``), or a choice from a live list."""
    if said is not None and (said.choices or said.is_currency):
        return False
    if said is not None and said.reference:
        return True
    return callable(field.options) or field.kind == "record"


def _new_of(item: Resource) -> ActionSpec | None:
    """The kind's New, or None where no person makes one by a form."""
    spec = item.kind.declared.spec
    return next((a for a in spec.actions if a.code == "create"), None)


def _box_reads(action: ActionSpec) -> set[str]:
    """The rights to read what each link box of the action names: the data's and
    its titles'. No right to make any of it (`D-1978`)."""
    try:
        installed = installed_datasets()
    except ContributionError:
        return set()  # nothing is composed
    found: set[str] = set()
    for field in action.fields:
        if isinstance(field.options, _Links):
            if data := named_data(field.options.code, installed):
                found.update(_record_rights(data))
    return found


def rights_of_kind(item: Resource) -> frozenset[str]:
    """Every right any road of the record, its lines or its parents asks, and
    the right to read what New's boxes, its lines' and its asks' choose from."""
    found: set[str] = set(_KIT_RIGHTS.get(item.model.__kind__.code, ()))
    for one in (item, *item.lines):
        kind = one.model.__kind__
        found |= {kind.read, kind.change, kind.export_right, kind.import_right}
        found |= {a.right for a in kind.lifecycle.actions}
        found.add(one.data.permission)
        for name in kind.parents:
            said = one.model.__table__.columns[name].info["dotmac_field"]
            above = kind_named(said.link) if said.link else None
            if above is not None:
                found |= {above[0].read, above[0].change}
        new = {"create", _NEW_IS.get(kind.code, "create")}
        for action in one.kind.declared.spec.actions:
            found |= set(rights_of(action.permission))
            if action.code in new:
                found |= _box_reads(action)
    return frozenset(r for r in found if r)


def _maker(ctx: ListContext, item: Resource) -> ListContext:
    """Somebody who may make that kind: for one linked record, never handed on
    to the person a case is about."""
    return replace(ctx, permissions=rights_of_kind(item))


def _with_actor(ctx: ListContext) -> ListContext:
    """A list's own command reads who presses off the person, which the kit's
    context doesn't carry: the same person, named."""
    if ctx.actor is not None:
        return ctx
    return replace(ctx, actor=SimpleNamespace(id=UUID(ctx.actor_id)))


def resource_named(code: str) -> Resource | None:
    """By its full name (``billing.invoice``), as a portal's address names it,
    or by its kind's own word."""
    return next((r for r in all_resources() if r.code == code), None) or (
        resource_of_kind(code)
    )


def _first_answer(
    ctx: ListContext, item: Resource, field: Any, depth: int
) -> str | None:
    """The first answer the question offers, or a record made for it."""

    def made(target: Resource) -> str:
        return make_record(
            _maker(ctx, target), target, depth=depth + 1, by_maker=True, below=True
        )

    if field.kind == "record" and not callable(field.options):
        if made_by_list(field.record):
            return press_new(ctx, field.record)
        target = resource_named(field.record)
        if target is None:
            raise NoSample(f"{item.code}.{field.name}: no way to make a {field.record}")
        return made(target)
    # a record box composed into a select of records: the record is still made
    if isinstance(field.options, _Links):
        code = field.options.code
        if made_by_list(code):
            return press_new(ctx, code)
        target = resource_named(code)
        if target is not None and target is not item and way_of(target) is not None:
            return made(target)
    if not callable(field.options) and not field.options:
        return None
    offered = action_field_options(ctx, field)
    return str(offered[0][0]) if offered else None


def _asked_word(field: Any, n: int, day: date) -> str:
    """A made answer of a question's own kind."""
    if field.kind == "date" or field.value_type == "date":
        return day.isoformat()
    if field.kind == "number" or field.value_type in ("integer", "decimal", "money"):
        return str(field.min_value or 1)
    if field.kind == "email":
        return f"sample{n}@example.org"
    return f"Sample {n}"


def values_for(
    ctx: ListContext,
    item: Resource,
    *,
    given: Mapping[str, str] | None = None,
    skip: tuple[str, ...] = (),
    depth: int = 0,
    by_maker: bool = False,
    below: bool = False,
    action_code: str = "create",
    own_page: bool = False,
    as_opened: bool = False,
) -> dict[str, str]:
    """What the create action is told for one new record. ``skip`` leaves fields
    out (a line's link to its record is set when it is saved with it). ``below``:
    this record is made because another one links to it. ``as_opened``: a box
    nobody says is left as the form opens it, where the form may be saved so."""
    if depth > _TOO_DEEP:
        raise NoSample(f"{item.code}: its links never end")
    n = next(_COUNT)
    if own_page:
        said_own = next(
            x for x in item.model.__kind__.shown if x.audience == OWN and x.creates
        )
        offered: tuple[str, ...] = said_own.creates
        asked = {name: item.own_asked[name][0] for name in offered}
        start = None
    else:
        action = next(
            (a for a in item.kind.declared.spec.actions if a.code == action_code),
            None,
        )
        if action is None:
            raise NoSample(f"{item.code}: it has no New")
        offered = (
            tuple(f.name for f in action.fields)
            if action.offered is None
            else action.offered(ctx, None)
        )
        asked = {f.name: f for f in action.fields}
        start = action.start
    held = item.model.__kind__.code
    own = dict(_OWN[held](ctx, n)) if held in _OWN else {}
    if by_maker and held in _KIT:
        own.update(_KIT[held](ctx, n))
    given = given or {}
    what = f"{item.code}.{'own' if own_page else action_code}"
    pressed(what, offered=offered, given=dict.fromkeys(given, "-"))
    own.update(given)
    table = item.model.__table__
    out: dict[str, str] = {}
    linked: set[str] = set()
    # what the form opens with fills a box nobody types in
    opened = {} if start is None else start(ctx)
    for name in offered:
        if name in skip:
            continue
        if name in own:
            out[name] = own[name]
            continue
        field, column = asked[name], table.columns.get(name)
        said = None if column is None else field_of(column)
        if (
            as_opened
            and column is not None
            and isinstance(column.type, sa.Boolean)
            and not field.required  # a box that must be ticked is ticked
        ):
            out[name] = opened.get(name, "")
            continue
        dated = column is not None and isinstance(column.type, sa.Date | sa.DateTime)
        if as_opened and column is not None and dated:
            if opened.get(name):
                out[name] = opened[name]
                continue
            if column.nullable and not field.required:
                out[name] = ""
                continue
        if said is not None and (said.link or said.outside):
            code = said.link or said.outside.kind  # type: ignore[union-attr]
            target = resource_of_kind(code)
            needed = field.required or not column.nullable
            if by_maker and target is None and made_by_list(code):
                if needed or (not below and code not in linked):
                    out[name] = press_new(ctx, code)
                    linked.add(code)
                continue
            # one link to a record itself may be empty (a tree's parent)
            if target is item or target is None:
                if needed:
                    raise NoSample(f"{item.code}.{name}: no way to make a {code}")
                continue
            if as_opened and not needed:
                if name in opened:
                    out[name] = opened[name]
                continue
            if by_maker and not needed and (below or cannot_make(target)):
                continue
            if needed or code not in linked:
                out[name] = make_record(
                    _maker(ctx, target) if by_maker else ctx,
                    target,
                    depth=depth + 1,
                    by_maker=by_maker,
                    below=True,
                    as_opened=as_opened,
                )
                linked.add(code)
        elif column is not None and _no_word_fits(field, said):
            if name in opened:
                out[name] = opened[name]
            elif not field.required:
                out[name] = ""
            else:
                answer = _first_answer(ctx, item, field, depth) if by_maker else None
                if answer is None:
                    raise NoSample(f"{item.code}.{name}: a walk or a sample says which")
                out[name] = answer
        elif column is not None:
            out[name] = _value(column, n, day_of(ctx))
        elif field.required:
            if callable(field.options) or field.kind == "record":
                answer = _first_answer(ctx, item, field, depth) if by_maker else None
                if answer is None:
                    raise NoSample(
                        f"{item.code}.{name}: an asked choice needs a sample"
                    )
                out[name] = answer
            elif field.options:
                out[name] = field.options[0][0]
            else:
                out[name] = (
                    _asked_word(field, n, day_of(ctx)) if by_maker else f"Sample {n}"
                )
    pressed(
        what,
        offered=offered,
        given=out,
        needed=[
            name
            for name in offered
            if asked[name].required
            and asked[name].kind != "checkbox"
            and name not in skip
            and not out.get(name)
            and name not in opened
        ],
    )
    return out


def line_values(
    ctx: ListContext,
    line: Resource,
    parent: Resource,
    depth: int = 0,
    *,
    by_maker: bool = False,
    below: bool = False,
    as_opened: bool = False,
) -> dict[str, str]:
    """One new line as it is saved with its record: everything but the link."""
    above = line.model.__kind__.parent
    return values_for(
        ctx,
        line,
        skip=(above,),
        depth=depth + 1,
        by_maker=by_maker,
        below=below,
        as_opened=as_opened,
    )


def make_record(
    ctx: ListContext,
    item: Resource,
    *,
    given: Mapping[str, str] | None = None,
    lines: int = 1,
    depth: int = 0,
    by_maker: bool = False,
    below: bool = False,
    as_opened: bool = False,
) -> str:
    """A new record, with ``lines`` lines of each line kind; returns its id.
    A line kind without New is passed over: its record makes those itself."""
    ctx = _with_actor(ctx)  # a New may read who presses
    how = way_of(item) if by_maker else "new"
    if how in ("list", "own", "line") and given:
        raise NoSample(f"{item.code}: nothing is given to a record made this way")
    # what holds while it is saved is not needed where nothing is
    stood_in = around(item) if by_maker and not _UNSAVED.get() else nullcontext()
    with stood_in:
        if how == "list":
            return _pressed_on_list(ctx, item, depth, below)
        if how == "own":
            if not _PERSON:
                raise NoSample(
                    f"{item.code}: no person for their own page (own_person)"
                )
            if not _UNSAVED.get():
                party_id = _PERSON[0](ctx)
            else:
                for code in _PERSON_KIND:
                    person = resource_named(code)
                    assert person is not None, f"no kind {code!r}"
                    make_record(
                        _maker(ctx, person), person, depth=depth + 1, by_maker=True
                    )
                party_id = uuid.uuid4()
            return _sent_by_person(ctx, item, party_id, depth, below)
        if how == "line":
            return _born_with_head(ctx, item, depth, below)
        return _saved(ctx, item, given, lines, depth, by_maker, below, as_opened)


def _rows_of(ctx: ListContext, item: Resource, *where: Any) -> set[str]:
    table = item.model.__table__
    ctx.db.flush()
    query = sa.select(table.c.id).where(table.c.tenant_id == ctx.tenant_id, *where)
    return {str(found) for found in ctx.db.scalars(query)}


def _pressed_on_list(ctx: ListContext, item: Resource, depth: int, below: bool) -> str:
    """New under its own name: it leaves one new record, and that one is taken."""
    code = _NEW_IS[item.model.__kind__.code]
    values = values_for(
        ctx, item, depth=depth, by_maker=True, below=below, action_code=code
    )
    if _UNSAVED.get():
        return str(uuid.uuid4())
    before = _rows_of(ctx, item)
    run_action(
        _with_actor(ctx),
        item.kind.declared.spec,
        code,
        "",
        values,
        None,
        key=f"sample:{uuid.uuid4().hex}",
    )
    new = _rows_of(ctx, item) - before
    if len(new) != 1:
        raise NoSample(f"{item.code}.{code}: it left {len(new)} new records, not one")
    return new.pop()


def _born_with_head(ctx: ListContext, item: Resource, depth: int, below: bool) -> str:
    """A line its record makes itself: make the record, take a line of it."""
    head = head_of(item)
    assert head is not None
    head_id = make_record(
        _maker(ctx, head), head, depth=depth + 1, by_maker=True, below=below
    )
    if _UNSAVED.get():
        return str(uuid.uuid4())
    above = item.model.__table__.c[item.model.__kind__.parent]
    found = sorted(_rows_of(ctx, item, above == UUID(head_id)))
    if not found:
        raise NoSample(f"{item.code}: the {head.code} was born without one")
    return found[0]


@contextmanager
def _on_own_page(
    ctx: ListContext, item: Resource, party_id: UUID
) -> Iterator[ListContext]:
    """That person signed in to their own pages, holding the right to send this
    kind; the session asks as before afterwards."""
    keys = (audit_record._ACTOR, audit_record._SIGNED_IN)
    before = {key: ctx.db.info[key] for key in keys if key in ctx.db.info}
    right = item.model.__kind__.audience_right(OWN, "create")
    rights = open_rights(ctx.db, ctx.tenant_id, OWN) | {right}
    person = SignedInPerson(
        id=party_id,
        tenant_id=ctx.tenant_id,
        display_name="Made-up person",
        email=None,
        audience=OWN,
        permissions=frozenset(rights),
    )
    audit_record.set_audit_actor(
        ctx.db, actor_type="user", actor_id=str(party_id), tenant_id=ctx.tenant_id
    )
    audit_record.as_signed_in(ctx.db, person)
    try:
        yield replace(
            ctx,
            actor=person,
            actor_id=str(party_id),
            permissions=person.permissions,
            audience=OWN,
        )
        ctx.db.flush()
    finally:
        for key in keys:
            ctx.db.info.pop(key, None)
        ctx.db.info.update(before)


def _sent_by_person(
    ctx: ListContext,
    item: Resource,
    party_id: UUID,
    depth: int,
    below: bool,
) -> str:
    """A record sent on a person's own page; a line goes on a record of their
    own, sent first. Its links are made before they sign in."""
    head = head_of(item)
    parent = (
        None
        if head is None
        else UUID(_sent_by_person(ctx, head, party_id, depth + 1, below))
    )
    skip = () if head is None else (item.model.__kind__.parent,)
    values = values_for(
        ctx,
        item,
        skip=skip,
        depth=depth,
        by_maker=True,
        below=below,
        own_page=True,
    )
    if _UNSAVED.get():
        return str(uuid.uuid4())
    with _on_own_page(ctx, item, party_id) as theirs:
        made = create_own(theirs, item, values, uuid.uuid4().hex, parent)
    return str(made)


def _saved(
    ctx: ListContext,
    item: Resource,
    given: Mapping[str, str] | None,
    lines: int,
    depth: int,
    by_maker: bool,
    below: bool,
    as_opened: bool,
) -> str:
    values = values_for(
        ctx,
        item,
        given=given,
        depth=depth,
        by_maker=by_maker,
        below=below,
        as_opened=as_opened,
    )
    parts = {
        line.model.__kind__.code: [
            line_values(
                ctx,
                line,
                item,
                depth,
                by_maker=by_maker,
                below=below,
                as_opened=as_opened,
            )
            for _ in range(lines)
        ]
        for line in item.lines
        if _new_of(line) is not None
    }
    if _UNSAVED.get():
        return str(uuid.uuid4())
    return save(ctx, item, None, values, parts, None, key=f"sample:{uuid.uuid4().hex}")


__all__ = [
    "CURRENCY",
    "NoSample",
    "NotOffered",
    "OwnSample",
    "around",
    "born_apart",
    "cannot_make",
    "head_of",
    "kit_sample",
    "line_values",
    "list_action_boxes",
    "made_by_list",
    "make_record",
    "new_by",
    "new_is",
    "own_person",
    "own_sample",
    "press_new",
    "pressed",
    "record_action_boxes",
    "resource_named",
    "resource_of_kind",
    "rights_of_kind",
    "values_for",
    "way_of",
    "without_saving",
    "unsaved",
]
