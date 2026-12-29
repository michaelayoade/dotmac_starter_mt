"""Template Studio's JSON API — a thin adapter over `service.py`.

Every route validates, authorizes, delegates, and shapes a response; none issues
a query of its own (hard rule 1). Authorization names the DECISION as a
permission code this module's own manifest declares and owns — `require_role`
would hardcode who satisfies it, which is the declaration's business.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import (
    authorize_party,
    get_db,
    require_capability,
    require_permission,
    require_tenant,
)
from dotmac_kernel.errors import ForbiddenError
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_versions import comparison, require_seen
from fastapi import APIRouter, Depends, Header, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from dotmac_template_studio import channel_choice, service
from dotmac_template_studio.models import Template, TemplateVersion
from dotmac_template_studio.schemas import (
    PublishRequest,
    RenderRequest,
    RenderResult,
    TemplateCreate,
    TemplateRead,
    TemplateUpdate,
    VersionComparison,
    VersionCreate,
    VersionRead,
    VersionUpdate,
)
from dotmac_template_studio.web import VERSIONED

router = APIRouter(
    prefix="/template-studio",
    tags=["template-studio"],
    dependencies=[Depends(require_tenant)],
)
# A licence may stop new use, never reading or closing off what is there: only a
# new template or version asks it.
_NEW = [Depends(require_capability("template_studio.use"))]


@router.get("/templates", response_model=list[TemplateRead])
def list_templates(
    channel: str | None = Query(default=None),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("template_studio.templates.read")),
) -> list[Template]:
    return service.list_templates(db, tenant.id, channel=channel)


@router.post(
    "/templates",
    response_model=TemplateRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=_NEW,
)
def create_template(
    payload: TemplateCreate,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_permission("template_studio.templates.manage")),
) -> Template:
    if payload.channel not in channel_choice.offered(db, tenant.id):
        raise BadRequestError(
            f"channel {payload.channel!r} has no connection that is set up"
        )
    template = service.create_template(
        db,
        tenant.id,
        slug=payload.slug,
        channel=payload.channel,
        context=payload.context,
        name=payload.name,
        description=payload.description,
    )
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action="template_studio.template.create",
        entity_type="template",
        entity_id=str(template.id),
        details={
            "slug": template.slug,
            "channel": template.channel,
            "context": template.context,
        },
    )
    return template


@router.get("/templates/{template_id}", response_model=TemplateRead)
def get_template(
    template_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("template_studio.templates.read")),
) -> Template:
    return service.get_template(db, tenant.id, template_id)


@router.patch("/templates/{template_id}", response_model=TemplateRead)
def update_template(
    template_id: UUID,
    payload: TemplateUpdate,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_permission("template_studio.templates.manage")),
    if_match: str = Header(),
) -> Template:
    service.hold_template(db, tenant.id, template_id)
    require_seen(db, service.get_template(db, tenant.id, template_id), if_match)
    template = service.update_template(
        db,
        tenant.id,
        template_id,
        name=payload.name,
        description=payload.description,
        is_active=payload.is_active,
    )
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action="template_studio.template.update",
        entity_type="template",
        entity_id=str(template.id),
        details={"slug": template.slug},
    )
    return template


@router.delete(
    "/templates/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
def delete_template(
    template_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_permission("template_studio.templates.manage")),
    if_match: str = Header(),
) -> None:
    service.hold_template(db, tenant.id, template_id)
    template = service.get_template(db, tenant.id, template_id)
    require_seen(db, template, if_match)
    slug, channel = template.slug, template.channel
    # Switching a published template off takes what is in force out of use.
    if service.was_published(db, tenant.id, template_id) and not authorize_party(
        db, tenant=tenant, party=actor, code="template_studio.templates.publish"
    ):
        raise ForbiddenError("This template was published: publishing right needed")
    off = service.delete_template(db, tenant.id, template_id)
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action="template_studio.template.update"
        if off
        else "template_studio.template.delete",
        entity_type="template",
        entity_id=str(template_id),
        details={"slug": slug, "channel": channel, "switched_off": off},
    )


# ── Versions ────────────────────────────────────────────────────────────────


@router.get("/templates/{template_id}/versions", response_model=list[VersionRead])
def list_versions(
    template_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("template_studio.templates.read")),
) -> list[TemplateVersion]:
    return service.list_versions(db, tenant.id, template_id)


@router.post(
    "/templates/{template_id}/versions",
    response_model=VersionRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=_NEW,
)
def create_version(
    template_id: UUID,
    payload: VersionCreate,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_permission("template_studio.templates.manage")),
) -> TemplateVersion:
    version = service.create_version(
        db,
        tenant.id,
        template_id,
        body=payload.body,
        subject=payload.subject,
        author_party_id=actor.id,
        html_body=payload.html_body,
        layout_slug=payload.layout_slug,
    )
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action="template_studio.version.create",
        entity_type="template_version",
        entity_id=str(version.id),
        details={"template_id": str(template_id), "version": version.version},
    )
    return version


@router.patch("/templates/{template_id}/versions/{version}", response_model=VersionRead)
def update_version(
    template_id: UUID,
    version: int,
    payload: VersionUpdate,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_permission("template_studio.templates.manage")),
    if_match: str = Header(),
) -> TemplateVersion:
    service.hold_template(db, tenant.id, template_id)
    require_seen(db, service.get_version(db, tenant.id, template_id, version), if_match)
    # An omitted `html_body` keeps the html part; an explicit null removes it.
    html_args: dict[str, str | None] = (
        {"html_body": payload.html_body}
        if "html_body" in payload.model_fields_set
        else {}
    )
    if "layout_slug" in payload.model_fields_set:
        html_args["layout_slug"] = payload.layout_slug
    revision = service.update_version(
        db,
        tenant.id,
        template_id,
        version,
        body=payload.body,
        subject=payload.subject,
        **html_args,
    )
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action="template_studio.version.update",
        entity_type="template_version",
        entity_id=str(revision.id),
        details={"template_id": str(template_id), "version": version},
    )
    return revision


@router.get(
    "/templates/{template_id}/versions/{version}/comparison",
    response_model=VersionComparison,
)
def compare_version(
    template_id: UUID,
    version: int,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("template_studio.templates.publish")),
) -> VersionComparison:
    """What publishing would change; ``seen`` goes back with the publish."""
    seen, parts = comparison(VERSIONED, db, tenant.id, template_id, version)
    return VersionComparison(seen=seen, parts=parts)


@router.post(
    "/templates/{template_id}/versions/{version}/publish", response_model=VersionRead
)
def publish_version(
    template_id: UUID,
    version: int,
    payload: PublishRequest,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_permission("template_studio.templates.publish")),
) -> TemplateVersion | JSONResponse:
    service.hold_template(db, tenant.id, template_id)  # before anything is read
    now, _ = comparison(VERSIONED, db, tenant.id, template_id, version)
    if payload.seen != now:
        return JSONResponse(
            status_code=409,
            content={"detail": "It changed since it was compared. Look again."},
        )
    try:
        revision = service.publish_version(
            db, tenant.id, template_id, version, actor_party_id=actor.id
        )
    except service.PublishRefusedError as exc:
        # Audit the refusal, then answer without raising so the row commits.
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_party_id=actor.id,
            actor_type="user",
            actor_id=str(actor.id),
            action="template_studio.version.publish_refused",
            entity_type="template_version",
            entity_id=f"{template_id}:{version}",
            details={
                "template_id": str(template_id),
                "version": version,
            },
        )
        return JSONResponse(status_code=409, content={"detail": str(exc)})
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action="template_studio.version.publish",
        entity_type="template_version",
        entity_id=str(revision.id),
        details={
            "template_id": str(template_id),
            "version": version,
            "layout_dependents": service.layout_audit_users(db, tenant.id, template_id),
        },
    )
    return revision


# ── Rendering ───────────────────────────────────────────────────────────────


@router.post("/render/{slug}/{channel}", response_model=RenderResult)
def render_template(
    slug: str,
    channel: str,
    payload: RenderRequest,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    _: Party = Depends(require_permission("template_studio.templates.render")),
) -> RenderResult:
    """Render the PUBLISHED revision of `(slug, channel)`.

    A caller addresses a template by its stable identity and never by version —
    which revision is live is the module's decision. No audit event: rendering
    reads state, and a per-render trail entry would flood the tenant's audit log
    with one row per outbound message.
    """
    rendered = service.render_published_parts(
        db, tenant.id, slug, channel, payload.values
    )
    return RenderResult(
        subject=rendered.subject, body=rendered.text, html=rendered.html
    )
