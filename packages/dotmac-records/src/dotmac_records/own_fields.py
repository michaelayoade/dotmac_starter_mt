"""The fields and pick lists an organisation makes, and what records hold.

Nothing here is read by a command: a value never chooses an amount, account,
right, block or approval. No function commits or rolls back.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_columns import looks_private, looks_secret
from dotmac_kernel.dataset_query import join
from dotmac_kernel.datasets import OTHERS, number_of
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import (
    FIELD_ERROR_WORDS,
    FieldError,
    FieldErrors,
    ListContext,
)
from dotmac_kernel.record_own_fields import (
    TYPES,
    OwnField,
    OwnFieldsRoad,
    install_own_fields,
)
from sqlalchemy import and_, delete, func, select
from sqlalchemy.orm import Session

from dotmac_records.models import PickList, PickValue, RecordField, RecordFieldValue

CONFIGURE_FIELDS = "records.fields.configure"
CHANGE_VALUES = "records.lists.change"
DEFINED_ACTION = "records.field.defined"
VALUE_ACTION = "records.field.value"
LIST_ACTION = "records.list.changed"
AUDIT_ACTIONS = (DEFINED_ACTION, VALUE_ACTION, LIST_ACTION)
MOST_FIELDS = 20
MOST_VALUES = 500
_COLUMN = {
    "text": "value_text",
    "number": "value_number",
    "date": "value_date",
    "yes_no": "value_bool",
    "choice": "value_id",
}


class OwnFieldRefused(ValueError):
    """Not saved; the text says why."""


def _audit(
    db: Session,
    tenant_id: UUID,
    actor_id: str,
    action: str,
    entity_type: str,
    entity_id: object,
    details: dict[str, object],
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=UUID(actor_id),
        actor_type="user",
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        details=details,
    )


# ── what records are asked ──────────────────────────────────────────────────


def fields_of(
    db: Session, tenant_id: UUID, record_type: str, *, off: bool = False
) -> list[RecordField]:
    found = select(RecordField).where(
        RecordField.tenant_id == tenant_id, RecordField.record_type == record_type
    )
    if not off:
        found = found.where(RecordField.active.is_(True))
    return list(
        db.scalars(found.order_by(RecordField.position, RecordField.name)).all()
    )


def values_of(db: Session, tenant_id: UUID, list_id: UUID) -> list[PickValue]:
    return list(
        db.scalars(
            select(PickValue)
            .where(PickValue.tenant_id == tenant_id, PickValue.list_id == list_id)
            .order_by(PickValue.position, PickValue.name)
        ).all()
    )


def _choices(
    db: Session, tenant_id: UUID, list_id: UUID
) -> tuple[tuple[str, str, bool], ...]:
    """A merged value is not one of them: its records show the target."""
    return tuple(
        (str(v.id), v.name, v.active)
        for v in values_of(db, tenant_id, list_id)
        if v.shown_id == str(v.id)
    )


def _groups(
    ctx: ListContext, list_id: UUID
) -> tuple[str, tuple[tuple[str, str], ...], dict[str, str]]:
    """The parent list's name, its values, and what each value belongs to."""
    row = ctx.db.get(PickList, list_id)
    if row is None or row.parent_id is None:
        return "", (), {}
    parent = ctx.db.get(PickList, row.parent_id)
    assert parent is not None
    shown = {str(v.id): v.shown_id for v in values_of(ctx.db, ctx.tenant_id, parent.id)}
    return (
        parent.name,
        tuple(
            (key, name) for key, name, _ in _choices(ctx.db, ctx.tenant_id, parent.id)
        ),
        {
            str(v.id): shown.get(str(v.parent_id), "")
            for v in values_of(ctx.db, ctx.tenant_id, list_id)
        },
    )


