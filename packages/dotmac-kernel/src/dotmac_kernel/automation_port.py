"""What a rule may do besides carrying out a record's action.

A module that can do something for a rule (send a message, open a ticket) offers
it here; the automations page lists what is offered in this app. A rule's maker
must hold ``right``, at the save and at every run. No effect moves money,
approves, reverses, changes bank details or rights, or writes a field of a
record.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from dotmac_kernel.doctype import KindError, _never_a_rule
from dotmac_kernel.lists import ListContext


@dataclass(frozen=True, slots=True)
class EffectField:
    name: str
    label: str
    #: ``text``, ``long``, ``person`` (the id of a person) or ``tick``.
    kind: str = "text"
    required: bool = True


@dataclass(frozen=True, slots=True)
class About:
    """The record a run is about, as its rule's maker may see it."""

    kind: str
    record_id: UUID
    title: str
    rule_id: UUID
    rule_name: str


@dataclass(frozen=True, slots=True)
class Effect:
    code: str
    label: str
    right: str
    fields: tuple[EffectField, ...]
    #: Does it and says in one line what was done. ``key`` is the run's own, so
    #: a second attempt makes nothing twice. Raises when it cannot.
    run: Callable[[ListContext, About, Mapping[str, str], str], str]


_EFFECTS: dict[str, Effect] = {}


def offer_effect(effect: Effect) -> None:
    """Refused (``KindError``) where no rule may run it, by the same words that
    judge a record's action.

    An effect never calls outside: it queues. Its write and the run's "done"
    stand in one save, so that a run tried again can't do a thing twice."""
    _never_a_rule(effect.code.rsplit(".", 1)[-1], effect.right)
    _EFFECTS[effect.code] = effect


def may_a_rule(effect: Effect) -> bool:
    """Asked again when a rule runs."""
    try:
        _never_a_rule(effect.code.rsplit(".", 1)[-1], effect.right)
    except KindError:
        return False
    return True


def effects() -> dict[str, Effect]:
    return dict(_EFFECTS)


@dataclass(frozen=True, slots=True)
class ScheduledRule:
    """A switched-on rule that runs by the clock."""

    id: UUID
    name: str
    record_kind: str
    #: No conditions: it reaches every record of its kind.
    every_record: bool
    #: The right that shows automations; who holds it may read every name.
    right: str = ""


ScheduledReader = Callable[[Any, UUID], Sequence[ScheduledRule]]

_SCHEDULED: list[ScheduledReader] = []


def offer_scheduled_rules(reader: ScheduledReader) -> None:
    """The automations module says which scheduled rules are switched on."""
    _SCHEDULED[:] = [reader]


def scheduled_rules(
    db: Any, tenant_id: UUID, record_kinds: Collection[str] = ()
) -> tuple[ScheduledRule, ...]:
    """The switched-on scheduled rules on these record kinds; no kind named:
    all of them. A load asks this, because such a rule reaches loaded records
    the next time it is due. No automations composed: none."""
    return tuple(
        rule
        for reader in _SCHEDULED
        for rule in reader(db, tenant_id)
        if not record_kinds or rule.record_kind in record_kinds
    )


@dataclass(frozen=True, slots=True)
class RuleExample:
    """A ready-made rule a module offers about its own record kind. It fills the
    new-rule form and nothing else: the person looks, changes and saves."""

    code: str
    label: str
    record_kind: str
    event: str
    effect: str
    event_value: str = ""
    #: What the effect's boxes open with.
    values: tuple[tuple[str, str], ...] = ()
    #: For a date rule: days after the date.
    offset_days: int = 0
    #: ``(field, test, value)``, all of them.
    conditions: tuple[tuple[str, str, str], ...] = ()


#: A module that offers ready-made sets contributes them here, with
#: ``works_with`` the automations module.
READY_SETS_POINT = "workflow_runtime.ready_sets"


@dataclass(frozen=True, slots=True)
class ReadyStep:
    """One rule of a ready-made set. Switching it on makes an ordinary rule,
    run by the set's own service actor with the rights the steps that are on
    ask, and no other. Nothing is typed as a role."""

    code: str
    label: str
    record_kind: str
    event: str
    effect: str
    event_value: str = ""
    offset_days: int = 0
    #: ``(field, test, value)``; edited on the rule.
    conditions: tuple[tuple[str, str, str], ...] = ()
    #: What must still hold when the step runs; not edited. ``link.field``
    #: tests a linked record.
    while_: tuple[tuple[str, str, str], ...] = ()
    #: What the effect's boxes open with.
    values: tuple[tuple[str, str], ...] = ()
    #: Modules without which the step is left out.
    needs: tuple[str, ...] = ()
    #: Rights the effect's own commands ask besides the effect's right.
    rights: tuple[str, ...] = ()
    #: Raised when what is delivered changes; somebody then takes it over.
    version: int = 1
    at_time: str = ""

    def __post_init__(self) -> None:
        if not self.code or not self.record_kind or not self.effect:
            raise KindError("a step says its code, record and effect")
        if self.event not in ("made", "changed", "status", "date", "schedule"):
            raise KindError(f"{self.code}: unknown event {self.event!r}")
        if self.effect.startswith("action:"):
            _never_a_rule(self.effect.removeprefix("action:"), "record.kind.change")
        for right in self.rights:
            _never_a_rule(self.code, right)


@dataclass(frozen=True, slots=True)
class ReadySet:
    """Steps offered together. They never call each other: a step waits because
    what sets it off has not happened yet."""

    code: str
    label: str
    steps: tuple[ReadyStep, ...]

    def __post_init__(self) -> None:
        codes = [step.code for step in self.steps]
        if not self.code or not codes or len(codes) != len(set(codes)):
            raise KindError(f"{self.code}: a set has a code and steps named once")


_EXAMPLES: dict[str, RuleExample] = {}


def offer_example(example: RuleExample) -> None:
    _EXAMPLES[example.code] = example


def rule_examples() -> tuple[RuleExample, ...]:
    return tuple(_EXAMPLES[code] for code in sorted(_EXAMPLES))


__all__ = [
    "READY_SETS_POINT",
    "About",
    "Effect",
    "EffectField",
    "ReadySet",
    "ReadyStep",
    "RuleExample",
    "ScheduledRule",
    "effects",
    "may_a_rule",
    "offer_effect",
    "offer_example",
    "offer_scheduled_rules",
    "rule_examples",
    "scheduled_rules",
]
