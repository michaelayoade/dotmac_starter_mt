"""Every browser page declares its title once, and no two pages share one.

ADR-0006 (2026-12-16, user-facing design principles): a page is named in ONE
place, a `WebPage` on its surface contribution. Navigation derives its label
from it and the runtime injects it as `page_title`, so a page is not called
three different things in a sidebar, a tab and a heading.

Two checks, different strength:

* DUPLICATE TITLES are a HARD failure. They are compared statically across
  every manifest that targets one facet, because a product composes any subset
  and two pages that never share an app today can share one tomorrow.
* MISSING DECLARATIONS are a two-directional RATCHET (ADR-0018 / rule 25):
  `route_title_baseline.json` freezes today's undeclared GET routes exactly. A
  new undeclared route fails, and a newly declared one ALSO fails until the
  baseline is lowered. On a mismatch the failure prints the full expected JSON;
  regenerate from that output, never by hand.

EXTENT is derived, never listed: every `packages/*/src/*/manifest.py` that
declares `web_surfaces=`, every legacy `app/features/*` `web_routers` GET route
(contract 1 has no declaration to make, so each is a row until it migrates),
and the kernel's built-in platform surface.

A route that answers with a part of a page is named in its surface's
`fragments` and needs no title; the runtime refuses a name that is no GET route
or also declares a page.

UNMONITORED REGIONS, stated rather than implied. A surface
contributed by a manifest that does not live in a `packages/*/.../manifest.py`
file, and a surface assembled dynamically at boot, are not seen. Declared
titles are checked for uniqueness, not for being good titles.
"""

from __future__ import annotations

import dataclasses
import importlib
import json
from pathlib import Path
from typing import Final

import pytest
from dotmac_kernel import load_manifests
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.platform_web import PLATFORM_WEB_SURFACE
from dotmac_kernel.web_surfaces import (
    RouteCompositionError,
    WebSurfaceContribution,
    _new_pages,
    surface_router_routes,
)
from fastapi.routing import APIRoute

from app.features import FEATURE_MODULES

ROOT: Final[Path] = Path(__file__).resolve().parents[2]
BASELINE_PATH: Final[Path] = Path(__file__).parent / "route_title_baseline.json"

Contribution = tuple[str, WebSurfaceContribution]


def v2_contributions() -> list[Contribution]:
    found: dict[tuple[str, str], Contribution] = {}
    for manifest_file in sorted(ROOT.glob("packages/*/src/*/manifest.py")):
        if "web_surfaces=" not in manifest_file.read_text(encoding="utf-8"):
            continue
        module = importlib.import_module(f"{manifest_file.parent.name}.manifest")
        for value in vars(module).values():
            if isinstance(value, ModuleManifest):
                for surface in value.web_surfaces:
                    found[(value.code, surface.code)] = (value.code, surface)
    found[("kernel_platform", PLATFORM_WEB_SURFACE.code)] = (
        "kernel_platform",
        PLATFORM_WEB_SURFACE,
    )
    return list(found.values())


def _get_routes(owner: str, surface: WebSurfaceContribution) -> list[APIRoute]:
    routes: list[APIRoute] = []
    for router in surface.routers:
        for route in surface_router_routes(router, owner=owner, code=surface.code):
            if isinstance(route, APIRoute) and "GET" in (route.methods or set()):
                routes.append(route)
    return routes


def undeclared_v2_rows(contributions: list[Contribution]) -> set[str]:
    rows: set[str] = set()
    for owner, surface in contributions:
        declared = {page.route_name for page in surface.pages}
        declared |= set(surface.fragments)
        for route in _get_routes(owner, surface):
            if route.name not in declared:
                rows.add(f"{owner}:{surface.code}:{route.name}")
    return rows


def legacy_rows() -> set[str]:
    rows: set[str] = set()
    for manifest in load_manifests(FEATURE_MODULES):
        for router in manifest.web_routers:
            for route in router.routes:
                if isinstance(route, APIRoute) and "GET" in (route.methods or set()):
                    rows.add(f"feature:{manifest.name}:{route.path}")
    return rows


def duplicate_titles(contributions: list[Contribution]) -> list[str]:
    seen: dict[tuple[str, str], str] = {}
    clashes: list[str] = []
    for owner, surface in contributions:
        for page in surface.pages:
            where = f"{owner}:{surface.code}:{page.route_name}"
            for key in (
                (surface.facet, page.title.default.casefold()),
                (surface.facet, f"id:{page.title.message_id}"),
            ):
                other = seen.get(key)
                if other is not None and other != where:
                    clashes.append(
                        f"{surface.facet}: {other} and {where} share {key[1]!r}"
                    )
                seen[key] = where
    return clashes


def _expected_json(rows: set[str]) -> str:
    return json.dumps({"undeclared": sorted(rows)}, indent=2) + "\n"


def test_no_two_pages_in_a_facet_share_a_title() -> None:
    assert duplicate_titles(v2_contributions()) == []


def test_undeclared_routes_match_the_frozen_baseline() -> None:
    rows = undeclared_v2_rows(v2_contributions()) | legacy_rows()
    baseline = set(json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["undeclared"])
    assert rows == baseline, (
        "GET routes without a declared page changed. A NEW row: declare a "
        "`WebPage` for it on its surface. A REMOVED row: lower the baseline. "
        f"Expected {BASELINE_PATH.name}:\n{_expected_json(rows)}"
    )


def test_the_scan_reaches_real_surfaces() -> None:
    """Non-vacuity: the derived extent includes the kernel's own surface."""
    owners = {owner for owner, _ in v2_contributions()}
    assert "kernel_platform" in owners


def test_a_planted_undeclared_route_and_a_planted_duplicate_would_fire() -> None:
    from dotmac_kernel.web_surfaces import LocalizedText, WebPage
    from fastapi import APIRouter

    router = APIRouter()

    @router.get("/a", name="a")
    def a() -> None: ...

    @router.get("/b", name="b")
    def b() -> None: ...

    def surface(*pages: WebPage) -> WebSurfaceContribution:
        return WebSurfaceContribution(
            code="s",
            facet="staff_admin",
            routers=(router,),
            supported_ui_contract_versions=frozenset({1}),
            pages=pages,
        )

    undeclared = surface(WebPage("a", LocalizedText("x.a", "A")))
    assert undeclared_v2_rows([("planted", undeclared)]) == {"planted:s:b"}

    twin = surface(
        WebPage("a", LocalizedText("x.a", "Same")),
        WebPage("b", LocalizedText("x.b", "same")),
    )
    assert duplicate_titles([("planted", twin)])

    fragment = dataclasses.replace(undeclared, fragments=("b",))
    assert undeclared_v2_rows([("planted", fragment)]) == set()
    for wrong in ("a", "missing"):
        with pytest.raises(RouteCompositionError):
            _new_pages(
                "planted",
                dataclasses.replace(undeclared, fragments=(wrong,)),
                {route.name: route for route in router.routes},
            )
