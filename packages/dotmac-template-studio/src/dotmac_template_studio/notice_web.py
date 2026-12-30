"""Notice screens: the administrator's rule per type, and a person's choices."""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import BadRequestError, NotFoundError
from dotmac_kernel.lists import list_slot
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_template_studio import blocked, notice_service, service
from dotmac_template_studio.lists import ALL_LIST
from dotmac_template_studio.mine import own_router
from dotmac_template_studio.notices import (
    BUILT_IN_CHANNELS,
    CHANNEL_POINT,
    CONTACTS,
    NOTICE_POINT,
    NoticeChannel,
    NoticeType,
    choosable,
    group_choices,
    register_notice_contexts,
    with_declared,
)

router = APIRouter(prefix="/notices", tags=["web"])

# Before "/{code}", which would otherwise take their paths.
list_slot(
    router,
    ALL_LIST.code,
    name=ALL_LIST.route,
    path="/messages",
    permission=ALL_LIST.read,
)
list_slot(
    router,
    blocked.CODE,
    name=blocked.LIST.route,
    path="/blocked-addresses",
    permission=blocked.READ,
)
router.include_router(own_router())

_MANAGE = "template_studio.notices.manage"
_PREFER = "template_studio.notices.preferences"
_LIST = "template_studio/admin/template_studio/notices.html"
_RULE = "template_studio/admin/template_studio/notice.html"
_PREFERENCES = "template_studio/admin/template_studio/notice_preferences.html"


def _entries(request: Request, point: str) -> tuple[object, ...]:
    registry = getattr(request.app.state, "module_registry", None)
    if registry is None:
        return ()
    inventory = getattr(request.app.state, "module_inventory", ())
    disabled = frozenset(e.code for e in inventory if not e.enabled)
    return registry.contributions.entries(point, disabled)


def declared_notices(request: Request) -> dict[str, NoticeType]:
    """The installed notice types; their render contexts are registered so that
    templates can be written for them."""
    found = tuple(
        e for e in _entries(request, NOTICE_POINT) if isinstance(e, NoticeType)
    )
    register_notice_contexts(found)
    return {n.code: n for n in found}


def _channels(request: Request) -> dict[str, NoticeChannel]:
    found = {
        e.code: e
        for e in _entries(request, CHANNEL_POINT)
        if isinstance(e, NoticeChannel)
    }
    return with_declared((found or {c.code: c for c in BUILT_IN_CHANNELS}).values())


def _notice(request: Request, code: str) -> NoticeType:
    notice = declared_notices(request).get(code)
    if notice is None:
        raise NotFoundError("notice type not found")
    return notice


async def _read_form(request: Request) -> FormData:
    return await request.form()


@router.get("", name="notices")
def notices_index(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(_MANAGE)),
) -> HTMLResponse:
    rows = tuple(
        (notice, notice_service.get_rule(db, tenant.id, notice))
        for notice in declared_notices(request).values()
    )
    return render(
        request,
        _LIST,
        {"active_nav": "notices", "notices": rows},
    )


def _preference_rows(
    request: Request, db: Session, tenant: Tenant, party: Party
) -> list[dict[str, object]]:
    return notice_service.preference_rows(
        db, tenant.id, party.id, declared_notices(request), _channels(request)
    )


def _preferences_page(
    request: Request, db: Session, tenant: Tenant, party: Party, *, notice: str = ""
) -> HTMLResponse:
    return render(
        request,
        _PREFERENCES,
        {
            "active_nav": "notices",
            "rows": _preference_rows(request, db, tenant, party),
            "saved": notice,
        },
    )


@router.get("/preferences", name="preferences")
def preferences_form(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(_PREFER)),
) -> HTMLResponse:
    return _preferences_page(request, db, tenant, party)


@router.post("/preferences", response_model=None, name="save_preferences")
def preferences_save(
    request: Request,
    form: FormData = Depends(_read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(_PREFER)),
) -> HTMLResponse:
    offered = [
        (str(r["code"]), str(r["channel"]))
        for r in _preference_rows(request, db, tenant, party)
    ]
    wanted = {(c, ch) for c, ch in offered if f"on__{c}__{ch}" in form}
    notice_service.set_preferences(
        db, tenant.id, party.id, offered=offered, wanted=wanted
    )
    return _preferences_page(request, db, tenant, party, notice="Saved")


def _rule_page(
    request: Request,
    db: Session,
    tenant: Tenant,
    notice: NoticeType,
    *,
    error: str | None = None,
    saved: str | None = None,
) -> HTMLResponse:
    templates = service.list_templates(db, tenant.id)
    rule = notice_service.get_rule(db, tenant.id, notice)
    channels = tuple(
        {
            "code": code,
            "label": channel.label,
            "on": code in rule.channels,
            "slug": rule.channels.get(code, notice.default_template_slug),
            "options": sorted(
                {
                    notice.default_template_slug,
                    *(
                        t.slug
                        for t in templates
                        if t.channel == code and t.context == notice.code
                    ),
                }
            ),
        }
        for code, channel in sorted(
            choosable(db, tenant.id, _channels(request), rule.channels).items()
        )
    )
    return render(
        request,
        _RULE,
        {
            "active_nav": "notices",
            "notice": notice,
            "rule": rule,
            "channels": channels,
            "roles": notice_service.role_choices(db, tenant.id),
            "groups": group_choices(db, tenant.id),
            "messages": notice_service.recent_messages(db, tenant.id, notice.code),
            "error": error,
            "saved": saved,
        },
    )


@router.get("/{code}", name="notice")
def notice_form(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(_MANAGE)),
) -> HTMLResponse:
    return _rule_page(request, db, tenant, _notice(request, code))


@router.post("/{code}", response_model=None, name="save_notice")
def notice_save(
    request: Request,
    code: str,
    form: FormData = Depends(_read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(_MANAGE)),
) -> HTMLResponse:
    notice = _notice(request, code)
    held = notice_service.get_rule(db, tenant.id, notice).channels
    channels = choosable(db, tenant.id, _channels(request), held)
    roles = notice_service.role_choices(db, tenant.id)
    rule = notice_service.Rule(
        enabled="enabled" in form,
        channels={
            c: str(form.get(f"template__{c}") or notice.default_template_slug)
            for c in channels
            if f"channel__{c}" in form
        },
        audiences=tuple(
            a for a in (*notice.audiences, CONTACTS) if f"audience__{a}" in form
        ),
        roles=tuple(r for r in roles if f"role__{r}" in form),
        quiet_start=str(form.get("quiet_start") or "") or None,
        quiet_end=str(form.get("quiet_end") or "") or None,
        may_opt_out="may_opt_out" in form,
        groups=tuple(
            value
            for value, _ in group_choices(db, tenant.id)
            if f"group__{value}" in form
        ),
    )
    hours = str(form.get("stale_after_hours") or "").strip()
    if hours and not hours.isdigit():
        return _rule_page(
            request, db, tenant, notice, error="The age limit is a number of hours"
        )
    rule = replace(rule, stale_after_hours=int(hours) if hours else None)
    try:
        notice_service.save_rule(
            db,
            tenant.id,
            notice,
            rule,
            channels=channels,
            actor_party_id=party.id,
        )
    except BadRequestError as exc:
        return _rule_page(request, db, tenant, notice, error=str(exc))
    return _rule_page(request, db, tenant, notice, saved="Saved")
