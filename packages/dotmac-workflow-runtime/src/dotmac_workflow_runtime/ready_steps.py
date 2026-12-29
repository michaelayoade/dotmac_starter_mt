"""What the modules deliver as ready-made sets, and what follows from it: the
rights a step asks (derived, never typed) and who a set's service actor is.

Nothing here saves anything; switching on and off is in ``ready_sets``.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.automation_port import (
    READY_SETS_POINT,
    ReadySet,
    ReadyStep,
    effects,
    may_a_rule,
)
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    loaded_modules,
)
from dotmac_kernel.doctype import field_of, kind_named
from dotmac_kernel.doctype_resource import Resource, outward_resources
from dotmac_kernel.models import Party
from dotmac_kernel.person_now import SERVICE_REF, install_service_actors, person_now
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from dotmac_workflow_runtime.automation_models import (
    AutomationRule,
    AutomationSetActor,
)


def resources() -> dict[str, Resource]:
    return {r.model.__kind__.code: r for r in outward_resources()}


def linked_kinds(item: Resource) -> dict[str, Resource]:
    """Field name to the kind a declared link or reference of it names."""
    table = item.model.__table__
    out = {}
    for column in table.columns:
        said = field_of(column)
        target = "" if said is None else said.link or said.of
        if not target:
            continue
        found = kind_named(target.rsplit(".", 1)[-1])
        other = None if found is None else resources().get(found[0].code)
        if other is not None and other.model.__table__ is found[1]:
            out[column.name] = other
    return out


def declared_sets() -> dict[str, ReadySet]:
    """The sets the loaded modules deliver."""
    try:
        found = active_contributions(READY_SETS_POINT)
    except ContributionError:
        return {}
    return {one.code: one for one in found if isinstance(one, ReadySet)}


def step_of(set_code: str, step_code: str) -> ReadyStep | None:
    found = declared_sets().get(set_code)
    steps = () if found is None else found.steps
    return next((s for s in steps if s.code == step_code), None)


def _column_right(item: Resource, name: str) -> str | None:
    return next((c.permission for c in item.data.columns if c.name == name), None)


def missing_modules(step: ReadyStep) -> tuple[str, ...]:
    try:
        running = loaded_modules().codes
    except ContributionError:
        return step.needs
    return tuple(code for code in step.needs if code not in running)


def rights_of(step: ReadyStep, fields: tuple[str, ...] = ()) -> frozenset[str] | None:
    """Every right the step asks, or None: it is left out in this app.
    ``fields`` are read besides the step's own (conditions edited on the
    rule)."""
    item = resources().get(step.record_kind)
    if item is None or missing_modules(step):
        return None
    kind = item.model.__kind__
    rights = {kind.read, *step.rights}
    if step.effect.startswith("action:"):
        code = step.effect.removeprefix("action:")
        right = next((a.right for a in kind.lifecycle.actions if a.code == code), None)
    else:
        effect = effects().get(step.effect)
        right = None if effect is None or not may_a_rule(effect) else effect.right
    if right is None:
        return None
    rights.add(right)
    named = [name for name, _, _ in (*step.conditions, *step.while_)]
    if step.event == "date":
        named.append(step.event_value)
    for name in (*named, *fields):
        link, _, sub = name.partition(".")
        if sub:
            other = linked_kinds(item).get(link)
            if other is None:
                return None
            rights.add(other.model.__kind__.read)
            rights.add(_column_right(other, sub) or other.model.__kind__.read)
        rights.add(_column_right(item, link) or kind.read)
    return frozenset(rights)


def check_links(entries: tuple[object, ...]) -> None:
    """At start: what a step says must still hold names a field of its record,
    or a field over a link the record declares. A kind that isn't loaded leaves
    the step out instead."""
    for delivered in entries:
        for step in getattr(delivered, "steps", ()):
            item = resources().get(step.record_kind)
            if item is None:
                continue
            columns = item.model.__table__.columns
            for name, _, _ in step.while_:
                link, _, sub = name.partition(".")
                column = columns.get(link)
                said = None if column is None else field_of(column)
                if column is None or (
                    sub and (said is None or not (said.link or said.of))
                ):
                    raise ContributionError(
                        f"{delivered.code}.{step.code}: {name!r} is not a field "
                        "or a declared link"
                    )
    install_service_actors(actor_now, actor_ids)


def agreed_and_declared(rule: AutomationRule) -> frozenset[str]:
    """What this rule's step gives its set's actor: what is delivered now, and
    no more than somebody holding it agreed to."""
    step = step_of(rule.set_code, rule.step_code)
    rights = None if step is None else rights_of(step)
    return frozenset() if rights is None else rights & set(rule.agreed_rights)


def actor_rights(db: Session, tenant_id: UUID, set_code: str) -> frozenset[str]:
    rules = db.scalars(
        select(AutomationRule).where(
            AutomationRule.tenant_id == tenant_id,
            AutomationRule.set_code == set_code,
            AutomationRule.enabled.is_(True),
        )
    ).all()
    return frozenset().union(*(agreed_and_declared(rule) for rule in rules))


def owner_name(db: Session, tenant_id: UUID, owner_id: UUID) -> str:
    who = person_now(db, tenant_id, owner_id, STAFF)
    if who is None:
        party = db.get(Party, owner_id)
        who = party if party is not None and party.tenant_id == tenant_id else None
    return str(getattr(who, "display_name", "") or owner_id)


def actor_ids(db: Session, tenant_id: UUID) -> frozenset[UUID]:
    """Every set's actor of the organisation: none of them is a person."""
    try:
        if "workflow_runtime" not in loaded_modules().codes:
            return frozenset()
    except ContributionError:
        return frozenset()
    return frozenset(
        db.scalars(
            select(AutomationSetActor.id).where(
                AutomationSetActor.tenant_id == tenant_id
            )
        )
    )


def actor_now(db: Session, tenant_id: UUID, actor_id: UUID) -> SignedInPerson | None:
    """The set's service actor with the rights its switched-on steps ask. Never
    "everything"."""
    try:
        if "workflow_runtime" not in loaded_modules().codes:
            return None
    except ContributionError:
        return None
    row = db.scalar(
        select(AutomationSetActor).where(
            AutomationSetActor.tenant_id == tenant_id,
            AutomationSetActor.id == actor_id,
        )
    )
    if row is None:
        return None
    delivered = declared_sets().get(row.set_code)
    label = row.set_code if delivered is None else delivered.label
    return SignedInPerson(
        id=row.id,
        tenant_id=tenant_id,
        display_name=f"Set {label} (switched on by "
        f"{owner_name(db, tenant_id, row.owner_id)})",
        email=None,
        audience=STAFF,
        permissions=actor_rights(db, tenant_id, row.set_code),
        session_ref=f"{SERVICE_REF}{row.set_code}",
    )


def answered_by(tenant_id: UUID, person_id: UUID) -> ColumnElement[bool]:
    """The rules a person answers for: those they saved, and those of the sets
    they own, whose maker is the set's actor."""
    return or_(
        AutomationRule.maker_id == person_id,
        AutomationRule.maker_id.in_(
            select(AutomationSetActor.id).where(
                AutomationSetActor.tenant_id == tenant_id,
                AutomationSetActor.owner_id == person_id,
            )
        ),
    )
