"""One money journey, played by the ordinary actions, and what each must hold.

A journey is its steps in order. `play` runs them and then asks of every one of
them what no journey may break: the step done twice adds no money row (5), a
fault halfway leaves none (10), the other company's money is untouched (11),
and at the end the money is whole. A step saves through the product's own
commands under one key; nothing here writes a table.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol
from uuid import UUID

import pytest
from dotmac_kernel import commands, record_actions
from dotmac_kernel.action_preview import PreviewAsked, asking
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.doctype_resource import Resource, save
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.list_action import ActionFailed, ActionForbidden, run_action
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World, _rights_as_given
from dotmac_kernel.testing.money_checks import (
    assert_money_whole,
    assert_nothing_left,
    company_rows,
    money_rows,
)

#: A refusal for lack of a right: a button says it one way, a plain step another.
NO_RIGHT = (ActionForbidden, ForbiddenError)


@dataclass
class Held:
    """What earlier steps made, and what a repeated step sends again."""

    ids: dict[str, str] = field(default_factory=dict)
    sent: dict[str, Any] = field(default_factory=dict)
    run: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass(frozen=True)
class Step:
    name: str
    kinds: tuple[str, ...]
    run: Callable[[ListContext, Held, str], None]
    #: Whether it books or moves money: repeated, and faulted halfway.
    money: bool = False
    #: What the person doing the step holds: these and nothing else.
    rights: tuple[str, ...] = ()


class Acting(Protocol):
    """The people of a walk: the example company's (``people.Cast``) or those of
    a small application (``reference_app.Company``)."""

    def acting(self, name: str, role: str) -> AbstractContextManager[ListContext]: ...


class Missing(AssertionError):
    """A journey the line can't play yet. It fails and names what is missing."""


def gap(owner: str, what: str) -> str:
    """One step a walk could not play, and whose it is."""
    return f"[{owner}] {what}"


def later(topic: str, what: str, *, decided: str, paper: str) -> str:
    """A part the owner decided for later or left out, with the day he decided
    and the paper it stands in. Said as a statement of the walk, never raised:
    the journey is written without it, and the journeys page lists it apart.
    The page refuses a topic nobody decided (``journey_register``)."""
    return f"[later, by decision] {topic}: {what} ({decided}, {paper})"


def kind(code: str) -> Resource:
    item = samples.resource_of_kind(code)
    if item is None:
        raise Missing(f"no resource for {code}")
    return item


def carry_out(
    ctx: ListContext,
    model: type,
    action: str,
    record_id: UUID,
    *,
    key: str,
    values: dict[str, str] | None = None,
    own_code: str = "",
    **more: Any,
) -> Any:
    """One action of a record by the road its page uses: a step of the record's
    lifecycle is the kernel's ``carry_out``; a module's own action on a record
    without steps (billing's, for one) is run as the page's button runs it."""
    said = kind_of(model.__table__)  # type: ignore[attr-defined]
    steps = () if said is None else said.lifecycle.actions
    step = next((a for a in steps if a.code == action), None)
    # one that shows its answer first is confirmed from its page's button, below
    if step is not None and step.works_out is None:
        offered, needed = samples.record_action_boxes(model, action)
        typed = dict(values or {}) | {
            name: more[name] for name in ("reason", "day") if more.get(name)
        }
        samples.pressed(
            f"{said.code}.{action}", offered=offered, needed=needed, given=typed
        )
        return record_actions.carry_out(
            ctx,
            model,
            action,
            record_id,
            key=commands.Key("form", key),
            values=values,
            **more,
        )
    assert said is not None and (step is not None or not more), (
        model.__name__,
        action,
        more,
    )
    spec = kind(said.code).kind.declared.spec
    values = dict(values or {}) | {
        name: more[name] for name in ("reason", "day") if more.get(name)
    }
    if step is not None:
        _as_the_form_names(spec, action, values)
    _fits(ctx, spec, action, str(record_id), values)
    version = spec.version
    seen = (
        None
        if version is None or version.read is None
        else version.read(ctx, str(record_id))
    )
    return _press(
        ctx, spec, action, str(record_id), values, seen, key=key, own_code=own_code
    )