def _own(ctx: ListContext, row: RecordField) -> OwnField:
    group, groups, group_of = (
        ("", (), {}) if row.list_id is None else _groups(ctx, row.list_id)
    )
    choices = (
        () if row.list_id is None else _choices(ctx.db, ctx.tenant_id, row.list_id)
    )
    return OwnField(
        id=row.id,
        name=row.name,
        label=row.label,
        kind=row.kind,
        required=row.required,
        private=row.private,
        section=row.section,
        audiences=frozenset(row.audiences.split()),
        choices=choices,
        group=group,
        groups=groups,
        group_of=group_of,
    )


def _fields(ctx: ListContext, record_type: str) -> Sequence[OwnField]:
    return [_own(ctx, row) for row in fields_of(ctx.db, ctx.tenant_id, record_type)]


def _source(
    ctx: ListContext, own: OwnField, primary: Any
) -> tuple[Sequence[Any], Any, Any]:
    held = RecordFieldValue.__table__.alias(f"v_{own.name}")
    beside = join(
        held,
        and_(
            held.c.tenant_id == primary.c.tenant_id,
            held.c.record_id == primary.c.id,
            held.c.field_id == own.id,
        ),
    )
    if own.kind != "choice":
        return (beside,), held.c[_COLUMN[own.kind]], None
    value = PickValue.__table__.alias(f"p_{own.name}")
    joins = [
        beside,
        join(
            value,
            and_(
                value.c.tenant_id == primary.c.tenant_id,
                value.c.id == held.c.value_id,
            ),
        ),
    ]
    if not own.group:
        return joins, value.c.shown_id, None
    group = PickValue.__table__.alias(f"g_{own.name}")
    joins.append(
        join(
            group,
            and_(
                group.c.tenant_id == primary.c.tenant_id,
                group.c.id == value.c.parent_id,
            ),
        )
    )
    return joins, value.c.shown_id, group.c.shown_id


def _rows(
    db: Session, tenant_id: UUID, record_id: UUID, fields: Sequence[RecordField]
) -> dict[UUID, RecordFieldValue]:
    found = db.scalars(
        select(RecordFieldValue).where(
            RecordFieldValue.tenant_id == tenant_id,
            RecordFieldValue.record_id == record_id,
            RecordFieldValue.field_id.in_([f.id for f in fields]),
        )
    )
    return {row.field_id: row for row in found}


def _written(db: Session, row: RecordFieldValue | None, kind: str) -> str:
    """A stored value as a form writes it."""
    if row is None:
        return ""
    held = getattr(row, _COLUMN[kind])
    if held is None:
        return ""
    if kind == "yes_no":
        return "1" if held else "0"
    if kind == "number":
        return format(Decimal(held).normalize(), "f")
    if kind == "date":
        return held.isoformat()
    if kind == "choice":
        value = db.get(PickValue, held)
        return value.shown_id if value is not None else ""
    return str(held)


def _read(ctx: ListContext, record_type: str, record_id: UUID) -> Mapping[str, str]:
    fields = fields_of(ctx.db, ctx.tenant_id, record_type)
    rows = _rows(ctx.db, ctx.tenant_id, record_id, fields)
    return {f.name: _written(ctx.db, rows.get(f.id), f.kind) for f in fields}


def _picked(ctx: ListContext, list_id: UUID, typed: str) -> PickValue | None:
    """By id (a form), else by name or a former name (a file). An unknown one is
    refused, never added."""
    values = values_of(ctx.db, ctx.tenant_id, list_id)
    by_id = {str(v.id): v for v in values}
    found = by_id.get(typed)
    if found is None:
        wanted = typed.casefold()
        found = next((v for v in values if v.name.casefold() == wanted), None)
        found = found or next(
            (
                v
                for v in values
                if wanted in (n.casefold() for n in v.former_names.splitlines())
            ),
            None,
        )
    if found is None:
        return None
    target = by_id.get(found.shown_id)
    return target if target is not None and target.active else None


