"""The pages of a link to one record (`access_links`), for an app to compose:
``access_link_module()``. One set for every purpose. No account, no sign-in: a
visit is a cookie for these paths only, read on every request."""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any, Final

import jinja2
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_kernel import access_links
from dotmac_kernel.config import settings
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.middleware.rate_limit import trusted_client_address
from dotmac_kernel.models import Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import register_specs
from dotmac_kernel.web_deps import is_secure_request
from dotmac_kernel.web_surfaces import LocalizedText

_BROWSER: Final = "dm_link_browser"
_VISIT: Final = "dm_link_visit"
_HEADERS: Final = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}
_TITLE: Final = "Link"
# one of each, so an unknown, ended and withdrawn link read the same
_GONE: Final = "This link is no longer open."
_ON_ITS_WAY: Final = "If this link still works, a code is on its way."
_NOT_RIGHT: Final = "That is not right. You can ask for a new code from the link."

_TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).resolve().parent / "templates"),
    autoescape=True,
)

# registered here, so only an app that composes the pages has the settings
register_specs(list(access_links.SETTINGS))

router = APIRouter(
    prefix=access_links.PATH,
    include_in_schema=False,
    dependencies=[Depends(require_csrf)],
)


async def _form(request: Request) -> FormData:
    return await request.form()


def _page(request: Request, state: str, **values: Any) -> HTMLResponse:
    values.setdefault("title", _TITLE)
    text = _TEMPLATES.get_template("access_link/page.html").render(
        state=state,
        csrf_token=getattr(request.state, "csrf_token", ""),
        **values,
    )
    return HTMLResponse(text, headers=_HEADERS)


def _cookie(request: Request, response: Response, name: str, value: str) -> None:
    response.set_cookie(
        name,
        value,
        httponly=True,
        secure=is_secure_request(request) or settings.is_production,
        samesite="strict",
        path=access_links.PATH,
    )


def _opened(
    request: Request, opened: access_links.Opened, *, token: str, message: str = ""
) -> HTMLResponse:
    purpose = opened.purpose
    return _page(
        request,
        "opened",
        title=purpose.title.default,
        message=opened.closed or message,
        labels=access_links.labels_of(purpose),
        values=opened.values,
        documents=[
            (name, words.default)
            for name, (words, _) in (purpose.documents or {}).items()
        ],
        act=None if opened.over or opened.closed else purpose.act,
        other=None if opened.over or opened.closed else purpose.other,
        note=opened.note,
        choices=opened.choices or {},
        token=token,
    )


@router.get("", response_model=None)
def ask(request: Request) -> Response:
    """Opening sends nothing: a mail scanner stops here."""
    return _page(request, "send")


