"""The page where an organisation adds needs to a kind of record."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.doctype_resource import Resource, loaded_resources
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from dotmac_records import company_needs as needs

router = APIRouter(prefix="/needs", tags=["web"])
_NS = "records/admin/records/"
_NAV = "records.bin"


def _kinds() -> dict[str, Resource]:
    return {item.model.__kind__.code: item for item in loaded_resources()}


def _holds(db: Session, tenant: Tenant, party: Party) -> Callable[[str], bool]:
    return lambda code: authorize_party(db, tenant=tenant, party=party, code=code)


def _words(item: Resource) -> dict[str, str]:
    labels = {column.name: column.label for column in item.data.columns}
    return {
        name: labels.get(name) or name.replace("_", " ").capitalize()
        for name in needs.fields_of(item.model)
        if name in (needs.fillable(item.model, "change") or ())
    }


def _page(
    request: Request,
    db: Session,
    tenant: Tenant,
    code: str,
    *,
    said: dict[str, str] | None = None,
    preview: needs.Preview | None = None,
    error: str = "",
) -> HTMLResponse:
    item = _kinds().get(code)
    if item is None:
        raise HTTPException(404)
    declared = item.model.__kind__
    labels = _words(item)
    steps = {a.code: a.label for a in declared.record_actions}
    return render(
        request,
        _NS + "needs.html",
        {
            "active_nav": _NAV,
            "code": code,
            "title": declared.plural,
            "module": [
                (
                    " or ".join(labels.get(n, n) for n in need.names),
                    ", ".join(steps.get(s, s) for s in need.at),
                )
                for need in declared.must
            ],
            "rows": [
                {
                    "id": row.id,
                    "what": " or ".join(labels.get(n, n) for n in row.names.split()),
                    "step": steps.get(row.at_step, row.at_step),
                    "when": f"{labels.get(row.when_field, row.when_field)} "
                    f"{row.when_test} {row.when_value}".strip(),
                    "active": row.active,
                    "fits": needs.fits(row),
                }
                for row in needs.rows_of(db, tenant.id, code)
            ],
            "fields": sorted(labels.items(), key=lambda pair: pair[1]),
            "steps": [(c, steps[c]) for c in needs.steps_of(item.model)],
            "tests": needs.TESTS,
            "said": said or {},
            "preview": preview,
            "error": error,
        },
    )


@router.get("", name="needs", response_model=None)
def needs_index(
    request: Request,
    party: Party = Depends(require_web_permission(needs.CONFIGURE_NEEDS)),
) -> HTMLResponse:
    kinds = sorted(
        ((c, i.model.__kind__.plural) for c, i in _kinds().items()),
        key=lambda pair: pair[1],
    )
    return render(
        request, _NS + "needs_index.html", {"active_nav": _NAV, "kinds": kinds}
    )


@router.get("/{code}", name="needs_kind", response_model=None)
def needs_kind(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(needs.CONFIGURE_NEEDS)),
) -> HTMLResponse:
    return _page(request, db, tenant, code)


@router.post("/{code}", name="need_save", response_model=None)
async def need_save(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(needs.CONFIGURE_NEEDS)),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()

    def save() -> HTMLResponse | None:
        if code not in _kinds():
            raise HTTPException(404)
        said: dict[str, Any] = {
            "names": str(form.get("names", "")),
            "at_step": str(form.get("at_step", "")),
            "when_field": str(form.get("when_field", "")),
            "when_test": str(form.get("when_test", "is")),
            "when_value": str(form.get("when_value", "")).strip(),
            "least": 1,
        }
        try:
            if form.get("need_id"):
                try:
                    need_id = uuid.UUID(str(form["need_id"]))
                except ValueError:
                    raise HTTPException(404) from None
                needs.switch(
                    db,
                    tenant_id=tenant.id,
                    actor_id=str(party.id),
                    need_id=need_id,
                    active="active" in form,
                )
            elif "preview" in form:
                counted = needs.preview(
                    db, tenant.id, code, holds=_holds(db, tenant, party), **said
                )
                return _page(request, db, tenant, code, said=said, preview=counted)
            else:
                needs.add(
                    db,
                    tenant_id=tenant.id,
                    actor_id=str(party.id),
                    holds=_holds(db, tenant, party),
                    record_type=code,
                    **said,
                )
        except needs.NeedRefused as refused:
            db.rollback()
            return _page(request, db, tenant, code, said=said, error=str(refused))
        return None

    shown = await run_in_threadpool(save)
    if shown is not None:
        return shown
    return RedirectResponse(
        surface_path(request, "needs_kind", code=code), status_code=303
    )