def _as_the_form_names(spec: Any, action: str, values: dict[str, str]) -> None:
    """A step that shows its answer first is pressed on its form, which names the
    reason, the day and a field the step writes differently from the step itself.
    The names are read from the declared action; one the form does not ask keeps
    its name and is refused."""
    asked = {f.name for f in spec.action(action).fields}
    reason = "why_now" if "why_now" in asked else "why"
    for name in [n for n in values if n not in asked]:
        box = {"reason": reason, "day": "on_day"}.get(name, f"set_{name}")
        if box in asked:
            values[box] = values.pop(name)


def _press(
    ctx: ListContext,
    spec: Any,
    action: str,
    record_id: str,
    values: dict[str, str],
    seen: Any,
    *,
    key: str,
    own_code: str = "",
) -> Any:
    """The button of a page. One that works its answer out is pressed as a person
    presses it: the answer is asked for and read, then confirmed with its seal
    (D-1475)."""

    def once() -> Any:
        return run_action(
            ctx,
            spec,
            action,
            record_id,
            values,
            seen,
            key=key,
            own_code=own_code,
        )

    if spec.action(action).works_out is None:
        return once()
    try:
        with asking(""):
            done = once()
    except PreviewAsked as shown:
        answer = shown.preview
    else:
        # a form sent twice is answered from the first time, and nothing is shown
        assert done.replayed, f"{spec.code}.{action}: done without showing its answer"
        return done
    assert answer.worked is not None, f"{spec.code}.{action}: showed no answer"
    with asking(answer.seal):
        return once()


def _fits(
    ctx: ListContext,
    spec: Any,
    action: str,
    record_id: str,
    values: dict[str, str],
) -> None:
    """The answers of a list's action are the boxes its form draws."""
    offered, needed = samples.list_action_boxes(ctx, spec.action(action), record_id)
    samples.pressed(
        f"{spec.code}.{action}", offered=offered, needed=needed, given=values
    )


def asked_in_new(ctx: ListContext, code: str) -> set[str]:
    """The names New offers for a record of ``code``."""
    spec = kind(code).kind.declared.spec
    action = spec.action("create")
    if action.offered is None:
        return {f.name for f in action.fields}
    return set(action.offered(ctx, None))


def make(
    ctx: ListContext,
    held: Held,
    key: str,
    name: str,
    code: str,
    *,
    given: dict[str, str] | None = None,
    lines: dict[str, list[dict[str, str]]] | None = None,
) -> str:
    """A new record by its create action, with the lines given."""
    item = kind(code)
    if name not in held.sent:
        parts = {
            line.model.__kind__.code: [
                _line(ctx, line, extra)
                for extra in (lines or {}).get(line.model.__kind__.code, [])
            ]
            for line in item.lines
        }
        if extra := sorted(set(lines or {}) - set(parts)):
            raise samples.NotOffered(
                f"{code}: the form has no lines {', '.join(extra)}; "
                f"it has {', '.join(sorted(parts)) or 'none'}"
            )
        held.sent[name] = (
            samples.values_for(ctx, item, given=given, as_opened=True),
            parts,
        )
    values, parts = held.sent[name]
    held.ids[name] = save(ctx, item, None, values, parts, None, key=key)
    return held.ids[name]


def _line(ctx: ListContext, line: Resource, extra: dict[str, str]) -> dict[str, str]:
    action = line.kind.declared.spec.action("create")
    offered, _needed = samples.list_action_boxes(ctx, action, None)
    samples.pressed(f"{line.code}.create", offered=offered, given=extra)
    above = line.model.__kind__.parent
    # what the walk says goes in first: a link it gives is not made (D-2566)
    made = samples.values_for(
        ctx, line, given=extra, skip=(above,), depth=1, as_opened=True
    )
    return {**made, **extra}


def act(
    ctx: ListContext,
    held: Held,
    key: str,
    name: str,
    code: str,
    action: str,
    *,
    values: dict[str, str] | None = None,
    own_code: str = "",
) -> None:
    """One action of a record with its answers, on the version it had the first
    time. ``own_code``: where the action asks the presser's own code."""
    spec = kind(code).kind.declared.spec
    record_id = held.ids[name]
    if key not in held.sent:
        current = spec.version
        held.sent[key] = (
            None
            if current is None or current.read is None
            else current.read(ctx, record_id)
        )
    answers = held.sent.setdefault(f"{key}:answers", values or {})
    _fits(ctx, spec, action, record_id, answers)
    _press(
        ctx,
        spec,
        action,
        record_id,
        answers,
        held.sent[key],
        key=key,
        own_code=own_code,
    )