def _stored(ctx: ListContext, row: RecordField, typed: str) -> Any:
    refused = FieldError(FIELD_ERROR_WORDS["not_offered"], {})
    if row.kind == "text":
        if len(typed) > 1000:
            raise _Refused(FieldError(FIELD_ERROR_WORDS["too_long"], {"limit": "1000"}))
        if "\x00" in typed:
            raise _Refused(FieldError(FIELD_ERROR_WORDS["not_text"], {}))
        return typed
    if row.kind == "number":
        try:
            number = number_of(typed)
        except (ValueError, ArithmeticError):
            number = None
        if number is None or abs(number) >= 10**16:
            raise _Refused(FieldError(FIELD_ERROR_WORDS["not_a_number"], {}))
        return number
    if row.kind == "date":
        try:
            return date.fromisoformat(typed)
        except ValueError:
            raise _Refused(FieldError(FIELD_ERROR_WORDS["not_a_date"], {})) from None
    if row.kind == "yes_no":
        said = {"1": True, "yes": True, "true": True}
        said |= {"0": False, "no": False, "false": False}
        if typed.casefold() not in said:
            raise _Refused(refused)
        return said[typed.casefold()]
    assert row.list_id is not None
    value = _picked(ctx, row.list_id, typed)
    if value is None:
        raise _Refused(refused)
    return value.id


class _Refused(Exception):
    def __init__(self, error: FieldError) -> None:
        self.error = error


def _save(
    ctx: ListContext,
    record_type: str,
    record_id: UUID,
    given: Mapping[str, str],
    new: bool,
) -> bool:
    fields = fields_of(ctx.db, ctx.tenant_id, record_type)
    by_name = {f.name: f for f in fields}
    rows = _rows(ctx.db, ctx.tenant_id, record_id, fields)
    refused: dict[str, FieldError] = {
        name: FieldError(FIELD_ERROR_WORDS["not_offered"], {})
        for name in set(given) - set(by_name)
    }
    changes: list[tuple[RecordField, Any, str, str]] = []
    for name, field in by_name.items():
        row = rows.get(field.id)
        held = _written(ctx.db, row, field.kind)
        typed = given.get(name, "").strip()
        if name not in given and not new:
            continue
        if not typed:
            if row is None and not new:
                continue  # left as it was: an old record stays usable
            if field.required:
                refused[name] = FieldError(FIELD_ERROR_WORDS["required"], {})
            elif row is not None:
                changes.append((field, None, held, ""))
            continue
        if typed == held:
            continue
        try:
            changes.append((field, _stored(ctx, field, typed), held, typed))
        except _Refused as why:
            refused[name] = why.error
    if refused:
        raise FieldErrors(refused, dict(given))
    changed = False
    for field, value, before, after in changes:
        row = rows.get(field.id)
        if value is None:
            ctx.db.delete(row)
        else:
            if row is None:
                row = RecordFieldValue(
                    tenant_id=ctx.tenant_id, field_id=field.id, record_id=record_id
                )
                ctx.db.add(row)
            setattr(row, _COLUMN[field.kind], value)
        ctx.db.flush()
        said: dict[str, object] = {"field": field.label}
        if not field.private:
            after = _written(ctx.db, None if value is None else row, field.kind)
            if field.kind == "choice":
                names = {
                    str(v.id): v.name
                    for v in values_of(ctx.db, ctx.tenant_id, field.list_id)
                }
                before, after = names.get(before, ""), names.get(after, "")
            said |= {"from": before, "to": after}
        _audit(
            ctx.db,
            ctx.tenant_id,
            ctx.actor_id,
            VALUE_ACTION,
            record_type,
            record_id,
            said,
        )
        changed = True
    return changed


# ── making fields ───────────────────────────────────────────────────────────


