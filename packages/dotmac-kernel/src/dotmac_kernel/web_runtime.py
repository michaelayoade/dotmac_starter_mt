"""Internal runtime for the typed browser-surface contract.

Declarations live in :mod:`dotmac_kernel.web_surfaces`; this module is the
single adapter that turns them into FastAPI routes and request-scoped template
state.  It deliberately does not own authentication or authorization policy:
the assembly supplies authentication providers, manifests declare permissions
and capabilities, and the existing kernel decision seams evaluate both.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import copy
from typing import Any, Literal, Protocol, cast

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from fastapi.params import Depends as DependencyDeclaration
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.entitlements import is_entitled
from dotmac_kernel.facet_principal import (
    FacetPrincipal,
    FacetPrincipalError,
    record_facet_principal,
    require_facet_principal,
)
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.models import Party
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.signed_in import SignedInPerson, person_source
from dotmac_kernel.web_surfaces import (
    _BROWSER_DOCUMENT_CONTEXT,
    SETTINGS_PAGE_READS,
    AuthenticationProfileBinding,
    BrowserSecurityPlane,
    RegisteredWebSurface,
    ResolvedWebNavItem,
    ResolvedWebPage,
    SurfaceContext,
    WebFacetMount,
    WebSurfaceRegistry,
    _ResolvedBrowserDocumentPolicy,
    qualified_route_name,
    surface_router_routes,
)


class _RequestScopedDepends(Protocol):
    """The public 0.140 API used only behind the document runtime-pair gate.

    The Kernel's baseline lock has 0.115 annotations without ``scope``. Keep
    that broader baseline type-checkable without weakening other Depends calls.
    """

    def __call__(
        self, dependency: Callable[..., object], *, scope: Literal["request"]
    ) -> DependencyDeclaration: ...


def _expand_any(request: Request, codes: tuple[str, ...]) -> list[str]:
    """The permission codes an any-of entry names, with ``SETTINGS_PAGE_READS``
    replaced by the read permission of each declared settings page."""
    out: list[str] = []
    registry = getattr(request.app.state, "settings_page_registry", None)
    for code in codes:
        if code == SETTINGS_PAGE_READS:
            if registry is not None:
                out.extend(p.read for p in registry.pages() if p.read)
        else:
            out.append(code)
    return out


def _resolved_navigation(
    request: Request,
    *,
    registry: WebSurfaceRegistry,
    facet: WebFacetMount,
    party: Party | SignedInPerson | None = None,
    db: Session | None = None,
) -> tuple[ResolvedWebNavItem, ...]:
    tenant = getattr(request.state, "tenant", None)
    result: list[ResolvedWebNavItem] = []
    for surface in registry.surfaces:
        if surface.contribution.facet != facet.code:
            continue
        for item in surface.navigation:
            # An app's own person carries the rights; only a kernel person's
            # are read from the database.
            unread = db is None and not isinstance(party, SignedInPerson)
            session = cast(Session, db)
            if item.required_permissions:
                if party is None or unread or tenant is None:
                    continue
                if not all(
                    authorize_party(session, tenant=tenant, party=party, code=code)
                    for code in item.required_permissions
                ):
                    continue
            if item.required_any_permissions:
                if party is None or unread or tenant is None:
                    continue
                codes = _expand_any(request, item.required_any_permissions)
                if not any(
                    authorize_party(session, tenant=tenant, party=party, code=code)
                    for code in codes
                ):
                    continue
            if item.required_capabilities:
                if db is None or tenant is None:
                    continue
                if not all(
                    is_entitled(db, tenant_id=tenant.id, capability_code=code).allowed
                    for code in item.required_capabilities
                ):
                    continue
            if item.shown_when is not None:
                if db is None or tenant is None:
                    continue
                if resolve(db, item.shown_when, tenant_id=tenant.id) is not True:
                    continue
            href = item.legacy_path or str(request.url_for(item.route_name))
            result.append(
                ResolvedWebNavItem(
                    code=item.code,
                    region=item.region,
                    label=item.label.default,
                    href=href,
                    group=item.group,
                    order=item.order,
                    feature=surface.owner,
                )
            )
    return tuple(
        sorted(result, key=lambda value: (value.region, value.order, value.code))
    )


def _context(
    request: Request,
    *,
    registry: WebSurfaceRegistry,
    facet: WebFacetMount,
    surface: RegisteredWebSurface,
    enabled_modules: frozenset[str],
    stylesheets: tuple[str, ...],
    party: Party | SignedInPerson | None = None,
    db: Session | None = None,
) -> SurfaceContext:
    # The route name is the qualified runtime name `mount_web_surfaces` gave the
    # copied route; Starlette puts the matched route in the scope before any
    # route dependency runs (also relied on by `current_session_policy`).
    route_name = getattr(request.scope.get("route"), "name", "")
    title = surface.pages.get(route_name) if isinstance(route_name, str) else None
    value = SurfaceContext(
        facet=facet.code,
        # Jinja template declaration, not subprocess shell execution.
        shell=facet.shell.qualified_name,  # nosec B604
        owner=surface.owner,
        surface=surface.contribution.code,
        enabled_modules=enabled_modules,
        navigation=_resolved_navigation(
            request, registry=registry, facet=facet, party=party, db=db
        ),
        stylesheets=stylesheets,
        ui_contract_version=registry.ui_contract_version,
        login_path=registry.route_path(request, facet.code, facet.login_route),
        landing_path=registry.route_path(request, facet.code, facet.landing_route),
        logout_path=registry.route_path(request, facet.code, facet.logout_route),
        url_prefix=facet.url_prefix,
        page=ResolvedWebPage(title=title.default) if title is not None else None,
    )
    request.state.surface_context = value
    return value


def _entry_context_dependency(
    *,
    registry: WebSurfaceRegistry,
    facet: WebFacetMount,
    surface: RegisteredWebSurface,
    enabled_modules: frozenset[str],
    stylesheets: tuple[str, ...],
):
    def dependency(request: Request) -> SurfaceContext:
        return _context(
            request,
            registry=registry,
            facet=facet,
            surface=surface,
            enabled_modules=enabled_modules,
            stylesheets=stylesheets,
        )

    return dependency


def _tenant_context_dependency(
    *,
    registry: WebSurfaceRegistry,
    facet: WebFacetMount,
    surface: RegisteredWebSurface,
    profile: AuthenticationProfileBinding,
    enabled_modules: frozenset[str],
    stylesheets: tuple[str, ...],
):
    provider = profile.provider
    if provider is None:
        raise TypeError(f"tenant authentication profile {profile.code!r} is public")
    authentication = provider.dependency

    def dependency(
        request: Request,
        principal: Any = Depends(authentication),
        db: Session = Depends(get_db),
    ) -> SurfaceContext:
        expected = Party if person_source(request) is None else SignedInPerson
        if not isinstance(principal, expected):
            raise TypeError(
                f"tenant authentication profile {profile.code!r} did not return "
                f"{expected.__name__}"
            )
        tenant = require_tenant(request)
        # The facet has authenticated this actor. Publish it request-scoped
        # BEFORE admission, so an admission refusal and a successful request
        # agree on who was acting -- an audit of a 403 needs the actor too.
        record_facet_principal(
            request,
            FacetPrincipal(
                facet=facet.code,
                security_plane=profile.security_plane,
                subject_id=principal.id,
                subject=principal,
                tenant_id=getattr(tenant, "id", None),
            ),
        )
        if facet.admission_permission and not authorize_party(
            db,
            tenant=tenant,
            party=principal,
            code=facet.admission_permission,
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden"
            )
        return _context(
            request,
            registry=registry,
            facet=facet,
            surface=surface,
            enabled_modules=enabled_modules,
            stylesheets=stylesheets,
            party=principal,
            db=db,
        )

    return dependency


def _non_tenant_context_dependency(
    *,
    registry: WebSurfaceRegistry,
    facet: WebFacetMount,
    surface: RegisteredWebSurface,
    profile: AuthenticationProfileBinding | None,
    enabled_modules: frozenset[str],
    stylesheets: tuple[str, ...],
):
    authentication = (
        profile.provider.dependency
        if profile is not None and profile.provider is not None
        else None
    )

    if authentication is None:
        return _entry_context_dependency(
            registry=registry,
            facet=facet,
            surface=surface,
            enabled_modules=enabled_modules,
            stylesheets=stylesheets,
        )

    def dependency(
        request: Request, principal: Any = Depends(authentication)
    ) -> SurfaceContext:
        # Previously bound to `_principal` purely to force the dependency to
        # run, which is why a platform-plane surface had no way to name its
        # actor without authenticating a second time.
        subject_id = getattr(principal, "id", None)
        if profile is not None and subject_id is not None:
            record_facet_principal(
                request,
                FacetPrincipal(
                    facet=facet.code,
                    security_plane=profile.security_plane,
                    subject_id=subject_id,
                    subject=principal,
                ),
            )
        return _context(
            request,
            registry=registry,
            facet=facet,
            surface=surface,
            enabled_modules=enabled_modules,
            stylesheets=stylesheets,
        )

    return dependency


def _route_context_dependency(
    *,
    registry: WebSurfaceRegistry,
    facet: WebFacetMount,
    surface: RegisteredWebSurface,
    route: APIRoute,
    enabled_modules: frozenset[str],
    stylesheets: tuple[str, ...],
):
    if registry.is_entry_route(
        facet=facet.code,
        owner=surface.owner,
        surface=surface.contribution.code,
        route_name=route.name,
    ):
        return _entry_context_dependency(
            registry=registry,
            facet=facet,
            surface=surface,
            enabled_modules=enabled_modules,
            stylesheets=stylesheets,
        )

    profile = (
        registry.authentication_profile(facet.authentication_profile)
        if facet.authentication_profile is not None
        else None
    )
    if profile is not None and profile.security_plane is BrowserSecurityPlane.TENANT:
        return _tenant_context_dependency(
            registry=registry,
            facet=facet,
            surface=surface,
            profile=profile,
            enabled_modules=enabled_modules,
            stylesheets=stylesheets,
        )
    return _non_tenant_context_dependency(
        registry=registry,
        facet=facet,
        surface=surface,
        profile=profile,
        enabled_modules=enabled_modules,
        stylesheets=stylesheets,
    )


def _document_context_dependency(
    binding: _ResolvedBrowserDocumentPolicy,
    context: Callable[..., object],
):
    def dependency(request: Request, authenticated: Any = Depends(context)):
        principal = require_facet_principal(request, plane=binding.security_plane)
        if principal.facet != binding.declaration.facet:
            raise FacetPrincipalError(
                "browser document requires the principal from its declared facet"
            )
        request.scope[_BROWSER_DOCUMENT_CONTEXT] = (binding, request.scope)
        return authenticated

    return dependency


def _document_lifecycle_dependency(binding: _ResolvedBrowserDocumentPolicy):
    def dependency(request: Request):
        try:
            yield
        except BaseException:
            # This request-scope boundary spans validation and Response.__call__.
            # A pre-start error replacement gets the baseline. After response
            # start, finalizer failures cannot retract already-sent headers.
            request.scope.pop(_BROWSER_DOCUMENT_CONTEXT, None)
            raise

    dependency.__dict__["_dotmac_document_lifecycle"] = binding
    return dependency


def mount_web_surfaces(
    app: FastAPI,
    *,
    registry: WebSurfaceRegistry,
    enabled_modules: frozenset[str],
    stylesheets: tuple[str, ...] = (),
) -> None:
    """Mount the validated graph with one qualified name per browser route."""

    app.state.web_surface_registry = registry
    app.state.default_surface_context = SurfaceContext(
        facet="",
        shell="",
        owner="",
        surface="",
        enabled_modules=enabled_modules,
        navigation=(),
        stylesheets=stylesheets,
        ui_contract_version=registry.ui_contract_version,
        login_path=None,
        landing_path=None,
        logout_path=None,
        url_prefix="",
    )
    for surface in registry.surfaces:
        facet = registry.facet(surface.contribution.facet)
        for source_router in surface.contribution.routers:
            for source_route in surface_router_routes(
                source_router,
                owner=surface.owner,
                code=surface.contribution.code,
            ):
                if not isinstance(source_route, APIRoute):
                    continue
                route = copy(source_route)
                local_name = route.name
                route.name = qualified_route_name(
                    facet.code, surface.owner, surface.contribution.code, local_name
                )
                one = APIRouter()
                one.routes.append(route)
                context_dependency = _route_context_dependency(
                    registry=registry,
                    facet=facet,
                    surface=surface,
                    route=source_route,
                    enabled_modules=enabled_modules,
                    stylesheets=stylesheets,
                )
                dependencies = [Depends(require_csrf)]
                binding = next(
                    (
                        value
                        for value in registry.browser_document_policies
                        if value.qualified_route == route.name
                    ),
                    None,
                )
                if binding is not None:
                    # The nested dependency completes authentication/admission before
                    # stamping this particular request. No APIRoute object identity
                    # survives include_router's copying/lazy route contexts.
                    dependencies.insert(
                        0,
                        cast(_RequestScopedDepends, Depends)(
                            _document_lifecycle_dependency(binding), scope="request"
                        ),
                    )
                    context_dependency = _document_context_dependency(
                        binding, context_dependency
                    )
                dependencies.append(Depends(context_dependency))
                app.include_router(
                    one,
                    # A root facet ("/") mounts with an EMPTY include prefix:
                    # FastAPI refuses a prefix ending in "/", and the surface's
                    # relative routes already start with one.
                    prefix=(
                        ""
                        if surface.legacy or facet.url_prefix == "/"
                        else facet.url_prefix
                    ),
                    dependencies=dependencies,
                )

    # After the modules' routes, so a module's own route is never shadowed.
    from dotmac_kernel.map_files import mount_map_files

    mount_map_files(app, registry)


__all__ = ["mount_web_surfaces"]
