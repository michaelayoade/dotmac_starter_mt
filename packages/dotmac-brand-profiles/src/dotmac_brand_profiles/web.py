"""The organisation's brand: what is in force, the draft, the history.

The pages are the kernel's versions pages (`versions.py` says what a brand is to
them). Here are only the two addresses the settings area points at, throwing a
draft away, and the pictures of a version that is not in force."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.record_versions import versions_page, versions_router
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import delete
from sqlalchemy.orm import Session

from dotmac_brand_profiles.assets import CONTENT_TYPES, SAFE_HEADERS
from dotmac_brand_profiles.models import BrandProfileDraft
from dotmac_brand_profiles.versions import (
    CODE,
    ENTITY,
    MANAGE,
    PUBLISH,
    READ,
    VERSIONED,
    binding_of,
    draft_of,
    reference_of,
)

router = APIRouter(prefix="/settings/brand", tags=["web"])


def _settings_page(active: str) -> Callable[..., HTMLResponse]:
    def page(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(READ)),
    ) -> HTMLResponse:
        # The settings menu around it, when the app has a settings area.
        provider = getattr(request.app.state, "settings_workspace", None)
        workspace: Any = (
            provider(request, db, tenant, party, active).get("workspace")
            if provider
            else None
        )

        def may(code: str) -> bool:
            return bool(authorize_party(db, tenant=tenant, party=party, code=code))

        return versions_page(
            VERSIONED,
            request,
            db,
            tenant.id,
            tenant.id,
            may_change=may(MANAGE),
            may_publish=may(PUBLISH),
            workspace=workspace,
            notice=""
            if app_address(db, tenant.id)
            else f"{ADDRESS_NOT_SET.default} (BRAND_APP_URL, set at installation).",
        )

    return page


router.add_api_route(
    "/organisation",
    _settings_page("brand.organisation"),
    methods=["GET"],
    name="organisation",
)
router.add_api_route(
    "/branding", _settings_page("brand.branding"), methods=["GET"], name="branding"
)


@router.post("/of/{brand}/discard", name="discard_draft")
def discard_draft(
    request: Request,
    brand: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(MANAGE)),
) -> Response:
    if brand != tenant.id:
        raise NotFoundError("Not found")
    draft = draft_of(db, tenant.id)
    if draft is not None:
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_party_id=party.id,
            actor_type="user",
            actor_id=str(party.id),
            action=f"{CODE}.discard",
            entity_type=ENTITY,
            entity_id=str(draft.id),
        )
        db.execute(
            delete(BrandProfileDraft).where(BrandProfileDraft.tenant_id == tenant.id)
        )
    return RedirectResponse(surface_path(request, "branding"), status_code=303)


@router.get("/of/{brand}/picture/{slot}/{number}", name="picture")
def picture(
    request: Request,
    brand: UUID,
    slot: str,
    number: int,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> Response:
    binding = binding_of(request)
    if brand != tenant.id or binding is None:
        raise NotFoundError("Not found")
    reference = reference_of(db, tenant.id, slot, number)
    if reference is None:
        raise NotFoundError("Not found")
    scope = binding.scope_for(tenant.id)
    try:
        target = binding.files.read_target(db, scope=scope, file_ref=reference)
        binding.release(db)  # storage runs outside the database step
        verified = binding.files.read_checked(scope=scope, target=target)
    except Exception:
        # not found, foreign, purged, mismatched: all the same answer
        raise NotFoundError("Not found") from None
    media_type = CONTENT_TYPES.get(str(verified.media_type).lower())
    if media_type is None:
        raise NotFoundError("Not found")
    return Response(
        content=verified.content,
        media_type=media_type,
        headers={**SAFE_HEADERS, "Cache-Control": "no-store"},
    )


router.include_router(versions_router(VERSIONED), prefix="/of")

__all__ = ["MANAGE", "PUBLISH", "READ", "router"]
