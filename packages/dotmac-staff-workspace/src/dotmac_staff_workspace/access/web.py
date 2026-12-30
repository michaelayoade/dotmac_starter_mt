"""Access administration's facet-relative `staff` surface (module contract 2).

Held to the same rules as every packaged surface: thin wrappers (queries live in
`service`), `render()` for HTML, both CSRF transports in the templates, and
"re-render at 200" on a validation or conflict failure. Routes never name a
prefix; sibling links are built with `surface_path`/`surface_url`.

Templates are package data under the `access_admin` namespace.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from dotmac_kernel import (
    role_pack,
    sessions,
    staff_sign_in,
)
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.lists import list_slot
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.role_rights import RoleRightsRefusal
from dotmac_kernel.templating import render, titled
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_staff_workspace.access import (
    access_lists,
    left_super_list,
    own_code,
    role_rights_list,
    service,
    users_list,
    without_staff_list,
)
from dotmac_staff_workspace.access.outside_pages import names
from dotmac_staff_workspace.forms import read_form
from dotmac_staff_workspace.packs import standard_pack
from dotmac_staff_workspace.staff_feed import differences

router = APIRouter(prefix="/access", tags=["web"])
list_slot(
    router,
    users_list.USERS,
    name=users_list.USERS_ROUTE,
    path=users_list.USERS_PATH,
    permission=users_list.READ,
)
list_slot(
    router,
    users_list.HELD,
    name=users_list.HELD_ROUTE,
    path=users_list.HELD_PATH,
    permission=users_list.READ,
)
# Before "/{party_id}", which would otherwise take its path.
list_slot(
    router,
    role_rights_list.LIST,
    name=role_rights_list.ROUTE,
    path=role_rights_list.PATH,
    permission=role_rights_list.READ,
)
list_slot(
    router,
    without_staff_list.LIST,
    name=without_staff_list.ROUTE,
    path=without_staff_list.PATH,
    permission=without_staff_list.READ,
)

list_slot(
    router,
    left_super_list.LIST,
    name=left_super_list.ROUTE,
    path=left_super_list.PATH,
    permission=left_super_list.READ,
)

list_slot(
    router,
    differences.LIST,
    name=differences.ROUTE,
    path=differences.PATH,
    permission=differences.READ,
)

for _list, _route, _path in (
    (access_lists.KEYS_LIST, access_lists.KEYS_ROUTE, access_lists.KEYS_PATH),
    (access_lists.PORTAL_LIST, access_lists.PORTAL_ROUTE, access_lists.PORTAL_PATH),
    (access_lists.STEP_LIST, access_lists.STEP_ROUTE, access_lists.STEP_PATH),
):
    list_slot(router, _list.code, name=_route, path=_path, permission=_list.read)

_NS = "access_admin/admin/access_admin/"
_PKG_DIR = Path(__file__).resolve().parent


def template_dir() -> Path:
    return _PKG_DIR / "templates"


def _redirect(request: Request, local: str, **params: object) -> RedirectResponse:
    target = surface_path(request, local, **params)
    response = RedirectResponse(url=target, status_code=303)
    return response


def _detail_response(
    request: Request, db: Session, tenant: Tenant, party_id: UUID
) -> HTMLResponse:
    user = service.get_user(db, tenant, party_id)
    named = names(db, tenant.id)
    return render(
        request,
        _NS + "detail.html",
        {
            "active_nav": "access",
            **titled(request, user.display_name),
            "user": user,
            "outside_links": [
                (link.id, named.get(link.provider_binding, "A connection that is off"))
                for link in staff_sign_in.links(db, tenant.id, party_id=party_id)
            ],
        },
    )


@router.get("/roles", name="roles")
def roles_index(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission("access_admin.roles.read")),
) -> HTMLResponse:
    return _roles_response(request, db, tenant)


def _roles_response(
    request: Request,
    db: Session,
    tenant: Tenant,
    *,
    error: str | None = None,
    form: dict[str, str] | None = None,
    retiring: tuple[str, str, list[str]] | None = None,
) -> HTMLResponse:
    return render(
        request,
        _NS + "roles.html",
        {
            "retiring": retiring,
            "active_nav": "access",
            "page_title": "Roles",
            "roles": service.list_roles(db, tenant),
            "limits": sessions.role_limits(db, tenant.id),
            "error": error,
            "form": form or {},
        },
    )


def _offered(
    shown: role_pack.Preview, ticked: list[str]
) -> tuple[dict[str, set[str]], list[str]]:
    """The ``role:right`` ticks the page offered, and the words it did not."""
    offered = {f"{r.slug}:{code}" for r in shown.roles for code in r.unwanted}
    taken: dict[str, set[str]] = {}
    for word in ticked:
        if word in offered:
            slug, _, code = word.partition(":")
            taken.setdefault(slug, set()).add(code)
    return taken, sorted(set(ticked) - offered)


def _pack_response(
    request: Request,
    db: Session,
    tenant: Tenant,
    accept: list[str],
    take: list[str],
    leave: list[str],
    *,
    error: str | None = None,
) -> HTMLResponse:
    """What applying the rights pack would do, with the proposals chosen."""
    pack = standard_pack()
    shown = None
    try:
        # first without the ticks: it says which may be ticked, and it is what
        # stays on the page when a tick is refused
        shown = role_pack.preview(db, tenant.id, pack, accept=accept, leave=leave)
        taken, refused = _offered(shown, take)
        if refused:
            take = []
            error = error or f"Not offered: {', '.join(refused)}"
        else:
            shown = role_pack.preview(
                db, tenant.id, pack, accept=accept, take=taken, leave=leave
            )
    except (role_pack.RolePackError, RoleRightsRefusal) as exc:
        error = error or str(exc)
        take = []
    catalogue = active_permissions()
    named = {code for code, _ in shown.waiting} if shown else set()
    if shown:
        named |= {code for role in shown.roles for code in role.gains}
        named |= {code for role in shown.roles for code in role.unwanted}
        named |= {code for role in shown.roles for code in role.loses}
        named |= {*shown.unnamed, *shown.left}
    named |= set(pack.nobody)
    return render(
        request,
        _NS + "role_pack.html",
        {
            "active_nav": "access",
            **titled(request, "Rights pack"),
            "shown": shown,
            "accept": set(accept),
            "take": set(take),
            # what the pack leaves to nobody: only a Super administrator has it
            "super_only": sorted(c for c in pack.nobody if catalogue.is_declared(c)),
            "words": {
                code: catalogue.require(code).description or code
                for code in named
                if catalogue.is_declared(code)
            },
            "role_names": {role.slug: role.name for role in pack.roles},
            "error": error,
        },
    )


@router.get("/role-pack", name="role_pack")
def role_pack_index(
    request: Request,
    accept: list[str] = Query(default=[]),
    take: list[str] = Query(default=[]),
    leave: list[str] = Query(default=[]),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission("access_admin.roles.read")),
) -> HTMLResponse:
    return _pack_response(request, db, tenant, accept, take, leave)


@router.post("/role-pack", response_model=None, name="role_pack_apply")
def role_pack_apply(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_permission("access_admin.roles.manage")),
    request_form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    """Applies exactly what was shown (the seal); ``apply`` asks for both
    administering rights again. It gives rights, so it asks the own code."""
    accept = [str(code) for code in request_form.getlist("accept")]
    take = [str(word) for word in request_form.getlist("take")]
    leave = [str(code) for code in request_form.getlist("leave")]
    try:
        pack = standard_pack()
        seen = role_pack.preview(db, tenant.id, pack, accept=accept, leave=leave)
        taken, refused = _offered(seen, take)
        if refused:
            raise role_pack.RolePackError(f"Not offered: {', '.join(refused)}")
        code = str(request_form.get("own_code", ""))
        if refused_code := own_code.refusal(tenant.id, actor.id, code):
            raise role_pack.RolePackError(refused_code)
        role_pack.apply(
            db,
            tenant_id=tenant.id,
            actor_party_id=actor.id,
            pack=pack,
            seal=str(request_form.get("seal", "")),
            accept=accept,
            take=taken,
            leave=leave,
        )
    except (role_pack.RolePackError, RoleRightsRefusal) as exc:
        return _pack_response(request, db, tenant, accept, take, leave, error=str(exc))
    return _redirect(request, "role_rights")


@router.post("/roles/retire", response_model=None, name="role_retire")
def role_retire_submit(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_permission("access_admin.roles.manage")),
    request_form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    """First shows who has the role; a second, confirmed post retires it."""
    try:
        role_id = UUID(str(request_form.get("role_id", "")))
        retired = str(request_form.get("to", "")) == "retired"
        if retired and str(request_form.get("sure", "")) != "1":
            holders = service.role_holders(db, tenant, role_id)
            return _roles_response(
                request,
                db,
                tenant,
                retiring=(
                    str(role_id),
                    str(request_form.get("slug", ""))[:63],
                    holders,
                ),
            )
        # holders keep a retired role's rights; using it again lets it be given
        if not retired:
            code = str(request_form.get("own_code", ""))
            if refused_code := own_code.refusal(tenant.id, actor.id, code):
                return _roles_response(request, db, tenant, error=refused_code)
        service.set_retired(db, tenant, actor, role_id=role_id, retired=retired)
    except ValueError:
        return _roles_response(request, db, tenant, error="Choose a role")
    except (ConflictError, NotFoundError) as exc:
        return _roles_response(request, db, tenant, error=str(exc))
    return _redirect(request, "roles")


@router.post("/roles", response_model=None, name="role_create")
def role_create_submit(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_permission("access_admin.roles.manage")),
    request_form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    form_data = request_form
    raw = {
        "slug": str(form_data.get("slug", "")).strip(),
        "name": str(form_data.get("name", "")).strip(),
    }
    error: str | None = None
    try:
        from dotmac_staff_workspace.access.schemas import RoleCreate

        payload = RoleCreate(**raw)
        code = str(form_data.get("own_code", ""))
        if refused_code := own_code.refusal(tenant.id, actor.id, code):
            return _roles_response(request, db, tenant, error=refused_code, form=raw)
        service.create_role(db, tenant, actor, slug=payload.slug, name=payload.name)
    except (BadRequestError, ConflictError) as exc:
        error = str(exc)
    except ValueError:
        error = "Slug (lowercase letters, digits, hyphens) and name are required"
    if error is None:
        return _redirect(request, "roles")
    return _roles_response(request, db, tenant, error=error, form=raw)


@router.post("/roles/limits", response_model=None, name="role_limits")
def role_limits_submit(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_permission("access_admin.roles.manage")),
    request_form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    slug = str(request_form.get("slug", ""))
    try:
        idle = str(request_form.get("idle_minutes", "")).strip()
        longest = str(request_form.get("longest_minutes", "")).strip()
        service.set_session_limits(
            db,
            tenant,
            actor,
            slug=slug,
            idle_minutes=int(idle) if idle else None,
            longest_minutes=int(longest) if longest else None,
        )
    except (ValueError, NotFoundError) as exc:
        return _roles_response(request, db, tenant, error=str(exc))
    return _redirect(request, "roles")


@router.get("/{party_id}", name="detail")
def user_detail(
    request: Request,
    party_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission("access_admin.users.read")),
) -> HTMLResponse:
    return _detail_response(request, db, tenant, party_id)
