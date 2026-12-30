"""The bin screen: list, restore, remove now and the settings per record type."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.recycle_bin import RestoreConflict
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from dotmac_ui.lists import ListDefinition, ListFieldDefinition, ListQuery, PageMeta
from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_records import bin as recycle

router = APIRouter(prefix="/bin", tags=["web"])

_PKG_DIR = Path(__file__).resolve().parent
_NS = "records/admin/records/"
READ = "records.bin.read"
RESTORE = "records.bin.restore"
REMOVE = "records.bin.remove_now"
CONFIGURE = "records.bin.configure"

_LIST = ListDefinition(
    key="records.bin",
    fields=(ListFieldDefinition("deleted_at", "Deleted", sortable=True),),
    default_sort="deleted_at",
    noun="item",
    noun_plural="items",
)
_COLUMNS = (
    {"key": "type", "label": "Type"},
    {"key": "record", "label": "Record"},
    {"key": "count", "label": "Items", "align": "end", "priority": 3},
    {"key": "by", "label": "Deleted by", "priority": 2},
    {"key": "deleted_at", "label": "Deleted", "priority": 2},
    {"key": "remove_after", "label": "Removed on"},
    {"key": "actions", "label": ""},
)


def template_dir() -> Path:
    return _PKG_DIR / "templates"


def _list_page(
    request: Request,
    db: Session,
    tenant: Tenant,
    page: int,
    error: str | None = None,
) -> HTMLResponse:
    query = ListQuery(_LIST, None, (), "deleted_at", "desc", page, 25)
    entries, total = recycle.list_entries(
        db, tenant_id=tenant.id, offset=query.offset, limit=query.per_page
    )
    names = {
        party.id: party.display_name
        for party in db.scalars(
            select(Party).where(
                Party.tenant_id == tenant.id,
                Party.id.in_({entry.deleted_by for entry in entries}),
            )
        )
    }
    types = recycle.record_types()
    held = recycle.held_entries(db, entries)
    rows: list[dict[str, Any]] = [
        {
            "id": entry.id,
            "type": types[entry.record_type].label
            if entry.record_type in types
            else entry.record_type,
            "record": str(entry.record_id),
            "count": entry.item_count,
            "by": names.get(
                entry.deleted_by,
                "System" if not entry.deleted_by.int else str(entry.deleted_by),
            ),
            "deleted_at": entry.deleted_at,
            "remove_after": entry.remove_after,
            "held": entry.id in held,
            "available": entry.record_type in types,
        }
        for entry in entries
    ]
    return render(
        request,
        _NS + "index.html",
        {
            "active_nav": "records.bin",
            "columns": _COLUMNS,
            "rows": rows,
            "query": query,
            "meta": PageMeta.from_query(query, total),
            "error": error,
        },
    )


@router.get("", name="list", response_model=None)
def bin_index(
    request: Request,
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> HTMLResponse:
    return _list_page(request, db, tenant, page)


@router.post("/{entry_id}/restore", name="restore", response_model=None)
def bin_restore(
    request: Request,
    entry_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(RESTORE, READ)),
) -> HTMLResponse | RedirectResponse:
    try:
        recycle.restore_entry(
            db, tenant_id=tenant.id, entry_id=entry_id, actor_id=party.id
        )
    except RestoreConflict as clash:
        message = clash.reason or (
            "a live record already uses the same value "
            f"({clash.constraint or 'unique value'}). Change it there first"
        )
        return _list_page(request, db, tenant, 1, f"Not restored: {message}.")
    except recycle.BinError as refused:
        return _list_page(request, db, tenant, 1, f"Not restored: {refused}.")
    return RedirectResponse(surface_path(request, "list"), status_code=303)


@router.get("/{entry_id}/remove", name="remove_form", response_model=None)
def bin_remove_form(
    request: Request,
    entry_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(REMOVE, READ)),
) -> HTMLResponse | RedirectResponse:
    entry = recycle.get_entry(db, tenant_id=tenant.id, entry_id=entry_id)
    if entry is None:
        return RedirectResponse(surface_path(request, "list"), status_code=303)
    types = recycle.record_types()
    spec = types.get(entry.record_type)
    return render(
        request,
        _NS + "remove.html",
        {
            "active_nav": "records.bin",
            "entry_id": entry.id,
            "label": spec.label if spec else entry.record_type,
            "count": entry.item_count,
        },
    )


@router.post("/{entry_id}/remove", name="remove", response_model=None)
def bin_remove(
    request: Request,
    entry_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(REMOVE, READ)),
) -> HTMLResponse | RedirectResponse:
    try:
        recycle.remove_now(
            db, tenant_id=tenant.id, entry_id=entry_id, actor_id=party.id
        )
    except recycle.BinError as refused:
        return _list_page(request, db, tenant, 1, f"Not removed: {refused}.")
    return RedirectResponse(surface_path(request, "list"), status_code=303)


@router.get("/settings", name="settings", response_model=None)
def bin_settings(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(CONFIGURE)),
) -> HTMLResponse:
    return _settings_page(request, db, tenant)


def _settings_page(
    request: Request, db: Session, tenant: Tenant, error: str = ""
) -> HTMLResponse:
    types = [
        recycle.type_setting(db, tenant_id=tenant.id, code=code)
        for code in sorted(recycle.record_types())
    ]
    limit = recycle.removal_limit(db, tenant_id=tenant.id)
    return render(
        request,
        _NS + "settings.html",
        {
            "active_nav": "records.bin",
            "types": types,
            "max_days": recycle.MAX_DAYS,
            "removal_limit": limit,
            "limit_seen": recycle.limit_stamp(limit),
            "seen": {
                item.spec.code: recycle.setting_stamp(item.can_delete, item.days)
                for item in types
            },
            "error": error,
        },
    )


@router.post("/settings", name="save_limit", response_model=None)
def bin_save_limit(
    request: Request,
    removal_limit: int = Form(..., ge=1, le=recycle.MAX_REMOVAL_LIMIT),
    seen: str = Form(""),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(CONFIGURE)),
) -> HTMLResponse | RedirectResponse:
    try:
        recycle.set_removal_limit(
            db,
            tenant_id=tenant.id,
            limit=removal_limit,
            actor_id=party.id,
            seen=seen,
        )
    except ConflictError as refused:
        return _settings_page(request, db, tenant, str(refused))
    return RedirectResponse(surface_path(request, "settings"), status_code=303)


@router.post("/settings/{code}", name="save_setting", response_model=None)
def bin_save_setting(
    request: Request,
    code: str,
    days: int = Form(..., ge=0, le=recycle.MAX_DAYS),
    can_delete: bool = Form(False),
    seen: str = Form(""),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(CONFIGURE)),
) -> HTMLResponse | RedirectResponse:
    try:
        recycle.set_type_setting(
            db,
            tenant_id=tenant.id,
            code=code,
            can_delete=can_delete,
            days=days,
            actor_id=party.id,
            seen=seen,
        )
    except ConflictError as refused:
        return _settings_page(request, db, tenant, str(refused))
    return RedirectResponse(surface_path(request, "settings"), status_code=303)


__all__ = ["router", "template_dir"]
