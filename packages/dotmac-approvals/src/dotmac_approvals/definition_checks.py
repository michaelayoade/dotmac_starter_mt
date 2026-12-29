"""Publish checks: a definition that cannot work is refused with a plain reason."""

from __future__ import annotations

from uuid import UUID, uuid5

from dotmac_approvals.conditions import (
    Condition,
    FactKind,
    FactValue,
    InvalidCondition,
    Operator,
    check_condition,
    check_one_currency_per_fact,
    holds,
)
from dotmac_approvals.process_contracts import (
    Definition,
    InvalidDefinition,
    People,
    ProcessDeclaration,
    ProcessSettings,
    Step,
    StepKind,
    Who,
    WhoKind,
)

#: Ten years. Larger values cannot be turned into a date and mean a typing slip.
MAX_DUE_IN_DAYS = 3650


def _values(condition: Condition) -> tuple[FactValue, ...]:
    value = condition.value
    return value if isinstance(value, tuple) else (value,)


def _implies(later: Condition, earlier: Condition) -> bool:
    """Does every submission meeting `later` also meet `earlier`?"""
    if later.fact != earlier.fact:
        return False
    if later == earlier:
        return True
    if later.operator in (Operator.EQUALS, Operator.ONE_OF):
        return all(holds(earlier, {earlier.fact: v}) for v in _values(later))
    if earlier.operator not in (later.operator, Operator.NOT_EQUALS):
        return False
    if later.operator is Operator.GREATER_THAN:
        return not later.value < earlier.value  # type: ignore[operator]
    if later.operator is Operator.LESS_THAN:
        return not earlier.value < later.value  # type: ignore[operator]
    return False


def _contradicts(conditions: list[Condition], kind: FactKind) -> bool:
    """Can no value of one fact meet all of its conditions?"""
    fact = conditions[0].fact
    pinned = [c for c in conditions if c.operator in (Operator.EQUALS, Operator.ONE_OF)]
    if pinned:
        return not any(
            all(holds(c, {fact: value}) for c in conditions)
            for value in _values(pinned[0])
        )
    if kind is FactKind.YES_NO:
        return {c.value for c in conditions} >= {True, False}
    above = [c.value for c in conditions if c.operator is Operator.GREATER_THAN]
    below = [c.value for c in conditions if c.operator is Operator.LESS_THAN]
    return any(not low < high for low in above for high in below)  # type: ignore[operator]


def _check_reachable(definition: Definition, declaration: ProcessDeclaration) -> None:
    """First match wins, so a path covered by an earlier one is never taken."""
    for number, path in enumerate(definition.paths, start=1):
        for fact in {c.fact for c in path.when}:
            if _contradicts(
                [c for c in path.when if c.fact == fact],
                declaration.fact_map[fact].kind,
            ):
                raise InvalidDefinition(
                    f"path {number} can never match: its conditions on {fact!r} "
                    "contradict each other"
                )
        for earlier_number, earlier in enumerate(definition.paths[: number - 1], 1):
            if all(
                any(_implies(mine, theirs) for mine in path.when)
                for theirs in earlier.when
            ):
                raise InvalidDefinition(
                    f"path {number} can never be reached: path {earlier_number} "
                    "already takes everything it would; put the narrower path first"
                )


def check_shape(definition: Definition, declaration: ProcessDeclaration) -> None:
    """Everything that can be checked without knowing the organisation."""
    facts = declaration.fact_map
    for path in definition.paths:
        if not path.when:
            raise InvalidDefinition(
                "a path needs a condition; use 'otherwise' for everything else"
            )
        for condition in path.when:
            try:
                check_condition(condition, facts)
            except InvalidCondition as error:
                raise InvalidDefinition(str(error)) from error
    try:
        check_one_currency_per_fact(definition.conditions)
    except InvalidCondition as error:
        raise InvalidDefinition(str(error)) from error
    _check_reachable(definition, declaration)
    for steps, no_approval in definition.routes:
        if no_approval and has_approval(steps):
            raise InvalidDefinition(
                "a path marked 'no approval needed' cannot also have an approval step"
            )
        for step in steps:
            if not step.label.strip() or len(step.label) > 200:
                raise InvalidDefinition("every step needs a label of 1-200 characters")
            if not step.who:
                raise InvalidDefinition(f"step {step.label!r} names nobody")
            for who in step.who:
                if (
                    who.kind is WhoKind.CHOSEN
                    and who.ref not in declaration.chosen_people
                ):
                    raise InvalidDefinition(
                        f"step {step.label!r} uses {who.ref!r}, which "
                        f"{declaration.code} does not let a submission choose"
                    )
            if step.how_many < 1:
                raise InvalidDefinition(f"step {step.label!r} needs at least one")
            if step.kind is StepKind.TASK and step.how_many != 1:
                raise InvalidDefinition(
                    f"task {step.label!r} is completed by any one of its people"
                )
            if step.due_in_days is not None and not (
                0 <= step.due_in_days <= MAX_DUE_IN_DAYS
            ):
                raise InvalidDefinition(
                    f"step {step.label!r} must be due in 0 to {MAX_DUE_IN_DAYS} days"
                )


def has_approval(steps: tuple[Step, ...]) -> bool:
    return any(step.kind is StepKind.APPROVAL for step in steps)


