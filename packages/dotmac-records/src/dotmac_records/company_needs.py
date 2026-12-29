"""The needs an organisation adds to what the modules declare.

A row only adds: there is no value for "not needed", and nothing here touches a
module's own need. Asked is the database's, the module's and the company's
together.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_columns import holds_secret
from dotmac_kernel.contributions import ContributionError, loaded_modules
from dotmac_kernel.doctype import field_of, kinds_by_table
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.module_choice import switched_off
from dotmac_kernel.needs import Must, counted, is_count, must, set_company_needs
from dotmac_kernel.still_missing import judged
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_records.models import SCHEMA, CompanyNeed

CONFIGURE_NEEDS = "records.needs.configure"
CHANGED_ACTION = "records.need.changed"
AUDIT_ACTIONS = (CHANGED_ACTION,)
MOST = 50
TESTS: Final = ("is", "is_not", "empty", "not_empty", "greater", "less")
_TECHNICAL: Final = frozenset(
    {"id", "tenant_id", "created_at", "updated_at", "version"}
)

logger = logging.getLogger(__name__)


class NeedRefused(ValueError):
    """Not saved; the text says why."""


@dataclass(frozen=True, slots=True)
class Preview:
    lacking: int
    looked_at: int
    #: There are more records than were looked at.
    more: bool


def _kind(code: str) -> tuple[Any, type] | None:
    return next((k for k in kinds_by_table().values() if k[0].code == code), None)


def fields_of(model: type) -> list[str]:
    """What a company may ask of one kind: its own columns."""
    declared = model.__kind__  # type: ignore[attr-defined]
    table: Any = model.__table__  # type: ignore[attr-defined]
    life = declared.lifecycle
    skipped = _TECHNICAL | ({life.column} if life.actions else set())
    return [c.name for c in table.columns if c.name not in skipped and not _secret(c)]


def _secret(column: Any) -> bool:
    """Never asked about: the count would tell what it holds."""
    said = field_of(column)
    return holds_secret(column) or bool(said and said.secret)


def _refuse_unseen(
    record_type: str, names: str, when_field: str, holds: Callable[[str], bool]
) -> None:
    """A count of records answers a question about them: the person asking must
    be allowed to read the records and every field the need names."""
    found = _kind(record_type)
    assert found is not None  # _build refused otherwise
    declared, model = found
    columns: Any = model.__table__.c  # type: ignore[attr-defined]
    if not holds(declared.read):
        raise NeedRefused("You may not read these records.")
    for name in (*names.split(), when_field):
        if is_count(name):
            other = _kind(counted(name)[0])
            if other is None or not holds(other[0].read):
                raise NeedRefused("You may not read those records.")
        elif name:
            said = field_of(columns[name])
            if said and said.right and not holds(said.right):
                raise NeedRefused("These records have no such field.")


def steps_of(model: type) -> list[str]:
    """The actions a company may ask a need at: those that go on when code
    presses them with something missing (``even_off=True``: they take back or
    end). On any other, marked ``False`` too, a job that presses it below
    another step would be refused and undo what that one had kept."""
    declared = model.__kind__  # type: ignore[attr-defined]
    return [
        a.code for a in declared.record_actions if a.even_off is True and not a.job_only
    ]


def fillable(model: type, at_step: str) -> frozenset[str] | None:
    """The fields a person can fill on the kind's forms, ``None`` where the kind
    has none here. A need of every save must be a box of the form for a new
    record, or no new record could be made."""
    item = next((r for r in loaded_resources() if r.model is model), None)
    if item is None:
        return None
    forms = {
        action.code: frozenset(field.name for field in action.fields)
        for action in item.kind.declared.spec.actions
        if action.code in ("create", "change")
    }
    if not forms:
        return None
    if not at_step and "create" in forms:
        return forms["create"]
    return frozenset().union(*forms.values())


def _build(
    code: str,
    names: str,
    at_step: str,
    when_field: str,
    when_test: str,
    when_value: str,
    least: int,
) -> Must:
    """The need of one row, refused where it says something that isn't there."""
    found = _kind(code)
    if found is None:
        raise NeedRefused("There is no such kind of record.")
    model = found[1]
    wanted = tuple(names.split())
    columns = fields_of(model)
    for name in wanted:
        if is_count(name):
            other = _kind(counted(name)[0])
            link = counted(name)[1] or (other[0].parent if other else "")
            if other is None or link not in other[1].__table__.c:  # type: ignore[attr-defined]
                raise NeedRefused("Those records do not point here.")
        elif name not in columns:
            raise NeedRefused("These records have no such field.")
    if at_step and at_step not in steps_of(model):
        raise NeedRefused(
            "A need cannot be asked at that step: the system may press it inside "
            "another one, which would then be undone."
        )
    boxes = fillable(model, at_step)
    if boxes is not None and not all(is_count(name) for name in wanted):
        if not boxes & set(wanted):
            raise NeedRefused("The form for a new record has no such box.")
    when: list[tuple[Any, str, Any]] = []
    if when_field:
        if when_field not in columns:
            raise NeedRefused("These records have no such field.")
        if when_test not in TESTS:
            raise NeedRefused("That is no test.")
        when.append((when_field, when_test, when_value))
    try:
        return must(*wanted, at=at_step or (), when=when, least=least)
    except ValueError as refused:
        raise NeedRefused(str(refused)) from None


