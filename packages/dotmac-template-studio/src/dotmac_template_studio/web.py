"""Template Studio's facet-relative staff surface (ADR-0006 M1).

Held to the same rules as an assembly feature's `web.py` — thin wrapper (no
query in this file), `render()` for every HTML response, and both declared CSRF
transports for native/htmx mutations, with "re-render at 200, don't redirect"
on a validation or conflict failure. The governance tests that enforce those rules
walk this package too; extending their globs was part of shipping it, because a
module that escaped them would be held to a weaker standard than the assembly it
installs into.

**Templates are PACKAGE DATA.** They live in this package's own `templates/`
directory, not in the assembly's, and reach the shared Jinja environment through
the manifest's `TemplatePackage(namespace="template_studio", ...)`. Render names
therefore begin `template_studio/`; another module cannot shadow them by choosing
the same relative file name.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.display import company_day
from dotmac_kernel.entitlements import is_entitled
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.lists import list_slot
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_versions import (
    ContentField,
    Drawn,
    Extra,
    Heading,
    Version,
    Versioned,
    versions_page,
    versions_router,
)
from dotmac_kernel.web_deps import require_web_permission
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_template_studio import (
    channel_choice,
    delivery_seam,
    layout,
    service,
    template_list,
)
from dotmac_template_studio.preview import build_srcdoc
from dotmac_template_studio.schemas import TemplateRead

router = APIRouter(prefix="/templates", tags=["web"])

_PKG_DIR = Path(__file__).resolve().parent


def template_dir() -> Path:
    """This package's namespaced Jinja root, resolved by package path."""
    return _PKG_DIR / "templates"


def _template_view(value: object) -> TemplateRead:
    """Detach a template render model from the request's ORM session."""

    return TemplateRead.model_validate(value)


list_slot(
    router,
    template_list.CODE,
    name="list",
    path="",
    permission=template_list.LIST.read,
)


async def _read_form(request: Request) -> FormData:
    """Read the form in a dependency so the handler itself can be a plain `def`
    (run in a worker thread) and never block the event loop on database work."""
    return await request.form()


def _context_variables(name: str) -> list[str]:
    """The placeholders an author may use, for the editor's hint list.

    Degrades to an empty list rather than raising: a template whose context was
    un-registered by a later deployment must still be VIEWABLE, so an operator
    can see what is there and delete it. Authoring a new version against it
    still fails loudly in the service, which is where that decision belongs.
    """
    from dotmac_template_studio.contexts import UnknownRenderContextError, get_context

    try:
        return get_context(name).sorted_variables()
    except UnknownRenderContextError:
        return []


# ── Rendering helpers ───────────────────────────────────────────────────────


def _audit(
    db: Session,
    tenant: Tenant,
    party: Party,
    action: str,
    entity_type: str,
    entity_id: str,
    details: dict[str, object],
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=party.id,
        actor_type="user",
        actor_id=str(party.id),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
    )


# ── Send a test to oneself ──────────────────────────────────────────────────

# In-process limiter for "send test to me": at most N per window per actor. It is
# per worker process, so it bounds a runaway click, not a determined actor;
# every attempt is audited either way.
_TEST_SEND_LIMIT = 5
_TEST_SEND_WINDOW_SECONDS = 600.0
_test_send_log: dict[tuple[UUID, UUID], deque[float]] = {}
_test_send_lock = threading.Lock()


def _test_send_allowed(tenant_id: UUID, party_id: UUID) -> bool:
    now = time.monotonic()
    with _test_send_lock:
        recent = _test_send_log.setdefault((tenant_id, party_id), deque())
        while recent and now - recent[0] > _TEST_SEND_WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= _TEST_SEND_LIMIT:
            return False
        recent.append(now)
        return True


def _layout_options(db: Session, tenant: Tenant, template_record: object) -> tuple:
    """Layout slugs a draft of this template may opt in to (email only)."""
    if getattr(template_record, "channel", None) != layout.LAYOUT_TARGET_CHANNEL:
        return ()
    return tuple(
        (value.slug, value.name) for value in service.list_layouts(db, tenant.id)
    )


