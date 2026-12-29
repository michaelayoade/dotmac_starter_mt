"""Escalations from a record's definition: which of its actions raise one and
which settle it.

    escalates(Order, raised_by=("submit",), settled_by=("approve", "reject"))

The subject is the record (its kind and id), the trigger is the action. Who is
asked and after how long stays with the policies an administrator keeps: with no
active policy nothing is raised. The application installs the module's ports."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import after_action

from dotmac_operational_escalations.contracts import EscalationEvent
from dotmac_operational_escalations.service import (
    cancel_for_subject,
    raise_for_event,
)


@dataclass(frozen=True, slots=True)
class _Rule:
    subject_type: str
    raised_by: frozenset[str]
    settled_by: frozenset[str]


_rules: dict[type, _Rule] = {}
#: Raised by what happened, not by an action on a record.
_events: set[tuple[str, str]] = set()


def raised_by_events(subject_type: str, trigger: str) -> None:
    """Said by whoever calls :func:`raise_for_event` itself, so that the
    administrator is offered a policy for it: without one nobody is told."""
    _events.add((subject_type, trigger))


def escalates(
    model: type,
    *,
    raised_by: Sequence[str],
    settled_by: Sequence[str] = (),
    heard: bool = True,
) -> None:
    """``heard=False``: a link declares :func:`follow_escalations` on its own
    manifest, so nothing is followed while it doesn't run."""
    kind = model.__kind__  # type: ignore[attr-defined]
    actions = {action.code for action in kind.lifecycle.actions}
    if unknown := sorted({*raised_by, *settled_by} - actions):
        raise ValueError(f"{kind.code}: no action {unknown}")
    if not raised_by:
        raise ValueError(f"{kind.code}: say which action raises")
    rule = _Rule(kind.code, frozenset(raised_by), frozenset(settled_by))
    if _rules.setdefault(model, rule) != rule:
        raise ValueError(f"{kind.code}: escalations are declared twice, differently")
    if heard:
        after_action(follow_escalations)


def declared() -> tuple[tuple[str, str], ...]:
    """``(subject type, trigger)`` of every declared escalation."""
    return tuple(
        sorted(
            _events
            | {
                (rule.subject_type, trigger)
                for rule in _rules.values()
                for trigger in rule.raised_by
            }
        )
    )


def follow_escalations(
    ctx: ListContext, model: type, action: str, record_id: UUID, key: Key
) -> None:
    rule = _rules.get(model)
    if rule is None:
        return
    scope = TenantScope(ctx.tenant_id)
    # Settled first: one action may end one wait and begin the next.
    if action in rule.settled_by:
        cancel_for_subject(
            ctx.db,
            scope=scope,
            subject_type=rule.subject_type,
            subject_reference=str(record_id),
            at=ctx.now,
            reason=action,
        )
    if action in rule.raised_by:
        raise_for_event(
            ctx.db,
            scope=scope,
            event=EscalationEvent(
                subject_type=rule.subject_type,
                subject_reference=str(record_id),
                trigger=action,
                event_key=f"{action}:{key.kind}:{key.value}",
                at=ctx.now,
            ),
        )


__all__ = ["declared", "escalates", "follow_escalations", "raised_by_events"]