def fits(row: CompanyNeed) -> bool:
    """Whether the row still asks something: after an upgrade a field or a box
    may be gone, and then it rests."""
    try:
        _build(
            row.record_type,
            row.names,
            row.at_step,
            row.when_field,
            row.when_test,
            row.when_value,
            row.least,
        )
    except NeedRefused:
        return False
    return True


def rows_of(db: Session, tenant_id: UUID, record_type: str = "") -> list[CompanyNeed]:
    found = select(CompanyNeed).where(CompanyNeed.tenant_id == tenant_id)
    if record_type:
        found = found.where(CompanyNeed.record_type == record_type)
    order = (CompanyNeed.record_type, CompanyNeed.names, CompanyNeed.id)
    return list(db.scalars(found.order_by(*order)).all())


def read(db: Any, tenant_id: UUID) -> dict[str, list[Must]]:
    """The port the kernel asks. A row that no longer fits its kind (a field
    gone after an upgrade) asks nothing and is logged."""
    try:
        composed = "records" in loaded_modules().codes
    except ContributionError:  # nothing composed, so no table of ours
        return {}
    if not composed or switched_off(SCHEMA):
        return {}
    out: dict[str, list[Must]] = {}
    for row in rows_of(db, tenant_id):
        if not row.active:
            continue
        try:
            need = _build(
                row.record_type,
                row.names,
                row.at_step,
                row.when_field,
                row.when_test,
                row.when_value,
                row.least,
            )
        except NeedRefused:
            logger.warning("a company need of %s no longer fits", row.record_type)
            continue
        out.setdefault(row.record_type, []).append(need)
    return out


def preview(
    db: Session,
    tenant_id: UUID,
    record_type: str,
    *,
    holds: Callable[[str], bool],
    **said: Any,
) -> Preview:
    """How many records as they are would lack it. ``holds``: what the person
    asking may do."""
    need = _build(record_type, **said)
    _refuse_unseen(record_type, said["names"], said.get("when_field", ""), holds)
    found = _kind(record_type)
    assert found is not None  # _build refused otherwise
    model = found[1]
    table: Any = model.__table__  # type: ignore[attr-defined]
    ids, looked_at, more = judged(db, model, (need,), (table.c.tenant_id == tenant_id,))
    return Preview(len(ids), looked_at, more)


def _audit(
    db: Session, tenant_id: UUID, actor_id: str, row: CompanyNeed, how: str
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=UUID(actor_id),
        actor_type="user",
        actor_id=actor_id,
        action=CHANGED_ACTION,
        entity_type="records.need",
        entity_id=str(row.id),
        details={
            "kind": row.record_type,
            "needed": row.names,
            "step": row.at_step,
            "when": f"{row.when_field} {row.when_test} {row.when_value}".strip(),
            "change": how,
        },
    )


def add(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: str,
    holds: Callable[[str], bool],
    record_type: str,
    names: str,
    at_step: str = "",
    when_field: str = "",
    when_test: str = "is",
    when_value: str = "",
    least: int = 1,
) -> CompanyNeed:
    _build(record_type, names, at_step, when_field, when_test, when_value, least)
    _refuse_unseen(record_type, names, when_field, holds)
    held = rows_of(db, tenant_id, record_type)
    if len([r for r in held if r.active]) >= MOST:
        raise NeedRefused(f"A kind of record has at most {MOST} needs.")
    row = CompanyNeed(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        record_type=record_type,
        names=" ".join(names.split()),
        at_step=at_step,
        when_field=when_field,
        when_test=when_test if when_field else "",
        when_value=when_value if when_field else "",
        least=least,
        active=True,
    )
    db.add(row)
    db.flush()
    _audit(db, tenant_id, actor_id, row, "added")
    return row


def switch(
    db: Session, *, tenant_id: UUID, actor_id: str, need_id: UUID, active: bool
) -> None:
    row = db.get(CompanyNeed, need_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        raise NeedRefused("There is no such need.")
    row.active = active
    db.flush()
    _audit(db, tenant_id, actor_id, row, "switched on" if active else "switched off")


set_company_needs(read)


__all__ = [
    "AUDIT_ACTIONS",
    "CONFIGURE_NEEDS",
    "TESTS",
    "NeedRefused",
    "Preview",
    "add",
    "fields_of",
    "preview",
    "read",
    "rows_of",
    "steps_of",
    "switch",
]
