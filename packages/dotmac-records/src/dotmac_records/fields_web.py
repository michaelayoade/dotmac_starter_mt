"""The pages where fields and pick lists are made."""

from __future__ import annotations

import uuid
from typing import Any

from dotmac_kernel.datasets import OTHERS
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.doctype_resource import Resource, blocks_of, loaded_resources
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_own_fields import TYPES, changeable, takes_own_fields
from dotmac_kernel.record_versions import require_same, stamp
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from dotmac_records import own_fields as own

router = APIRouter(prefix="/fields", tags=["web"])
_NS = "records/admin/records/"
_NAV = "records.bin"


def _kinds() -> dict[str, Resource]:
    return {
        item.code: item
        for item in loaded_resources()
        if takes_own_fields(item.model) and changeable(item)
    }


def _kind(code: str) -> tuple[Resource, frozenset[str]]:
    item = _kinds().get(code)
    if item is None:
        raise HTTPException(404)
    return item, frozenset(s.audience for s in item.model.__kind__.shown) & OTHERS


def _used(item: Resource) -> tuple[frozenset[str], frozenset[str]]:
    """What the kind's page already says: field names and headings, and the
    titles of its panels."""
    names: set[str] = set()
    panels = {"details", "comments", "files", "history"}
    columns = list(item.data.columns)
    for block in blocks_of(item):
        columns += [field.column for field in block.added.fields]
        panels.add(block.model.__kind__.name.casefold())
    for line in item.lines:
        columns += list(line.data.columns)
        panels.add(line.model.__kind__.plural.casefold())
    for column in columns:
        names |= {column.name.casefold(), column.label.casefold()}
    return frozenset(names - {""}), frozenset(panels)


def _id(given: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(given)) if given else None
    except ValueError:
        raise HTTPException(404) from None


def _page(request: Request, name: str, context: dict[str, Any]) -> HTMLResponse:
    return render(request, _NS + name, {"active_nav": _NAV, **context})


def _field_shown(row: Any) -> dict[str, object]:
    """What a field's form draws and its save overwrites."""
    names = ("required", "private", "section", "position", "audiences", "active")
    return {name: getattr(row, name) for name in names}


def _value_shown(row: Any) -> dict[str, object]:
    """What a value's form draws: its name, what it belongs to, what it shows as."""
    return {
        "name": row.name,
        "parent_id": str(row.parent_id),
        "shown_id": row.shown_id,
    }


def _unchanged(db: Session, row: Any, shown: Any, given: object) -> None:
    """Hold the row, read it again, and refuse a save from an older page."""
    db.refresh(row, with_for_update=True)
    require_same(stamp(shown(row)), str(given or ""))


def _kind_page(
    request: Request, db: Session, tenant: Tenant, code: str, error: str = ""
) -> HTMLResponse:
    item, outside = _kind(code)
    fields = own.fields_of(db, tenant.id, code, off=True)
    return _page(
        request,
        "field_kind.html",
        {
            "code": code,
            "title": item.model.__kind__.plural,
            "fields": fields,
            "seen": {row.id: stamp(_field_shown(row)) for row in fields},
            "lists": [
                row for row in own.lists_of(db, tenant.id) if row.retired_on is None
            ],
            "types": sorted(TYPES),
            "audiences": sorted(outside),
            "error": error,
        },
    )


def _list_page(
    request: Request, db: Session, tenant: Tenant, list_id: uuid.UUID, error: str = ""
) -> HTMLResponse:
    found = next((i for i in own.lists_of(db, tenant.id) if i.id == list_id), None)
    if found is None:
        raise HTTPException(404)
    values = own.values_of(db, tenant.id, list_id)
    above = (
        []
        if found.parent_id is None
        else [
            v
            for v in own.values_of(db, tenant.id, found.parent_id)
            if v.shown_id == str(v.id)
        ]
    )
    names = {str(v.id): v.name for v in values}
    return _page(
        request,
        "field_list.html",
        {
            "list": found,
            "values": [
                {
                    "id": v.id,
                    "name": v.name,
                    "active": v.active,
                    "parent_id": v.parent_id,
                    "seen": stamp(_value_shown(v)),
                    "used": own.used(db, tenant.id, v.id),
                    "merged": ""
                    if v.shown_id == str(v.id)
                    else names.get(v.shown_id, ""),
                }
                for v in values
            ],
            "targets": [v for v in values if v.shown_id == str(v.id)],
            "above": above,
            "error": error,
        },
    )


@router.get("", name="fields", response_model=None)
def fields_index(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(own.CONFIGURE_FIELDS)),
) -> HTMLResponse:
    return _page(
        request,
        "fields.html",
        {
            "kinds": sorted(
                ((c, i.model.__kind__.plural) for c, i in _kinds().items()),
                key=lambda pair: pair[1],
            ),
            "lists": own.lists_of(db, tenant.id),
        },
    )


