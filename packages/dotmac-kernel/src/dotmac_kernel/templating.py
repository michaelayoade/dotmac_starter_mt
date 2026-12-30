"""Central Jinja2 templating: singleton environment + render() helper.

Every web route renders HTML through `render()` in this module — never
construct a separate `Jinja2Templates` instance elsewhere, so template
context always carries the same globals (`request`, `brand`,
`static_asset_url`, `current_year`) from one place. Optional per-render product
filters use a temporary adapter over an isolated overlay of this same
composition; they do not create a second composition or runtime owner.

Ported from ST:app/templates.py (`_asset_version`/`_static_asset_url`);
the sanitize/format/timeago Jinja filters from that donor are NOT ported
here. Two filters ARE registered below, `local_datetime`/`local_date`
(Task 2): the display-settings consumption point — every template renders
a `*_at` timestamp through one of these, never a raw attribute (governance:
`tests/architecture/test_web_conventions.py
::test_timestamp_renders_go_through_local_filters`). Any other filter stays
unported until a template actually calls it (avoids shipping untested
surface area).

`brand` (below) is the deployment-STATIC half of branding
(`dotmac_kernel.branding.get_brand()` — defaults < brand.json < env, cached for
the process lifetime; see that module's docstring). It is installed once as
a template global, so every template can read `brand.name` etc. without a
route passing it explicitly.

The per-TENANT DB override (Task 4 / F4 fix) is resolved ONCE per request by
`dotmac_kernel.branding.get_request_branding` and cached on
`request.state.branding` (see that module's docstring for the wiring/seam
decision — `require_web_auth` + the two login-route call sites are the only
places that populate it; routes never call it themselves and never change).
`render()` below is the ONE place that reads it: if `request.state.branding`
is set, it's injected into the context as `brand` UNLESS the caller's own
`context` already defines a `brand` key (a route that wants to override —
e.g. the branding editor's own live-preview render — wins; `dict.setdefault`
below encodes that precedence). If `request.state.branding` was never set
(no tenant on the request — a platform host, an error page rendered before
any branding-populating dependency ran), `context` gets no `brand` key at
all and Jinja falls through to the process-static `brand` GLOBAL installed
below — so a request with nothing tenant-specific to show still renders the
static brand, never an `UndefinedError`. Net precedence, highest first:
explicit route context > per-request tenant override > static global.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, FileSystemLoader, PrefixLoader, pass_context

from dotmac_kernel.branding import get_brand
from dotmac_kernel.display import DisplaySettings, default_display
from dotmac_kernel.features import NavItem
from dotmac_kernel.modules import AnyManifest
from dotmac_kernel.point_calls import left_out_said
from dotmac_kernel.status_vocabulary import (
    StatusPresentation,
    StatusVocabulariesNotInstalledError,
)
from dotmac_kernel.web_surfaces import SurfaceContext, surface_route_name

# Templates and static assets are shipped as KERNEL PACKAGE DATA and resolved
# by package path — NOT the process CWD (kernel-boundary Task 1b). A
# pip-installed kernel lives outside any assembly's working directory, so the
# old `directory="templates"` / `Path("static/...")` CWD lookups would find
# nothing. Anchor on this module's own location instead.
_PKG_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = _PKG_DIR / "templates"
STATIC_DIR = _PKG_DIR / "static"


def static_dir() -> Path:
    """The kernel's packaged `static/` directory — the assembly mounts this
    (see `app.main`); resolved by package path so it works installed."""
    return STATIC_DIR


templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def compose_templates(
    *,
    assembly_dir: Path | None = None,
    packaged_dirs: Sequence[Path] = (),
    namespaced_dirs: Mapping[str, Path] | None = None,
) -> None:
    """Rebuild the ONE template loader from a validated composition.

    Contract-v2 module templates resolve first through their declared namespace,
    so an assembly file cannot silently shadow a module-owned template. Legacy
    anonymous layers retain their historical precedence: assembly, installed
    presentation packages, then the kernel.

    Called once by ``create_app`` with ``assembly_template_dir`` and
    ``packaged_template_dirs``. In the anonymous compatibility layers, a
    template the assembly ships (e.g. ``admin/dashboard.html``) shadows a
    presentation package's same-named one, which in turn shadows the kernel's;
    anything nobody overrides still resolves from the kernel. A v2 module is
    not in those layers: its declared namespace resolves through the prefix
    loader first and cannot be silently replaced by an assembly file.

    ONE function rather than a setter per layer, and it always rebuilds from the
    ORIGINAL kernel loader: two independent setters would each have to guess
    what the other had installed, and the last caller would silently drop the
    other's layer. Passing nothing therefore RESETS to kernel-only, which is
    what a second ``create_app`` in the same process (a test building a
    throwaway app) should get — a leaked override from a previous app is the
    same class of bug as a leaked process-static Jinja global.
    """
    layers = [FileSystemLoader(str(d)) for d in (assembly_dir,) if d is not None]
    layers += [FileSystemLoader(str(d)) for d in packaged_dirs]
    kernel_loader = FileSystemLoader(str(TEMPLATES_DIR))
    namespace_loader = (
        PrefixLoader(
            {
                namespace: FileSystemLoader(str(directory))
                for namespace, directory in (namespaced_dirs or {}).items()
            },
            delimiter="/",
        )
        if namespaced_dirs
        else None
    )
    all_layers = [
        *([namespace_loader] if namespace_loader else []),
        *layers,
        kernel_loader,
    ]
    templates.env.loader = (
        ChoiceLoader(all_layers) if len(all_layers) > 1 else kernel_loader
    )


def use_assembly_templates(directory: Path) -> None:
    """Give an assembly's own template directory PRECEDENCE over the kernel's
    (kernel-boundary Task 3A — the assembly-over-kernel ChoiceLoader).

    Retained as the published single-layer spelling; `compose_templates` is the
    general form and the one `create_app` calls. Delegating rather than
    duplicating the loader construction is what keeps the two from drifting.
    """
    compose_templates(assembly_dir=directory)


def validate_template_names(names: Sequence[str]) -> None:
    """Resolve required composition templates now, never on first request."""

    for name in names:
        templates.env.get_template(name)


def _context_display(context: Any) -> DisplaySettings:
    request = context.get("request")
    display = getattr(request.state, "display", None) if request is not None else None
    # Fail-safe for renders that never warmed request.state.display (error
    # pages, unauthenticated pages): spec defaults, never an exception.
    return display if display is not None else default_display()


@pass_context
def local_datetime(context: Any, value: datetime | None) -> str:
    if value is None:
        return ""
    display = _context_display(context)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)  # SQLite returns naive UTC
    return value.astimezone(display.timezone).strftime(display.datetime_format)


@pass_context
def local_date(context: Any, value: datetime | date | None) -> str:
    if value is None:
        return ""
    display = _context_display(context)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        value = value.astimezone(display.timezone).date()
    return value.strftime(display.date_format)


templates.env.filters["local_datetime"] = local_datetime
templates.env.filters["local_date"] = local_date


def install_surface_globals(
    manifests: Sequence[AnyManifest], disabled: set[str], web_enabled: bool
) -> None:
    """Install contract-v1 fallback globals for direct template consumers.

    `create_app` resets these values and supplies real composition state through
    an immutable request-scoped `SurfaceContext`. This helper remains public for
    the contract-v1 window and for a bare FastAPI test app that mounts legacy
    routers without the surface runtime.

    `enabled_features` always reflects the real enabled-feature set
    (`DISABLED_FEATURES` + each manifest's `enabled_by_default`), regardless
    of `web_enabled` — it's the general "is this feature on" flag templates
    use for optional-slot conditionals (e.g.
    `templates/admin/parties/detail.html`'s `{% if 'custom_fields' in
    enabled_features %}`), not specifically a web-surface concept.
    `nav_items` is `()` when `web_enabled` is False — there is no sidebar to
    populate when the whole `/admin` HTML surface is off.
    """
    enabled = frozenset(
        manifest.name
        for manifest in manifests
        if manifest.name not in disabled and manifest.enabled_by_default
    )
    nav_items: tuple[NavItem, ...] = ()
    if web_enabled:
        collected: list[NavItem] = []
        for manifest in manifests:
            if manifest.name not in enabled:
                continue
            collected.extend(
                replace(item, feature=manifest.name) for item in manifest.nav
            )
        nav_items = tuple(collected)
    templates.env.globals["enabled_features"] = enabled
    templates.env.globals["nav_items"] = nav_items


def install_stylesheets(hrefs: Sequence[str]) -> None:
    """Set the contract-v1 process-static stylesheet fallback.

    Contract-v2 `create_app` resets this global and puts the assembly's links in
    every request's `SurfaceContext`. The kernel still does not know what those
    URLs represent; the assembly independently composes the kernel, modules and
    presentation packages without any of those packages importing one another.

    Order is the caller's: these render AFTER the kernel's own stylesheet
    links, so a later sheet wins on equal specificity. That is the whole
    cascade contract; there is no per-sheet priority knob.
    """
    templates.env.globals["extra_stylesheets"] = tuple(hrefs)


# Safe defaults so any template render before `install_surface_globals` /
# `install_stylesheets` has run (e.g. a test that builds its own throwaway app
# and never calls them) degrades to "no optional features, no nav, no extra
# stylesheets" rather than a Jinja UndefinedError — `create_app` overwrites
# these at app-build time with the real, spec-derived values.
templates.env.globals.setdefault("enabled_features", frozenset())
templates.env.globals.setdefault("nav_items", ())
templates.env.globals.setdefault("extra_stylesheets", ())


#: (URL prefix, directories searched in order). `create_app` installs exactly the
#: layers it mounts, so a link names the version of the file that will be served.
_static_layers: tuple[tuple[str, tuple[Path, ...]], ...] = (
    ("/static/", (_PKG_DIR / "static",)),
)


def compose_static(layers: Sequence[tuple[str, Sequence[Path]]]) -> None:
    """Install the static layers, in mount order (first matching prefix wins)."""
    global _static_layers
    _static_layers = tuple((prefix, tuple(dirs)) for prefix, dirs in layers)


@lru_cache(maxsize=1024)
def _version_of(file: str, mtime_ns: int, size: int) -> str:
    return sha256(Path(file).read_bytes()).hexdigest()[:12]


def file_version(file: str) -> str:
    """The version of one served file: the start of its sha256.

    Cached on the file's stat, so a changed file is hashed again.
    """
    stat = Path(file).stat()
    return _version_of(file, stat.st_mtime_ns, stat.st_size)


def _asset_version(path: str) -> str:
    """The version of the file a `/static/...` link will be served from.

    Looks through the same layers, in the same order, that `create_app` mounts,
    so a file of `dotmac-ui`, of another package or of the app has a real
    version. A file that is not there (e.g. `static/css/main.css` before the
    stylesheet has been built) degrades to "missing" instead of raising, so a
    template render never 500s over an absent static file.
    """
    normalized = "/" + path.split("?", 1)[0].lstrip("/")
    for prefix, directories in _static_layers:
        if normalized.startswith(prefix):
            for directory in directories:
                asset = directory / normalized[len(prefix) :]
                try:
                    if asset.is_file():
                        return file_version(str(asset.resolve()))
                except OSError:
                    return "missing"
            break  # a mount answers for everything under its prefix
    return "missing"


def static_asset_url(path: str) -> str:
    """Build a `/static/...` URL with a `?v=<hash>` cache-busting param."""
    normalized = "/" + path.lstrip("/")
    separator = "&" if "?" in normalized else "?"
    return f"{normalized}{separator}v={_asset_version(normalized)}"


@pass_context
def _static_asset_url_global(context: Any, path: str) -> str:
    """`static_asset_url`, under the prefix when the app was attached to
    another one (`dotmac_kernel.attach`). Empty prefix for a whole app."""
    request = context.get("request")
    app = getattr(request, "scope", {}).get("app") if request is not None else None
    prefix = getattr(getattr(app, "state", None), "asset_prefix", "")
    return f"{prefix}{static_asset_url(path)}"


def current_year() -> int:
    return datetime.now(UTC).year


# Deployment-static brand identity — see this module's docstring for the
# static/tenant-override split. `get_brand()` is `lru_cache`d, so this is a
# cheap dict lookup after the first call, not a re-read of brand.json.
templates.env.globals["brand"] = get_brand()
templates.env.globals["static_asset_url"] = _static_asset_url_global
templates.env.globals["current_year"] = current_year


@pass_context
def surface_url(context: Any, local_route_name: str, **path_params: object) -> str:
    """Build a URL within the module surface handling the current request."""

    request = context.get("request")
    if request is None:
        raise RuntimeError("surface_url requires a request template context")
    surface = getattr(request.state, "surface_context", SurfaceContext.empty())
    route_name = (
        surface_route_name(surface, local_route_name)
        if surface.facet
        else local_route_name
    )
    return str(request.url_for(route_name, **path_params))


templates.env.globals["surface_url"] = surface_url


@pass_context
def status_of(context: Any, vocabulary: str, value: object) -> StatusPresentation:
    """Label and tone of a stored status, from the app's declared vocabularies.

    Refuses an undeclared vocabulary or value rather than printing the stored
    word; see `dotmac_kernel.status_vocabulary`.
    """

    request = context.get("request")
    if request is None:
        raise StatusVocabulariesNotInstalledError(
            "status_of requires a request template context; inside an imported "
            "macro, import it `with context` or resolve the status in the caller"
        )
    app = getattr(request, "scope", {}).get("app")
    registry = getattr(getattr(app, "state", None), "status_vocabulary_registry", None)
    if registry is None:
        raise StatusVocabulariesNotInstalledError(
            "status_of requires an app built by create_app, which installs the "
            "status vocabulary registry on app.state"
        )
    return registry.present(vocabulary, value)


templates.env.globals["status_of"] = status_of
templates.env.globals["left_out"] = left_out_said


def titled(request: Request, title: str) -> dict[str, str]:
    """``page_title`` for a page that isn't declared, nothing where the route's
    ``WebPage`` names it: for a function that draws a page and also answers the
    press on it, whose route declares none."""
    surface = getattr(request.state, "surface_context", None)
    if getattr(surface, "page", None) is None:
        return {"page_title": title}
    return {}


def render(
    request: Request,
    name: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
    filters: Mapping[str, Callable[..., Any]] | None = None,
) -> HTMLResponse:
    """Render template `name` with `context`, returning an HTMLResponse.

    `request` is threaded into the context automatically (Jinja2Templates'
    new-style call convention requires it as the first positional arg, and
    templates reference it directly — e.g. `request.url.path`). `status_code`
    defaults to 200; branded HTML error pages (dotmac_kernel.errors._negotiate)
    pass the envelope's real status (404, 500, ...) so the HTTP status line
    matches the JSON sibling response, not just the rendered body.

    Per-request tenant branding enrichment (Task 4 / F4 fix): `context`
    gets a `brand` key from `request.state.branding` when one is present and
    `context` didn't already define its own — see this module's docstring
    for the full precedence rule and why no route needs to change to pick
    this up.

    `filters` supplies render-local product callables without mutating the
    canonical environment. Names are dot-separated identifiers and must not
    replace canonical filters, including Jinja builtins. Validation snapshots
    the mapping before any template is loaded. A nonempty snapshot uses a
    fresh overlay with private filter/global dictionaries and no bytecode
    cache, so compiled constants cannot leak between filter implementations.
    """
    if filters is not None and not isinstance(filters, Mapping):
        raise TypeError("filters must be a mapping")
    filter_snapshot = dict(filters) if filters is not None else {}
    for filter_name, function in filter_snapshot.items():
        if not isinstance(filter_name, str) or not all(
            part.isidentifier() for part in filter_name.split(".")
        ):
            raise ValueError("filter names must be dot-separated identifiers")
        if filter_name in templates.env.filters:
            raise ValueError("canonical filter names are reserved")
        if not callable(function):
            raise TypeError("filter values must be callable")
    renderer = templates
    if filter_snapshot:
        env = templates.env.overlay(bytecode_cache=None)
        env.filters = {**templates.env.filters, **filter_snapshot}
        env.globals = dict(templates.env.globals)
        renderer = Jinja2Templates(
            env=env, context_processors=templates.context_processors
        )

    ctx = dict(context or {})
    if "page_title" in ctx and getattr(
        getattr(request.state, "surface_context", None), "page", None
    ):
        raise ValueError(
            "page_title is declared once, on the surface's WebPage; a route "
            "must not also pass it"
        )
    surface: SurfaceContext | None = getattr(request.state, "surface_context", None)
    if surface is None:
        # Request.app indexes scope["app"] and raises for a bare request.
        app = getattr(request, "scope", {}).get("app")
        app_state = getattr(app, "state", None)
        candidate = getattr(app_state, "default_surface_context", None)
        surface = candidate if isinstance(candidate, SurfaceContext) else None
    # `surface` itself is always present — `components/sidebar.html` reads
    # `surface.landing_path` unconditionally — but the surface-DERIVED keys are
    # injected only when a surface actually exists.
    #
    # A per-render context key ALWAYS beats a Jinja env global, so injecting an
    # empty `SurfaceContext`'s values here is not a fallback: it permanently
    # shadows `install_surface_globals`, which this module's own docstring
    # promises stays usable "for a bare FastAPI test app that mounts legacy
    # routers without the surface runtime". Leaving the keys ABSENT is what lets
    # the v1 globals resolve for the contract-v1 window. Production is
    # unaffected: `mount_web_surfaces` sets both the per-request context and
    # `app.state.default_surface_context`, so `surface` is never None there.
    ctx.setdefault("surface", surface or SurfaceContext.empty())
    if surface is not None and surface.page is not None:
        ctx["page_title"] = surface.page.title
    if surface is not None:
        ctx.setdefault("enabled_features", surface.enabled_modules)
        ctx.setdefault("nav_items", surface.navigation)
        ctx.setdefault("extra_stylesheets", surface.stylesheets)
    ctx.setdefault("csrf_token", getattr(request.state, "csrf_token", ""))
    branding = getattr(request.state, "branding", None)
    if branding is None:
        # A page that never resolved the brand (error pages, platform hosts)
        # reads the product default of the app's brand source, never the
        # process-static global fixed at import. No source: nothing is set and
        # the global answers, exactly as before.
        from dotmac_kernel.branding import brand_source_of, default_brand_for

        if brand_source_of(request) is not None:
            branding = default_brand_for(request)
    if branding is not None:
        ctx.setdefault("brand", branding)
    return renderer.TemplateResponse(request, name, ctx, status_code=status_code)


__all__ = [
    "compose_templates",
    "install_stylesheets",
    "install_surface_globals",
    "render",
    "static_dir",
    "titled",
    "use_assembly_templates",
    "validate_template_names",
]
