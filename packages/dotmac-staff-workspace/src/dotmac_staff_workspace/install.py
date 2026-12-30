"""Start-up wiring: validate the declaration once, then keep it on ``app.state``."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from dotmac_kernel.person_picture import person_picture_road
from dotmac_kernel.templating import templates
from dotmac_kernel.waiting import menu_count
from dotmac_kernel.web_surfaces import (
    RegisteredWebNavItem,
    RegisteredWebSurface,
    qualified_route_name,
)
from dotmac_ui.entities import EntityTable
from dotmac_ui.navigation import (
    MenuView,
    NavEntry,
    Workspace,
    build_menu,
    validate_placement,
)
from fastapi import FastAPI, Request
from starlette.routing import NoMatchFound

from dotmac_staff_workspace.config import WorkspaceConfig

__all__ = [
    "FACET",
    "InstalledWorkspace",
    "declared_layout",
    "install_workspace",
]

#: The facet this package's routes belong to.
FACET = "staff_admin"
_OWNER = "staff_workspace"
_SURFACE = "staff"


@dataclass(frozen=True, slots=True)
class InstalledWorkspace:
    config: WorkspaceConfig
    placement: dict[str, str]  # installed entry codes only


def declared_layout(
    surfaces: Iterable[RegisteredWebSurface],
) -> WorkspaceConfig:
    """The menu the composed modules declare, with nothing written by hand.

    One workspace per module that has menu entries, named after its first entry
    and placed by that entry's declared order (composition order where equal).
    A declared record previews itself; there is no other record kind or search.
    """
    owned: dict[str, list[RegisteredWebNavItem]] = {}
    for surface in surfaces:
        if surface.contribution.facet == FACET:
            owned.setdefault(surface.owner, []).extend(surface.navigation)
    workspaces, placement = [], {}
    for owner, items in owned.items():
        if not items:
            continue
        first = min(items, key=lambda item: item.order)
        workspaces.append(Workspace(owner, first.label.default, "", first.order))
        placement.update({item.code: owner for item in items})
    workspaces.sort(key=lambda workspace: workspace.order)
    return WorkspaceConfig(
        workspaces=tuple(
            replace(workspace, order=position)
            for position, workspace in enumerate(workspaces)
        ),
        placement=placement,
        entities=EntityTable([]),
    )


def _bell_url(request: Request) -> str | None:
    """The person's messages bell, where the app has one."""
    name = qualified_route_name("staff_admin", "template_studio", "staff", "bell")
    try:
        return str(request.url_for(name).path)
    except NoMatchFound:
        return None


def _photo_url(request: Request) -> str | None:
    """Where the account menu asks for the person's own picture."""
    road = person_picture_road()
    return road.address(request, "my_staff_photo") or None if road else None


def install_workspace(app: FastAPI, config: WorkspaceConfig | None = None) -> None:
    """Refuse to start on an inconsistent declaration.

    Without ``config`` the menu is ``declared_layout`` of the mounted modules; an
    app with its own layout passes it. Call after ``mount_web_surfaces``. Raises
    ``ValueError`` for an installed menu
    entry with no workspace, an unknown workspace, an unknown or non-peekable
    kind, or a preview or search provider the table does not know.
    """
    registry = getattr(app.state, "web_surface_registry", None)
    if registry is None:
        raise RuntimeError("install_workspace runs after mount_web_surfaces")
    if config is None:
        config = declared_layout(registry.surfaces)
    entry_codes = sorted(
        {
            item.code
            for surface in registry.surfaces
            if surface.contribution.facet == FACET
            for item in surface.navigation
        }
    )
    validate_placement(config.workspaces, config.placement, entry_codes)
    table = config.entities
    table.require(config.previews)
    table.require(provider.kind for provider in config.search)
    peekable = {kind for kind in table.kinds if table.peekable(kind)}
    # a declared record is previewed from its declaration, not from a loader
    declared = getattr(app.state, "record_registry", None)
    declared_kinds = set(declared.kinds()) if declared else set()
    if peekable - declared_kinds != set(config.previews):
        raise ValueError(
            "Peekable kinds and preview loaders differ: "
            + ", ".join(sorted(peekable ^ set(config.previews)))
        )
    kinds = [provider.kind for provider in config.search]
    if len(set(kinds)) != len(kinds):
        raise ValueError("A search kind is declared twice")
    app.state.staff_workspace = InstalledWorkspace(
        config, {code: config.placement[code] for code in entry_codes}
    )
    templates.env.globals["staff_workspace_menu"] = menu_for
    templates.env.globals["staff_bell_url"] = _bell_url
    templates.env.globals["staff_photo_url"] = _photo_url
    templates.env.globals["staff_workspace_urls"] = urls_for


def _count_url(request: Request, code: str) -> str:
    facet = getattr(request.state.surface_context, "facet", "") or FACET
    name = qualified_route_name(facet, _OWNER, _SURFACE, "list_menu_count")
    return str(request.url_for(name, code=code).path)


def menu_for(request: Request) -> MenuView:
    installed: InstalledWorkspace = request.app.state.staff_workspace
    surface = getattr(request.state, "surface_context", None)
    items = getattr(surface, "navigation", ()) if surface is not None else ()
    # The kernel resolves an absolute URL; the menu holds local paths only.
    entries = [
        NavEntry(
            i.code,
            i.label,
            local_path(i.href),
            i.order,
            count=_count_url(request, i.code) if menu_count(i.code) else "",
        )
        for i in items
    ]
    return build_menu(
        installed.config.workspaces,
        installed.placement,
        entries,
        getattr(request.state, "menu_path", None) or request.url.path,
        installed.config.show_empty,
    )


def local_path(href: str) -> str:
    parts = urlsplit(href)
    return parts.path + (f"?{parts.query}" if parts.query else "")


def urls_for(request: Request) -> dict[str, str]:
    """Addresses the shell needs whichever module's page is being drawn."""
    surface = getattr(request.state, "surface_context", None)
    facet = getattr(surface, "facet", "") or FACET

    def path(local: str, **params: object) -> str:
        name = qualified_route_name(facet, _OWNER, _SURFACE, local)
        return str(request.url_for(name, **params).path)

    return {
        "home": path("home"),
        "search": path("search"),
        "peek": path("peek", kind="__KIND__", record_id="__ID__")
        .replace("__KIND__", "{kind}")
        .replace("__ID__", "{id}"),
    }