@router.get("/kind/{code}", name="field_kind", response_model=None)
def field_kind(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(own.CONFIGURE_FIELDS)),
) -> HTMLResponse:
    return _kind_page(request, db, tenant, code)


def _number(text: str) -> int:
    return int(text) if text.strip().isdigit() and len(text) < 6 else 0


@router.post("/kind/{code}", name="field_save", response_model=None)
async def field_save(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(own.CONFIGURE_FIELDS)),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()

    def save() -> HTMLResponse | None:
        item, outside = _kind(code)
        used, panels = _used(item)
        said: dict[str, Any] = {
            "tenant_id": tenant.id,
            "actor_id": str(party.id),
            "outside": outside,
            "required": "required" in form,
            "private": "private" in form,
            "section": str(form.get("section", "")),
            "position": _number(str(form.get("position", ""))),
            "audiences": [a for a in outside if f"to_{a}" in form],
        }
        try:
            if form.get("field_id"):
                field_id = uuid.UUID(str(form["field_id"]))
                held = {f.id: f for f in own.fields_of(db, tenant.id, code, off=True)}
                if field_id not in held:
                    raise HTTPException(404)
                _unchanged(db, held[field_id], _field_shown, form.get("seen"))
                own.change_field(
                    db,
                    field_id=field_id,
                    active="active" in form,
                    panels=panels,
                    **said,
                )
            else:
                picked = str(form.get("list_id", ""))
                own.add_field(
                    db,
                    record_type=code,
                    label=str(form.get("label", "")),
                    kind=str(form.get("kind", "")),
                    list_id=uuid.UUID(picked) if picked else None,
                    used_names=used,
                    panels=panels,
                    **said,
                )
        except (own.OwnFieldRefused, ConflictError) as refused:
            db.rollback()
            return _kind_page(request, db, tenant, code, str(refused))
        return None

    shown = await run_in_threadpool(save)
    if shown is not None:
        return shown
    return RedirectResponse(
        surface_path(request, "field_kind", code=code), status_code=303
    )


@router.post("/lists", name="list_add", response_model=None)
async def list_add(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(own.CONFIGURE_FIELDS)),
) -> RedirectResponse:
    form = await request.form()
    try:
        made = await run_in_threadpool(
            own.add_list,
            db,
            tenant_id=tenant.id,
            actor_id=str(party.id),
            name=str(form.get("name", "")),
            parent_id=_id(form.get("parent_id")),
        )
    except own.OwnFieldRefused as refused:
        raise HTTPException(409, str(refused)) from None
    return RedirectResponse(
        surface_path(request, "field_list", list_id=made.id), status_code=303
    )


@router.get("/lists/{list_id}", name="field_list", response_model=None)
def field_list(
    request: Request,
    list_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(own.CHANGE_VALUES)),
) -> HTMLResponse:
    return _list_page(request, db, tenant, list_id)


@router.post("/lists/{list_id}", name="value_save", response_model=None)
async def value_save(
    request: Request,
    list_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(own.CHANGE_VALUES)),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()

    def save() -> HTMLResponse | None:
        who: dict[str, Any] = {"tenant_id": tenant.id, "actor_id": str(party.id)}
        do, name = str(form.get("do", "")), str(form.get("name", ""))
        try:
            if do in ("retire", "bring_back"):
                own.retire_list(db, list_id=list_id, retired=do == "retire", **who)
                return None
            above = _id(form.get("parent_value"))
            if do == "add":
                own.add_value(db, list_id=list_id, name=name, parent_value=above, **who)
                return None
            value_id = uuid.UUID(str(form.get("value_id", "")))
            held = {v.id: v for v in own.values_of(db, tenant.id, list_id)}
            if value_id not in held:
                raise HTTPException(404)
            who["value_id"] = value_id
            # these overwrite what the form drew; the others say what they do
            if do in ("move", "rename", "merge"):
                _unchanged(db, held[value_id], _value_shown, form.get("seen"))
            if do == "move":
                own.move_value(db, parent_value=above, **who)
            elif do == "rename":
                own.rename_value(db, name=name, **who)
            elif do in ("on", "off"):
                own.offer_value(db, active=do == "on", **who)
            elif do == "merge":
                into = str(form.get("into", ""))
                own.merge_value(db, into=uuid.UUID(into) if into else None, **who)
            elif do == "delete":
                own.delete_value(db, **who)
        except (own.OwnFieldRefused, ConflictError) as refused:
            db.rollback()
            return _list_page(request, db, tenant, list_id, str(refused))
        return None

    shown = await run_in_threadpool(save)
    if shown is not None:
        return shown
    return RedirectResponse(
        surface_path(request, "field_list", list_id=list_id), status_code=303
    )