@router.post("/send", response_model=None)
def send(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    token = str(form.get("token", ""))[:100]
    browser = request.cookies.get(_BROWSER) or secrets.token_urlsafe(32)
    access_links.send_code(
        db,
        tenant_id=tenant.id,
        token=token,
        browser=browser,
        client=trusted_client_address(request),
    )
    asked = access_links.fact_words(db, tenant.id, token)
    db.commit()
    response = _page(
        request, "code", token=token, message=_ON_ITS_WAY, fact_label=asked
    )
    _cookie(request, response, _BROWSER, browser)
    return response


@router.post("/code", response_model=None)
def code(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    token = str(form.get("token", ""))[:100]
    visit = access_links.take_code(
        db,
        tenant_id=tenant.id,
        token=token,
        browser=request.cookies.get(_BROWSER, ""),
        code=str(form.get("code", ""))[:16],
        fact=str(form.get("fact", ""))[:80],
        client=trusted_client_address(request),
    )
    asked = access_links.fact_words(db, tenant.id, token) if visit is None else ""
    db.commit()  # a wrong try is counted
    if visit is None:
        return _page(request, "code", token=token, message=_NOT_RIGHT, fact_label=asked)
    response = RedirectResponse(f"{access_links.PATH}/open", 303)
    _cookie(request, response, _VISIT, visit)
    return response


@router.get("/open", response_model=None)
def opened(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    found = access_links.open_link(
        db,
        tenant_id=tenant.id,
        value=request.cookies.get(_VISIT, ""),
        visit=True,
        client=trusted_client_address(request),
    )
    db.commit()
    if found is None:
        return _page(request, "told", message=_GONE)
    return _opened(request, found, token="")


@router.get("/show", response_model=None)
def ask_to_show(request: Request) -> Response:
    return _page(request, "show")


@router.post("/show", response_model=None)
def show(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    token = str(form.get("token", ""))[:100]
    found = access_links.open_link(
        db,
        tenant_id=tenant.id,
        value=token,
        visit=False,
        client=trusted_client_address(request),
    )
    db.commit()
    if found is None:
        return _page(request, "told", message=_GONE)
    return _opened(request, found, token=token)


@router.post("/act", response_model=None)
def act(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    """With the link's value in the form for a purpose without a code, else
    with the visit's cookie."""
    token = str(form.get("token", ""))[:100]
    client = trusted_client_address(request)
    value, visit = (token, False) if token else (request.cookies.get(_VISIT, ""), True)
    given = {name: str(said) for name, said in form.items()}
    try:
        done = access_links.act_on(
            db,
            tenant_id=tenant.id,
            value=value,
            visit=visit,
            given=given,
            client=client,
        )
    except access_links.LinkRefused as refused:
        db.rollback()
        # opened again, and said in its history, only where the purpose has
        # words for a choice that changed
        peek = (
            access_links._opened(db, tenant.id, value, visit=True, client=client)
            if visit
            else None
        )
        if peek is not None and getattr(peek[1].purpose.act, "changed", None):
            found = access_links.open_link(
                db, tenant_id=tenant.id, value=value, visit=True, client=client
            )
            db.commit()
            if found is not None:
                return _opened(request, found, token="", message=refused.words.default)
        return _page(request, "told", message=refused.words.default)
    db.commit()
    if done is None:
        return _page(request, "told", message=_GONE)
    _, result = done
    # a link to press, never a redirect: browsers hold a redirect after a form to
    # the page's ``form-action``, and that stays our own address
    if result.go_to.startswith("https://"):
        return _page(
            request, "told", message=result.message.default, go_to=result.go_to
        )
    if result.again and token:
        found = access_links.open_link(
            db, tenant_id=tenant.id, value=token, visit=False, client=client
        )
        db.commit()
        if found is not None:
            return _opened(request, found, token=token, message=result.message.default)
    return _page(request, "told", message=result.message.default)


@router.get("/file/{name}", response_model=None)
def file(
    request: Request,
    name: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    content = access_links.document(
        db,
        tenant_id=tenant.id,
        visit=request.cookies.get(_VISIT, ""),
        name=name,
        client=trusted_client_address(request),
    )
    db.commit()
    if content is None:
        return _page(request, "told", message=_GONE)
    return Response(
        content[0],
        media_type=content[1],
        headers={**_HEADERS, "Content-Disposition": "attachment"},
    )


def _open(method: str, path: str, tries: int) -> OpenPage:
    why = "A link to one record for somebody without an account"
    at = f"{access_links.PATH}{path}"
    if method == "GET":
        return OpenPage(method, at, why, per_address=(tries, 900))
    return OpenPage(
        method,
        at,
        why,
        per_address=(tries, 900),
        per_visitor=(tries, 900),
        max_bytes=8192,
        form="csrf",
    )


def access_link_module() -> ModuleManifest:
    manage = "access_link.manage"
    title = LocalizedText("access_link.settings", "Links without an account")
    limits = LocalizedText("access_link.limits", "Limits")
    return ModuleManifest(
        code="access_link",
        version="0.1.0",
        command_grounds=(access_links.GROUND_PROOF,),
        permissions=(
            PermissionSpec(
                code=manage,
                description="Set the limits of links without an account.",
                default_roles=("admin",),
            ),
        ),
        words=(title, limits),
        api_routers=(router,),
        open_pages=(
            _open("GET", "", 120),
            _open("POST", "/send", 30),
            _open("POST", "/code", 60),
            _open("GET", "/open", 120),
            _open("GET", "/show", 120),
            _open("POST", "/show", 60),
            _open("POST", "/act", 30),
            _open("GET", "/file/{name}", 60),
        ),
        settings_groups=(SettingsGroup("access_link", title, order=95),),
        settings_pages=(
            SettingsPageSpec(
                code="access_link",
                title=title,
                group="access_link",
                fields=tuple(
                    SettingsField("auth", spec.key, "number", section="limits")
                    for spec in access_links.SETTINGS
                ),
                sections=(SettingsSection("limits", limits),),
                read=manage,
                manage=manage,
            ),
        ),
    )


__all__ = ["access_link_module", "router"]