def _test_send(
    db: Session, tenant: Tenant, party: Party, template_id: UUID, version: int
) -> tuple[str, str]:
    """Send the rendered sample to the ACTING USER's own address, nowhere else.

    There is no recipient field: the address is `party.email` from the
    authenticated party. No form input is read.
    """
    template_record = service.get_template(db, tenant.id, template_id)
    sender = delivery_seam.get_test_sender()
    details: dict[str, object] = {"template_id": str(template_id), "version": version}
    error: str | None = None
    notice: str | None = None
    outcome = "sent"
    if sender is None or not delivery_seam.can_test_send(template_record.channel):
        outcome, error = "unavailable", "Test send is not configured for this channel."
    elif not party.email:
        outcome, error = "no_address", "Your account has no email address."
    elif not _test_send_allowed(tenant.id, party.id):
        outcome, error = "rate_limited", "Too many test sends; try again later."
    else:
        # The product's sender runs inside a savepoint: if it fails at the
        # database level the savepoint is rolled back, the session stays usable
        # and the audit row below is still written.
        message = None
        savepoint = db.begin_nested()
        try:
            rendered = service.render_preview(db, tenant.id, template_id, version)
            message = delivery_seam.OwnAddressTestMessage(
                tenant_id=tenant.id,
                recipient_party_id=party.id,
                recipient_email=party.email,
                channel=template_record.channel,
                template_slug=template_record.slug,
                template_version=version,
                subject=rendered.subject,
                text=rendered.text,
                html=rendered.html,
            )
            sender(db, message)
            savepoint.commit()
        except BadRequestError as exc:
            savepoint.rollback()
            outcome, error = "refused", str(exc)
        except Exception:  # the product's delivery owner failed; no detail leaks
            savepoint.rollback()
            outcome, error = "failed", "The test message could not be sent."
        else:
            notice = "A test message was sent to your own address."
    details["outcome"] = outcome
    _audit(
        db,
        tenant,
        party,
        "template_studio.version.test_send",
        "template_version",
        f"{template_id}:{version}",
        details,
    )
    return notice or "", error or ""


# ── Archive / reactivate ────────────────────────────────────────────────────


@router.post("/{template_id}/status", response_model=None, name="set_status")
def template_set_status(
    request: Request,
    template_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission("template_studio.templates.manage")),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse:
    """Deactivate (archive) or reactivate. Content and versions are kept; an
    inactive template simply stops rendering."""
    form_data = request_form
    active = str(form_data.get("active", "")) == "1"
    try:
        template = service.update_template(db, tenant.id, template_id, is_active=active)
    except ConflictError as exc:
        return versions_page(
            VERSIONED, request, db, tenant.id, template_id, error=str(exc)
        )
    _audit(
        db,
        tenant,
        party,
        "template_studio.template.update",
        "template",
        str(template.id),
        {"slug": template.slug, "is_active": active},
    )
    return versions_page(
        VERSIONED,
        request,
        db,
        tenant.id,
        template_id,
        notice="Template reactivated." if active else "Template deactivated.",
    )


# ── Versions: drawn by the kernel's word; this module says what they are ────


def _heading(db: Session, tenant_id: UUID, template_id: UUID) -> Heading:
    template = service.get_template(db, tenant_id, template_id)
    variables = _context_variables(template.context)
    facts = [
        ("Slug", template.slug),
        ("Channel", template.channel),
        ("Context", template.context),
        ("Created", company_day(db, tenant_id, template.created_at).isoformat()),
    ]
    if variables:
        facts.append(("Variables", "{" + "}, {".join(variables) + "}"))
    return Heading(
        template.name,
        facts=tuple(facts),
        badges=(
            *(() if template.is_active else (("inactive", "neutral"),)),
            *(
                ()
                if template.channel in channel_choice.offered(db, tenant_id)
                else (("no connection", "warning"),)
            ),
        ),
        buttons=(
            (
                "Deactivate" if template.is_active else "Reactivate",
                "set_status",
                {"active": "0" if template.is_active else "1"},
            ),
        ),
        alert=""
        if variables
        else f"The {template.context} context is not registered in this deployment.",
    )


def _layout_choices(
    db: Session, tenant_id: UUID, template_id: UUID
) -> tuple[tuple[str, str], ...]:
    """Layout slugs a draft of this template may opt in to (email only)."""
    template = service.get_template(db, tenant_id, template_id)
    if template.channel != layout.LAYOUT_TARGET_CHANNEL:
        return ()
    return tuple(
        (value.slug, f"{value.name} ({value.slug})")
        for value in service.list_layouts(db, tenant_id)
    )