def named_people(who: Who, people: People) -> frozenset[UUID]:
    """The people a person or role entry names now; refuses one that is unknown."""
    if who.kind is WhoKind.ROLE:
        members = people.role_members(who.ref)
        if members is None:
            raise InvalidDefinition(f"there is no role {who.ref!r}")
        return members
    try:
        person = UUID(who.ref)
    except ValueError as error:
        raise InvalidDefinition(f"{who.ref!r} is not a person") from error
    if not people.person_exists(person):
        raise InvalidDefinition(f"there is no person {who.ref}")
    return frozenset({person})


def unapproved_paths(definition: Definition) -> tuple[str, ...]:
    """The paths marked "no approval needed", by number, and `otherwise`."""
    marked = [
        str(number)
        for number, path in enumerate(definition.paths, start=1)
        if path.no_approval_needed
    ]
    if definition.otherwise_no_approval:
        marked.append("otherwise")
    return tuple(marked)


#: Stands for whoever the submitter's manager turns out to be: one person.
_MANAGER = UUID(int=0)


def _on_item(who: Who) -> UUID | None:
    """A stand-in for a person only the item knows, or None for a named one."""
    if who.kind is WhoKind.LINE_MANAGER:
        return _MANAGER
    if who.kind is WhoKind.CHOSEN:
        return uuid5(_MANAGER, who.ref)
    if who.kind is WhoKind.MANAGER_WITH_AUTHORITY:
        return uuid5(_MANAGER, str(who.kind))
    return None


def _first_unfillable(
    steps: tuple[Step, ...], declaration: ProcessDeclaration, people: People
) -> Step | None:
    """The first approval step that cannot be filled when every approval on the
    path must come from a different person (a matching of people to places)."""
    taken: dict[UUID, int] = {}
    places: list[frozenset[UUID]] = []

    def seat(place: int, tried: set[UUID]) -> bool:
        for person in places[place]:
            if person in tried:
                continue
            tried.add(person)
            if person not in taken or seat(taken[person], tried):
                taken[person] = place
                return True
        return False

    for step in steps:
        if step.kind is not StepKind.APPROVAL:
            continue
        able: set[UUID] = set()
        unknown: set[UUID] = set()
        for who in step.who:
            stand_in = _on_item(who)
            if stand_in is not None:
                unknown.add(stand_in)
                continue
            try:
                named = named_people(who, people)
            except InvalidDefinition:  # gone since it was published
                continue
            able |= {p for p in named if people.holds(p, declaration.act_permission)}
        able |= unknown
        for _ in range(step.how_many):
            places.append(frozenset(able))
            if not seat(len(places) - 1, set()):
                return step
    return None


def different_person_notes(
    definition: Definition, declaration: ProcessDeclaration, people: People
) -> tuple[str, ...]:
    """Warnings for switching on "a different person on every step"."""
    names = [str(n) for n in range(1, len(definition.paths) + 1)] + ["otherwise"]
    return tuple(
        f"On path {name}, step {step.label!r} would be blocked: there are not "
        "enough different people for every approval."
        for name, (steps, _) in zip(names, definition.routes, strict=True)
        if (step := _first_unfillable(steps, declaration, people)) is not None
    )


def check_definition(
    definition: Definition,
    declaration: ProcessDeclaration,
    settings: ProcessSettings,
    people: People,
    *,
    published_by: UUID,
) -> tuple[str, ...]:
    """Every publish check. Returns notes for the publisher."""
    check_shape(definition, declaration)
    notes: list[str] = []
    for steps, no_approval in definition.routes:
        if settings.approval_required and not (no_approval or has_approval(steps)):
            raise InvalidDefinition(
                "approval is required for this process, so every path needs an "
                "approval step or the mark 'no approval needed'"
            )
        approvers: set[UUID] = set()
        item_people: set[UUID] = set()
        needed = 0
        for step in steps:
            able: frozenset[UUID] = frozenset()
            unknown: set[UUID] = set()
            for who in step.who:
                stand_in = _on_item(who)
                if stand_in is not None:
                    unknown.add(stand_in)
                else:
                    able |= named_people(who, people)
                    if (
                        step.kind is StepKind.APPROVAL
                        and who.kind is WhoKind.ROLE
                        and not people.role_holds(who.ref, declaration.act_permission)
                    ):
                        raise InvalidDefinition(
                            f"the role {who.ref!r} can't be the approver of "
                            f"{step.label!r}: it does not hold "
                            f"{declaration.act_permission}"
                        )
            if step.kind is StepKind.APPROVAL:
                able = frozenset(
                    p for p in able if people.holds(p, declaration.act_permission)
                )
            if len(able) + len(unknown) < step.how_many:
                raise InvalidDefinition(
                    f"step {step.label!r} needs {step.how_many} but only "
                    f"{len(able) + len(unknown)} can act"
                )
            if step.kind is StepKind.APPROVAL:
                approvers |= able
                item_people |= unknown
                needed += step.how_many
            if (
                step.kind is StepKind.APPROVAL
                and not unknown
                and not settings.allow_own_approval
                and able == {published_by}
            ):
                notes.append(
                    f"Only you can approve {step.label!r}. Turn on own approval?"
                )
        distinct = len(approvers) + len(item_people)
        if not settings.allow_repeat_approver and distinct < needed:
            raise InvalidDefinition(
                f"one path needs {needed} different approvers but only "
                f"{distinct} can act"
            )
    notes += [
        f"Path {name} is marked 'no approval needed'."
        for name in unapproved_paths(definition)
    ]
    return tuple(notes)