def _name_of(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")
    if not slug:
        raise OwnFieldRefused("Give the field a name with a letter or a number.")
    return f"own_{slug[:50]}"


def _marks(
    label: str, private: bool, audiences: Sequence[str], outside: frozenset[str]
) -> None:
    if looks_secret(_name_of(label)):
        raise OwnFieldRefused("Passwords and keys are not kept in a field.")
    if looks_private(_name_of(label)) and not private:
        raise OwnFieldRefused("A sensitive name: keep it out of lists and files.")
    if not (outside & OTHERS).issuperset(audiences):
        raise OwnFieldRefused("These records are not shown to them.")


def _section(section: str, panels: frozenset[str]) -> None:
    if section.strip().casefold() in panels:
        raise OwnFieldRefused("That section is named like a part of the page.")


def add_field(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: str,
    record_type: str,
    label: str,
    kind: str,
    outside: frozenset[str],
    #: Names and headings the kind, its blocks and lines use, and the titles of
    #: its panels: an own field or section never passes for one of them.
    used_names: frozenset[str],
    panels: frozenset[str],
    list_id: UUID | None = None,
    required: bool = False,
    private: bool = False,
    section: str = "",
    position: int = 0,
    audiences: Sequence[str] = (),
) -> RecordField:
    """``record_type`` takes own fields and ``outside`` are the audiences it is
    shown to: the caller has read both from its declaration."""
    label = label.strip()[:120]
    _marks(label, private, audiences, outside)
    said_as = {label.casefold(), _name_of(label).removeprefix("own_")}
    if said_as & used_names:
        raise OwnFieldRefused("These records already have something of that name.")
    _section(section, panels)
    if kind not in TYPES:
        raise OwnFieldRefused("That is no kind of field.")
    if (kind == "choice") != (list_id is not None):
        raise OwnFieldRefused("A choice field needs its list, and no other does.")
    if list_id is not None and _list(db, tenant_id, list_id).retired_on:
        raise OwnFieldRefused("That list is retired.")
    held = fields_of(db, tenant_id, record_type, off=True)
    name = _name_of(label)
    if any(f.name == name or f.label.casefold() == label.casefold() for f in held):
        raise OwnFieldRefused("There is already a field of that name.")
    if len([f for f in held if f.active]) >= MOST_FIELDS:
        raise OwnFieldRefused(f"A kind of record has at most {MOST_FIELDS} fields.")
    row = RecordField(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        record_type=record_type,
        name=name,
        label=label,
        kind=kind,
        list_id=list_id,
        required=required,
        private=private,
        section=section.strip()[:80],
        position=position,
        audiences=" ".join(sorted(set(audiences))),
        active=True,
    )
    db.add(row)
    db.flush()
    said: dict[str, object] = {"field": label, "audiences": row.audiences}
    _audit(db, tenant_id, actor_id, DEFINED_ACTION, "records.field", row.id, said)
    return row


def change_field(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: str,
    field_id: UUID,
    outside: frozenset[str],
    required: bool,
    private: bool,
    section: str,
    position: int,
    audiences: Sequence[str],
    active: bool,
    panels: frozenset[str],
) -> None:
    """Its name and kind stay: what records hold stays what it was."""
    row = db.get(RecordField, field_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        raise OwnFieldRefused("There is no such field.")
    _marks(row.label, private, audiences, outside)
    _section(section, panels)
    before: dict[str, object] = {
        name: getattr(row, name)
        for name in ("required", "private", "audiences", "active")
    }
    row.required, row.private, row.active = required, private, active
    row.section, row.position = section.strip()[:80], position
    row.audiences = " ".join(sorted(set(audiences)))
    db.flush()
    said: dict[str, object] = {
        "field": row.label,
        "from": before,
        "to": {name: getattr(row, name) for name in before},
    }
    _audit(db, tenant_id, actor_id, DEFINED_ACTION, "records.field", row.id, said)


# ── pick lists ──────────────────────────────────────────────────────────────


def lists_of(db: Session, tenant_id: UUID) -> list[PickList]:
    return list(
        db.scalars(
            select(PickList)
            .where(PickList.tenant_id == tenant_id)
            .order_by(PickList.name)
        ).all()
    )


def _list(db: Session, tenant_id: UUID, list_id: UUID) -> PickList:
    row = db.get(PickList, list_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        raise OwnFieldRefused("There is no such list.")
    return row


def _name(text: str) -> str:
    text = " ".join(text.split())[:120]
    if not text:
        raise OwnFieldRefused("Give it a name.")
    return text


def _said(
    db: Session,
    tenant_id: UUID,
    actor_id: str,
    list_id: UUID,
    details: dict[str, object],
) -> None:
    _audit(db, tenant_id, actor_id, LIST_ACTION, "records.list", list_id, details)


def add_list(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: str,
    name: str,
    parent_id: UUID | None = None,
) -> PickList:
    name = _name(name)
    if parent_id is not None:
        parent = _list(db, tenant_id, parent_id)
        if parent.retired_on:
            raise OwnFieldRefused("That list is retired.")
        if parent.parent_id:
            raise OwnFieldRefused("A list depends on one list that depends on none.")
    if any(row.name.casefold() == name.casefold() for row in lists_of(db, tenant_id)):
        raise OwnFieldRefused("There is already a list of that name.")
    row = PickList(id=uuid.uuid4(), tenant_id=tenant_id, name=name, parent_id=parent_id)
    db.add(row)
    db.flush()
    _said(db, tenant_id, actor_id, row.id, {"list": name})
    return row


def retire_list(
    db: Session, *, tenant_id: UUID, actor_id: str, list_id: UUID, retired: bool
) -> None:
    """Retired: fields that already use it go on as before; no new field and no
    new dependent list takes it. ``retired=False`` brings it back."""
    row = _list(db, tenant_id, list_id)
    if (row.retired_on is not None) == retired:
        raise OwnFieldRefused("This is not possible for this one.")
    row.retired_on = company_day(db, tenant_id, datetime.now(UTC)) if retired else None
    db.flush()
    said: dict[str, object] = {"list": row.name, "retired": retired}
    _said(db, tenant_id, actor_id, row.id, said)


def _taken(values: Sequence[PickValue], name: str, mine: UUID | None) -> None:
    if any(v.id != mine and v.name.casefold() == name.casefold() for v in values):
        raise OwnFieldRefused("There is already a value of that name.")


def _parent_value(
    db: Session, tenant_id: UUID, listed: PickList, value_id: UUID | None
) -> UUID | None:
    if listed.parent_id is None:
        return None
    found = None if value_id is None else db.get(PickValue, value_id)
    if (
        found is None
        or found.tenant_id != tenant_id
        or found.list_id != listed.parent_id
        or found.shown_id != str(found.id)
    ):
        raise OwnFieldRefused("Say which value of the list above it belongs to.")
    return found.id


def add_value(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: str,
    list_id: UUID,
    name: str,
    parent_value: UUID | None = None,
) -> PickValue:
    listed = _list(db, tenant_id, list_id)
    above = _parent_value(db, tenant_id, listed, parent_value)
    held = values_of(db, tenant_id, list_id)
    name = _name(name)
    _taken(held, name, None)
    if len(held) >= MOST_VALUES:
        raise OwnFieldRefused(f"A list has at most {MOST_VALUES} values.")
    key = uuid.uuid4()
    row = PickValue(
        id=key,
        tenant_id=tenant_id,
        list_id=list_id,
        name=name,
        former_names="",
        position=1 + max((v.position for v in held), default=0),
        active=True,
        shown_id=str(key),
        parent_id=above,
    )
    db.add(row)
    db.flush()
    _said(db, tenant_id, actor_id, list_id, {"added": name})
    return row


def _value(db: Session, tenant_id: UUID, value_id: UUID) -> PickValue:
    row = db.get(PickValue, value_id)
    if row is None or row.tenant_id != tenant_id:
        raise OwnFieldRefused("There is no such value.")
    _list(db, tenant_id, row.list_id)
    return row


def rename_value(
    db: Session, *, tenant_id: UUID, actor_id: str, value_id: UUID, name: str
) -> None:
    row = _value(db, tenant_id, value_id)
    name = _name(name)
    _taken(values_of(db, tenant_id, row.list_id), name, row.id)
    before = row.name
    if name != before:
        row.former_names = "\n".join([*row.former_names.splitlines(), before])
        row.name = name
        db.flush()
        _said(db, tenant_id, actor_id, row.list_id, {"from": before, "to": name})


def move_value(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: str,
    value_id: UUID,
    parent_value: UUID | None,
) -> None:
    """Under another value of the list above: records holding it follow."""
    row = _value(db, tenant_id, value_id)
    listed = _list(db, tenant_id, row.list_id)
    row.parent_id = _parent_value(db, tenant_id, listed, parent_value)
    db.flush()
    said: dict[str, object] = {"value": row.name, "under": str(row.parent_id)}
    _said(db, tenant_id, actor_id, row.list_id, said)


def offer_value(
    db: Session, *, tenant_id: UUID, actor_id: str, value_id: UUID, active: bool
) -> None:
    """Off: no longer offered in forms; it stays on records and in filters."""
    row = _value(db, tenant_id, value_id)
    row.active = active
    db.flush()
    said: dict[str, object] = {"value": row.name, "offered": active}
    _said(db, tenant_id, actor_id, row.list_id, said)


def merge_value(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: str,
    value_id: UUID,
    into: UUID | None,
) -> None:
    """``value_id`` shows as ``into`` from now on; no record is rewritten, so
    ``into=None`` undoes it. One step only: no chain."""
    row = _value(db, tenant_id, value_id)
    values = values_of(db, tenant_id, row.list_id)
    if into is None:
        row.shown_id = str(row.id)
    else:
        target = next((v for v in values if v.id == into), None)
        if (
            target is None
            or target.id == row.id
            or target.shown_id != str(target.id)
            or target.parent_id != row.parent_id
        ):
            raise OwnFieldRefused("Merge into another value of this list.")
        if any(v.id != row.id and v.shown_id == str(row.id) for v in values):
            raise OwnFieldRefused("Others are merged into this one: undo those first.")
        row.shown_id = str(target.id)
    db.flush()
    said: dict[str, object] = {"value": row.name, "shown_as": row.shown_id}
    _said(db, tenant_id, actor_id, row.list_id, said)


def used(db: Session, tenant_id: UUID, value_id: UUID) -> int:
    """How many records hold this value."""
    return db.execute(
        select(func.count())
        .select_from(RecordFieldValue)
        .where(
            RecordFieldValue.tenant_id == tenant_id,
            RecordFieldValue.value_id == value_id,
        )
    ).scalar_one()


def delete_value(
    db: Session, *, tenant_id: UUID, actor_id: str, value_id: UUID
) -> None:
    """Only a value nothing holds and nothing is merged into."""
    row = _value(db, tenant_id, value_id)
    values = values_of(db, tenant_id, row.list_id)
    merged = any(v.id != row.id and v.shown_id == str(row.id) for v in values)
    under = db.scalar(
        select(func.count())
        .select_from(PickValue)
        .where(PickValue.tenant_id == tenant_id, PickValue.parent_id == row.id)
    )
    if merged or under or used(db, tenant_id, row.id):
        raise OwnFieldRefused("It is used: switch it off or merge it.")
    list_id, name = row.list_id, row.name
    db.delete(row)
    db.flush()
    _said(db, tenant_id, actor_id, list_id, {"deleted": name})


def forget_fields(db: Session, tenant_id: UUID, record_ids: Sequence[UUID]) -> None:
    """A record removed for good keeps no value of an own field."""
    db.execute(
        delete(RecordFieldValue).where(
            RecordFieldValue.tenant_id == tenant_id,
            RecordFieldValue.record_id.in_(record_ids),
        )
    )


install_own_fields(
    OwnFieldsRoad(fields=_fields, source=_source, read=_read, save=_save)
)

__all__ = [
    "AUDIT_ACTIONS",
    "CHANGE_VALUES",
    "CONFIGURE_FIELDS",
    "MOST_FIELDS",
    "MOST_VALUES",
    "OwnFieldRefused",
    "add_field",
    "add_list",
    "add_value",
    "change_field",
    "delete_value",
    "fields_of",
    "lists_of",
    "merge_value",
    "move_value",
    "offer_value",
    "rename_value",
    "used",
    "values_of",
]
