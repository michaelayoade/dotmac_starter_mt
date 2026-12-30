"""Departments and other dimensions that stand for another module's records.

A dimension may follow a record list by its code (`people.staff_department`,
say). Each record is one value, linked by its id, with its code and name copied.
The other module is never imported: without it nothing follows and nothing
breaks. A booking names the record; the ledger finds the value.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    STAFF,
    Dataset,
    DatasetQuery,
    Use,
    Viewer,
    installed_record,
)
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting import service
from dotmac_accounting.contracts import (
    AccountingError,
    CreateDimension,
    CreateDimensionValue,
)
from dotmac_accounting.models import AccountingDimension, AccountingDimensionValue

_READER: Final = Viewer(UUID(int=0), lambda _: True, STAFF, system=True)
_FIELDS: Final = ("id", "code", "name")


def _followable(kind: str) -> Dataset | None:
    data = installed_record(kind)
    if data is None or not {"code", "name"} <= {c.name for c in data.columns}:
        return None
    return data


def _records(
    db: Session, tenant_id: UUID, data: Dataset, ids: tuple[str, ...] = ()
) -> dict[UUID, tuple[str, str]]:
    found: dict[UUID, tuple[str, str]] = {}
    after = None
    while True:
        page = data.reader.page(
            db,
            TenantScope(tenant_id),
            DatasetQuery(
                viewer=_READER,
                columns=_FIELDS,
                filters={},
                after=after,
                limit=200,
                ids=ids,
                road=Use.LIST,
                # a value stands in the choices of everybody who books
                chooses_for="accounting",
            ),
        )
        for row in page.rows:
            found[UUID(str(row["id"]))] = (str(row["code"]), str(row["name"]))
        after = page.next
        if after is None:
            return found


def follow(db: Session, tenant_id: UUID) -> int:
    """Bring every following dimension's values up to its records: new ones
    made, names and codes renewed. Nothing is removed: what was booked stays."""
    changed = 0
    for dimension in db.scalars(
        select(AccountingDimension).where(
            AccountingDimension.tenant_id == tenant_id,
            AccountingDimension.record_kind != "",
            AccountingDimension.is_active.is_(True),
        )
    ):
        data = _followable(dimension.record_kind)
        if data is None:
            continue
        held = {
            value.record_id: value
            for value in db.scalars(
                select(AccountingDimensionValue).where(
                    AccountingDimensionValue.tenant_id == tenant_id,
                    AccountingDimensionValue.dimension_id == dimension.id,
                )
            )
            if value.record_id is not None
        }
        for record_id, (code, name) in _records(db, tenant_id, data).items():
            value = held.get(record_id)
            if value is None:
                _add(db, tenant_id, dimension, record_id, code, name)
                changed += 1
            elif (value.code, value.name) != (code.upper(), name):
                value.code, value.name = code.upper(), name
                changed += 1
    db.flush()
    return changed


def _add(
    db: Session,
    tenant_id: UUID,
    dimension: AccountingDimension,
    record_id: UUID,
    code: str,
    name: str,
) -> AccountingDimensionValue:
    value = service.create_dimension_value(
        db,
        scope=TenantScope(tenant_id),
        command=CreateDimensionValue(dimension.id, code, name),
    )
    value.record_id = record_id
    db.flush()
    return value


def values_for(
    db: Session, tenant_id: UUID, records: tuple[tuple[str, UUID], ...]
) -> tuple[tuple[UUID, UUID], ...]:
    """(dimension, value) for each (record kind, record id) a booking names.
    A kind no dimension follows adds nothing."""
    out = []
    for kind, record_id in records:
        dimension = db.scalar(
            select(AccountingDimension)
            .where(
                AccountingDimension.tenant_id == tenant_id,
                AccountingDimension.record_kind == kind,
                AccountingDimension.is_active.is_(True),
            )
            .order_by(AccountingDimension.code)
            .limit(1)
        )
        if dimension is None:
            continue
        value = db.scalar(
            select(AccountingDimensionValue).where(
                AccountingDimensionValue.tenant_id == tenant_id,
                AccountingDimensionValue.dimension_id == dimension.id,
                AccountingDimensionValue.record_id == record_id,
            )
        )
        if value is None:
            data = _followable(kind)
            found = (
                {} if data is None else _records(db, tenant_id, data, (str(record_id),))
            )
            if record_id not in found:
                continue
            value = _add(db, tenant_id, dimension, record_id, *found[record_id])
        out.append((dimension.id, value.id))
    return tuple(out)


def _may_read(ctx: ListContext, data: Dataset) -> bool:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    person: Any = signed_in_person(ctx.db)
    return (
        tenant is not None
        and person is not None
        and authorize_party(ctx.db, tenant=tenant, party=person, code=data.permission)
    )


def create_dimension_form(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    kind = (values.get("record_kind") or "").strip()
    if kind:
        data = _followable(kind)
        # its names will be shown with the books: only who reads it may say so
        if data is None or not _may_read(ctx, data):
            raise ConflictError(
                "There is no list of that name you can read.", code="blocked"
            )
    try:
        row = service.create_dimension(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateDimension(
                values["code"], values["name"], values.get("description")
            ),
        )
    except AccountingError as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    row.record_kind = kind
    ctx.db.flush()
    if kind:
        follow(ctx.db, ctx.tenant_id)
    return row.id


def create_value_form(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    try:
        return service.create_dimension_value(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateDimensionValue(
                values["dimension_id"], values["code"], values["name"]
            ),
        ).id
    except AccountingError as exc:
        raise ConflictError(str(exc), code="blocked") from exc


def follow_records_job(session: Session, scope: Any, run_context: Any) -> Any:
    from dotmac_accounting.posting_jobs import _outcome

    changed = follow(session, scope.tenant_id)
    return _outcome(run_context, f"changed {changed}", {"changed": changed})


__all__ = [
    "create_dimension_form",
    "create_value_form",
    "follow",
    "follow_records_job",
    "values_for",
]
