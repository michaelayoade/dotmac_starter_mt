"""A declared page reaches the request: surface context and `page_title`."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel import create_app, templating
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCredentialTransport,
    BrowserSessionPolicy,
    LocalizedText,
    NavigationRegion,
    ResolvedWebPage,
    SurfaceContext,
    TemplateRef,
    WebFacetMount,
    WebPage,
    WebRouteRef,
    WebSurfaceContribution,
)
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

_DOCS_POLICY = api_documentation_policy("development")


class _Provider:
    transport = BrowserCredentialTransport.COOKIE_SESSION

    @staticmethod
    def dependency() -> None:
        return None


def _app(monkeypatch: pytest.MonkeyPatch):
    from dotmac_kernel.middleware.tenant import TenantResolverMiddleware

    tenant = SimpleNamespace(id=uuid.uuid4(), slug="page-test")
    monkeypatch.setattr(TenantResolverMiddleware, "_resolve", lambda self, host: tenant)
    monkeypatch.setattr(TenantResolverMiddleware, "_allow", lambda self, t: t)

    router = APIRouter(prefix="/pages")

    @router.get("/titled", name="titled")
    def titled(request: Request) -> dict[str, str | None]:
        page = request.state.surface_context.page
        # The matched route is in the scope before route dependencies run.
        return {
            "title": page.title if page else None,
            "route": request.scope["route"].name,
        }

    @router.get("/plain", name="plain")
    def plain(request: Request) -> dict[str, str | None]:
        page = request.state.surface_context.page
        return {"title": page.title if page else None}

    manifest = ModuleManifest(
        code="pages",
        version="1.0.0",
        web_surfaces=(
            WebSurfaceContribution(
                code="console",
                facet="staff_admin",
                routers=(router,),
                supported_ui_contract_versions=frozenset({1}),
                pages=(
                    WebPage("titled", LocalizedText("pages.titled", "Titled page")),
                ),
            ),
        ),
    )
    entries = (
        WebRouteRef("pages", "console", "titled"),
        WebRouteRef("pages", "console", "plain"),
    )
    spec = ProductAssemblySpec(
        api_documentation=_DOCS_POLICY,
        name="page-test",
        modules=(manifest,),
        web_facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/staff",
                shell=TemplateRef("layouts/admin.html"),
                authentication_profile="staff_session",
                navigation_regions=(NavigationRegion("primary"),),
                entry_routes=entries,
                login_route=entries[0],
            ),
        ),
        authentication_profiles=(
            AuthenticationProfileBinding(
                code="staff_session",
                provider=_Provider(),
                session=BrowserSessionPolicy(cookie_name="access_token"),
            ),
        ),
        ui_contract_version=1,
    )
    return create_app(spec)


def test_the_surface_context_carries_the_declared_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TestClient(_app(monkeypatch)) as client:
        titled = client.get("/staff/pages/titled").json()
        plain = client.get("/staff/pages/plain").json()

    assert titled == {
        "title": "Titled page",
        "route": "web:staff_admin:pages:console:titled",
    }
    assert plain == {"title": None}


def _request(page: ResolvedWebPage | None) -> SimpleNamespace:
    return SimpleNamespace(
        state=SimpleNamespace(
            surface_context=SurfaceContext(
                "staff_admin", "", "pages", "console", frozenset(), (), (), 1, page=page
            ),
            csrf_token="",
        ),
        scope={},
    )


def test_render_injects_the_declared_title_as_page_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake(request, name, ctx, status_code=200):
        captured.update(ctx)
        return None

    monkeypatch.setattr(templating.templates, "TemplateResponse", fake)
    templating.render(_request(ResolvedWebPage("Titled page")), "x.html", {})

    assert captured["page_title"] == "Titled page"


def test_render_refuses_a_page_title_for_a_declared_page() -> None:
    with pytest.raises(ValueError, match="declared once"):
        templating.render(
            _request(ResolvedWebPage("Titled page")),
            "x.html",
            {"page_title": "Other"},
        )


def test_render_still_accepts_page_title_when_no_page_is_declared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        templating.templates,
        "TemplateResponse",
        lambda request, name, ctx, status_code=200: captured.update(ctx),
    )
    templating.render(_request(None), "x.html", {"page_title": "Legacy"})

    assert captured["page_title"] == "Legacy"
