"""Custom field definitions + values API.

Guard pattern matches `app.features.settings.router` / `app.features.rbac.
router` exactly: router-level `Depends(require_tenant)` plus a per-route
`Depends(require_permission("custom_fields.manage"))`. The VALUES endpoints (`GET`/`PUT
.../values`) could arguably be opened to any authenticated user once this
app grows real UI roles — noted here rather than guessed at: **loosen
per-route in phase 2b when UI roles land.** For phase 2a, every route below
uses the admin guard for consistency with the rest of the tenant-admin
surface (settings, rbac).

Router is a thin wrapper — validate -> authorize -> delegate to
`app.features.custom_fields.service`. No direct DB queries here (enforced by
`tests/architecture/test_thin_wrappers.py`).

**`entity_type`-filter decision (GET /custom-fields/definitions):** the Task
9 service only exposes `list_for_entity(db, tenant_id, entity_type, ...)` —
there is no "list every definition for every entity_type" service function.
Rather than add new service surface for a list-all path this task doesn't
otherwise need, `entity_type` is a REQUIRED query parameter here — the route
delegates straight to `list_for_entity` with no added service logic. Pagination
(`limit`/`offset`, `ge=0`/`le=200` matching `rbac`'s bounds) is applied by
this router via a plain list slice over `list_for_entity`'s result, since
that service function has no `limit`/`offset` parameters of its own (unlike
`rbac_service.list_roles`, which paginates at the DB layer) and this task's
file list doesn't include modifying `service.py`. This is still just
Python-level slicing, not a DB query, so it doesn't trip the thin-wrapper
check.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.deps import (
    get_db,
    require_capability,
    require_permission,
    require_tenant,
)
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_versions import require_seen, row_version
from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.orm import Session

from app.features.custom_fields import service as custom_fields_service
from app.features.custom_fields.models import CustomFieldDefinition
from app.features.custom_fields.schemas import (
    CustomFieldCreate,
    CustomFieldRead,
    CustomFieldUpdate,
    CustomFieldValues,
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

# SoT: `app/features/custom_fields/models.py::CustomFieldDefinition` is the
# authority for which columns are `nullable=False`. These six are typed as
# `X | None = None` in `CustomFieldUpdate` purely so `model_dump(exclude_unset=True)`
# can distinguish "not sent" from "sent" — NOT because the column accepts
# NULL. A client that explicitly PATCHes `{"is_required": null}` must be
# rejected here, before `service.update_field`'s `setattr` loop reaches it
# and SQLAlchemy dies with a masked 500 IntegrityError. Kept as a literal
# frozenset (not derived from the Pydantic model) because Pydantic has no
# cheap way to ask "which Optional fields are Optional only for
# exclude_unset purposes, not because the underlying column is nullable" —
# keep this set in sync with `models.py`'s `nullable=False` columns by hand.
NOT_NULLABLE_FIELDS = frozenset(
    {
        "field_type",
        "is_required",
        "display_order",
        "show_in_list",
        "show_in_form",
        "show_in_detail",
    }
)

router = APIRouter(
    prefix="/custom-fields",
    tags=["custom-fields"],
    dependencies=[Depends(require_tenant)],
)
# A person's values are a person's record, asked with the party module's right:
# these two are mounted by ``link.py``, only where that module is.
person_router = APIRouter(
    prefix="/custom-fields",
    tags=["custom-fields"],
    dependencies=[Depends(require_tenant)],
)
# A licence may stop new use, never reading, changing or closing off what is
# there: only making a new definition asks it.
_NEW = [Depends(require_capability("custom_fields.use"))]


@router.post(
    "/definitions",
    response_model=CustomFieldRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=_NEW,
)
def create_definition(
    payload: CustomFieldCreate,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("custom_fields.manage")),
) -> CustomFieldDefinition:
    return custom_fields_service.create_field(db, tenant.id, payload)


@router.get("/definitions", response_model=list[CustomFieldRead])
def list_definitions(
    entity_type: str = Query(...),
    limit: int = Query(default=DEFAULT_LIMIT, ge=0, le=MAX_LIMIT),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("custom_fields.manage")),
) -> list[CustomFieldDefinition]:
    """`entity_type` is REQUIRED (not optional) because the underlying
    service only exposes `list_for_entity(db, tenant_id, entity_type, ...)` —
    there is no "list every definition for every entity_type" service call to
    delegate to (see module docstring for the full rationale)."""
    definitions = custom_fields_service.list_for_entity(db, tenant.id, entity_type)
    return definitions[offset : offset + limit]


@router.get("/definitions/{field_id}", response_model=CustomFieldRead)
def get_definition(
    field_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("custom_fields.manage")),
) -> CustomFieldDefinition:
    return custom_fields_service.get_field(db, tenant.id, field_id)


@router.patch("/definitions/{field_id}", response_model=CustomFieldRead)
def update_definition(
    field_id: UUID,
    payload: CustomFieldUpdate,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("custom_fields.manage")),
    if_match: str = Header(),
) -> CustomFieldDefinition:
    require_seen(db, custom_fields_service.get_field(db, tenant.id, field_id), if_match)
    updates = payload.model_dump(exclude_unset=True)
    for key in NOT_NULLABLE_FIELDS:
        if key in updates and updates[key] is None:
            raise BadRequestError(f"{key} cannot be null")
    return custom_fields_service.update_field(db, tenant.id, field_id, updates)


@router.delete(
    "/definitions/{field_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
def deactivate_definition(
    field_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("custom_fields.manage")),
    if_match: str = Header(),
) -> None:
    require_seen(db, custom_fields_service.get_field(db, tenant.id, field_id), if_match)
    custom_fields_service.deactivate_field(db, tenant.id, field_id)


@person_router.get(
    "/{entity_type}/{entity_id}/values",
    response_model=CustomFieldValues,
)
def get_values(
    entity_type: str,
    entity_id: UUID,
    response: Response,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("party.see_all")),
) -> dict[str, Any]:
    response.headers["ETag"] = row_version(
        custom_fields_service.values_row(db, entity_type, entity_id)
    )
    return custom_fields_service.get_values(db, tenant.id, entity_type, entity_id)


@person_router.put(
    "/{entity_type}/{entity_id}/values",
    response_model=CustomFieldValues,
    dependencies=[Depends(require_permission("party.see_all"))],
)
def set_values(
    entity_type: str,
    entity_id: UUID,
    payload: CustomFieldValues,
    response: Response,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("parties.party.change")),
    if_match: str = Header(),
) -> dict[str, Any]:
    row = custom_fields_service.values_row(db, entity_type, entity_id)
    require_seen(db, row, if_match)
    saved = custom_fields_service.set_values(
        db, tenant.id, entity_type, entity_id, payload.root
    )
    response.headers["ETag"] = row_version(row)
    return saved