def _versions(db: Session, tenant_id: UUID, template_id: UUID) -> list[Version]:
    template = service.get_template(db, tenant_id, template_id)
    return [
        Version(
            item.version,
            {
                "subject": item.subject or "",
                "body": item.body,
                "html_body": item.html_body or "",
                "layout_slug": item.layout_slug or "",
            },
            published=item.published_at is not None,
            current=template.published_version == item.version,
            saved_at=item.created_at,
            shown=(
                ("Subject", item.subject or ""),
                ("Content", item.body),
                ("Variables", ", ".join(item.variables or ())),
            ),
        )
        for item in service.list_versions(db, tenant_id, template_id)
    ]


def _save(
    db: Session,
    tenant_id: UUID,
    template_id: UUID,
    number: int | None,
    values: Mapping[str, str],
    person: UUID,
) -> tuple[int, str]:
    if not values["body"]:
        raise BadRequestError("A version needs a body.")
    if number is None:
        # a new version is new use: it asks the licence, as the API does
        if not is_entitled(
            db, tenant_id=tenant_id, capability_code="template_studio.use"
        ).allowed:
            raise BadRequestError("The licence doesn't cover new versions.")
        saved = service.create_version(
            db,
            tenant_id,
            template_id,
            body=values["body"],
            subject=values["subject"] or None,
            author_party_id=person,
            html_body=values["html_body"] or None,
            layout_slug=values["layout_slug"] or None,
        )
    else:
        # Same validation and sanitizer path as the API PATCH. An empty html
        # field removes the html part; an empty subject clears the subject.
        saved = service.update_version(
            db,
            tenant_id,
            template_id,
            number,
            body=values["body"],
            subject=values["subject"],
            html_body=values["html_body"] or None,
            layout_slug=values["layout_slug"] or None,
        )
    return saved.version, str(saved.id)


def _publish(
    db: Session, tenant_id: UUID, template_id: UUID, number: int, person: UUID
) -> tuple[str, dict[str, object]]:
    revision = service.publish_version(
        db, tenant_id, template_id, number, actor_party_id=person
    )
    used = service.layout_audit_users(db, tenant_id, template_id)
    return str(revision.id), {"layout_dependents": used}


def _restore(
    db: Session, tenant_id: UUID, template_id: UUID, number: int, person: UUID
) -> tuple[str, dict[str, object]]:
    revision, previous = service.restore_version(db, tenant_id, template_id, number)
    used = service.layout_audit_users(db, tenant_id, template_id)
    return str(revision.id), {
        "previous_version": previous,
        "layout_dependents": used,
    }


def _draw(
    db: Session, tenant_id: UUID, template_id: UUID, values: Mapping[str, str]
) -> Drawn:
    rendered = service.render_values(
        db,
        tenant_id,
        template_id,
        body=values["body"],
        subject=values["subject"] or None,
        html_body=values["html_body"] or None,
        layout_slug=values["layout_slug"] or None,
    )
    parts = [("Subject", rendered.subject)] if rendered.subject else []
    parts.append(("Text preview", rendered.text))
    return Drawn(
        parts=tuple(parts),
        # Passed as an ordinary string: the frame attribute-escapes it.
        html=build_srcdoc(rendered.html) if rendered.html else "",
    )


def _can_test_send(db: Session, tenant_id: UUID, template_id: UUID) -> bool:
    template = service.get_template(db, tenant_id, template_id)
    return delivery_seam.can_test_send(template.channel)


VERSIONED = Versioned(
    code="template_studio.version",
    entity="template_version",
    key="template_id",
    nav="templates",
    back=("list", "Templates"),
    read="template_studio.templates.read",
    change="template_studio.templates.manage",
    publish="template_studio.templates.publish",
    fields=(
        ContentField("subject", "Subject"),
        ContentField("body", "Text part", long=True),
        ContentField("html_body", "HTML part", long=True),
        ContentField("layout_slug", "Email layout", choices=_layout_choices),
    ),
    heading=_heading,
    versions=_versions,
    save=_save,
    publish_it=_publish,
    go_back=_restore,
    hold=service.hold_template,
    draw=_draw,
    noted=(service.PublishRefusedError,),
    extras=(
        Extra(
            "test-send",
            "Send test to me",
            "test_send_version",
            _can_test_send,
            _test_send,
        ),
    ),
)

# Last: "/{template_id}" must not take "/create" from the routes above.
router.include_router(versions_router(VERSIONED))