class _Halfway(Exception):
    pass


def _break(db: Any, step: str) -> None:
    raise _Halfway(step)


def play(world: World, steps: list[Step], *, answered: set[int]) -> None:
    """Every step, each money step twice and once broken; then the money."""
    missing = sorted({k for s in steps for k in s.kinds} - _known())
    if missing:
        raise Missing(f"the line has no resource for: {', '.join(missing)}")
    held = Held()

    def rights(step: Step) -> frozenset[str]:
        return frozenset(step.rights)

    def money_of(company: UUID, step: Step) -> dict[str, str]:
        with world.context(company, rights(step)) as ctx:
            return money_rows(ctx.db, company)

    def perform(step: Step) -> None:
        # a command asks what the step's person was given, as the kit asks it
        with (
            _rights_as_given(),
            world.context(world.organisation, rights(step)) as ctx,
        ):
            step.run(ctx, held, f"journey:{held.run}:{step.name}")

    broken = 0
    others = money_of(world.other_organisation, steps[0])
    for step in steps:
        if step.money:
            before = money_of(world.organisation, step)
            with (
                planted(commands, "_wrote", _break),
                pytest.raises((_Halfway, ActionFailed)),
            ):
                perform(step)
            assert (
                money_of(world.organisation, step) == before
            ), f"{step.name}: a fault halfway left money rows"
            broken += 1
        perform(step)
        if step.money:
            once = money_of(world.organisation, step)
            perform(step)
            assert (
                money_of(world.organisation, step) == once
            ), f"{step.name}: done twice"
    assert broken, "no step books anything: the journey proves nothing about money"
    assert (
        money_of(world.other_organisation, steps[0]) == others
    ), "another company's money changed"
    with world.context(world.organisation, rights(steps[-1])) as ctx:
        assert_money_whole(ctx.db, world.organisation, expected=answered)


def run_once(world: World, steps: list[Step], *, answered: set[int]) -> None:
    """In `play`'s place, where one press of the walk is broken off: each step
    once, in order. What `play` asks stays the walk's own case."""
    held = Held()
    for step in steps:
        with (
            _rights_as_given(),
            world.context(world.organisation, frozenset(step.rights)) as ctx,
        ):
            step.run(ctx, held, f"journey:{held.run}:{step.name}")


@contextmanager
def _savepoint(db: Any) -> Iterator[Any]:
    db.flush()
    with db.begin_nested():
        yield db


@contextmanager
def broken_off(
    module: Any,
    name: str,
    at: Callable[[tuple[Any, ...], dict[str, Any]], bool],
    *,
    on: Callable[[tuple[Any, ...], dict[str, Any]], tuple[Any, UUID]] | None = None,
    refused: tuple[type[Exception], ...] = (),
) -> Iterator[None]:
    """For the block, the first press through ``module.name`` that ``at`` says
    and that the product takes is broken off after every write
    (`assert_nothing_left`), each time undone to a savepoint of the walk's own
    transaction. ``on``: the session and company, where the first argument is no
    context. The block fails if the press was never made."""
    real = getattr(module, name)
    made: list[bool] = []

    def press(*args: Any, **kwargs: Any) -> Any:
        if made or not at(args, kwargs):
            return real(*args, **kwargs)
        db, company = on(args, kwargs) if on else (args[0].db, args[0].tenant_id)

        def pressed(_: Any) -> Any:
            answer = real(*args, **kwargs)
            db.flush()  # rows still waiting are written before the last stop
            return answer

        answer = assert_nothing_left(
            pressed,
            partial(_savepoint, db),
            partial(company_rows, company=company),
            refused=refused,
            # a session of its own: what it sees was kept past the broken one
            outside=partial(tenant_session, db.get_bind(), company),
        )
        made.append(True)
        return answer

    with planted(module, name, press):
        yield
    assert made, f"{name}: the press to break off was never made"


def _known() -> set[str]:
    from dotmac_kernel.doctype_resource import all_resources

    return {item.model.__kind__.code for item in all_resources()}
