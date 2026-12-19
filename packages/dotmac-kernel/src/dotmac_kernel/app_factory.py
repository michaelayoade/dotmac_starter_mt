"""`create_app(spec)` — build a running FastAPI app from a ProductAssemblySpec
(kernel-boundary Task 3A).

This is everything the reference `app/main.py` used to do at module scope, moved
into the kernel and driven by the spec instead of module-level imports of the
assembly's features: logging, module-registry validation, surface globals, the
lifespan (config validation + module seeds), the middleware stack, error
handlers, the platform-auth surface, the static mount (with
assembly-over-kernel override), and module mounting. A product's `main.py`
shrinks to building one spec and calling this.

Module validation happens FIRST and fails closed: `ModuleRegistry(spec.modules)`
(see `dotmac_kernel.modules`) proves the installed set is coherent and yields
the deterministic startup order every later step consumes — surface globals,
mounting, and seeds all walk that same order, so there is one answer to "what
runs, in what sequence".

Re-exported as `dotmac_kernel.create_app`.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
from collections.abc import Iterator, Mapping, Sequence, Set
from contextlib import asynccontextmanager
from typing import Final

import fastapi
import starlette
from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.staticfiles import StaticFiles

from dotmac_kernel.api_documentation import (
    ApiDocumentationPolicyViolation,
    DocumentationExposure,
    audit_api_documentation,
    documentation_arguments,
    mount_bearer_protected_document,
)
from dotmac_kernel.assembly import ProductAssemblySpec, StartupHook
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.capabilities import (
    CAPABILITY_CODE_ATTR,
    CapabilityCatalogue,
    UndeclaredCapabilityError,
    install_capabilities,
)
from dotmac_kernel.config import settings, validate_settings
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.features import mount_features
from dotmac_kernel.flags import FlagCatalogue, install_flags
from dotmac_kernel.logging import setup_logging
from dotmac_kernel.middleware.csrf import CSRFMiddleware
from dotmac_kernel.middleware.observability import (
    ObservabilityMiddleware,
    RequestEvidenceObserverMiddleware,
    _RequestEvidenceSnapshotMiddleware,
)
from dotmac_kernel.middleware.rate_limit import (
    AnonymousRateLimitConfigurationError,
    RateLimitMiddleware,
    anonymous_rate_limit_route_errors,
    build_anonymous_rate_limit,
)
from dotmac_kernel.middleware.security_headers import (
    SecurityHeadersMiddleware,
    _compile_browser_document_policies,
    _validate_content_security_policy_override,
    compose_content_security_policy,
)
from dotmac_kernel.middleware.tenant import TenantResolverMiddleware
from dotmac_kernel.modules import AnyManifest, ModuleRegistry, ModuleRegistryError
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from dotmac_kernel.permission_provisioning import PermissionPlan
from dotmac_kernel.permissions import (
    PERMISSION_CODE_ATTR,
    PermissionCatalogue,
    UndeclaredPermissionError,
    install_permissions,
)
from dotmac_kernel.platform_auth import (
    PLATFORM_COOKIE,
    PLATFORM_COOKIE_AUTHENTICATION,
    platform_auth_router,
    require_platform_admin,
)
from dotmac_kernel.platform_web import PLATFORM_WEB_SURFACE
from dotmac_kernel.prerequisites import PrerequisiteBinding, installed_bindings
from dotmac_kernel.request_evidence import RequestEvidenceContextV1
from dotmac_kernel.setting_domains import (
    SettingDomainRegistry,
    install_setting_domains,
)
from dotmac_kernel.setting_scopes import ScopeKindRegistry, install_scope_kinds
from dotmac_kernel.setting_value_types import (
    SettingValueTypeRegistry,
    install_setting_value_types,
)
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.source_applications import (
    InvalidSourceApplicationError,
    SourceApplicationRegistry,
    install_host_application,
    install_source_applications,
    validate_source_application,
)
from dotmac_kernel.status_vocabulary import StatusVocabularyRegistry
from dotmac_kernel.templating import (
    compose_templates,
    install_stylesheets,
    install_surface_globals,
    static_dir,
    validate_template_names,
)
from dotmac_kernel.web_runtime import mount_web_surfaces
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebRouteRef,
    WebSurfaceRegistry,
    _route_shape,
)

logger = logging.getLogger(__name__)

_PLATFORM_COMPATIBILITY_PROFILE = AuthenticationProfileBinding(
    code="kernel_platform_session",
    provider=PLATFORM_COOKIE_AUTHENTICATION,
    session=BrowserSessionPolicy(cookie_name=PLATFORM_COOKIE, cookie_path="/platform"),
    security_plane=BrowserSecurityPlane.PLATFORM,
)
_PLATFORM_COMPATIBILITY_FACET = WebFacetMount(
    code="platform_admin",
    url_prefix="/platform",
    # Jinja template declaration, not subprocess shell execution.
    shell=TemplateRef("layouts/platform.html"),  # nosec B604
    authentication_profile=_PLATFORM_COMPATIBILITY_PROFILE.code,
    navigation_regions=(NavigationRegion("primary"),),
    entry_routes=(
        WebRouteRef("kernel_platform", "control_plane", "login_form"),
        WebRouteRef("kernel_platform", "control_plane", "login_submit"),
    ),
    login_route=WebRouteRef("kernel_platform", "control_plane", "login_form"),
    landing_route=WebRouteRef("kernel_platform", "control_plane", "inventory"),
    logout_route=WebRouteRef("kernel_platform", "control_plane", "logout"),
)


class LayeredStaticFiles(StaticFiles):
    """Serve from an ordered list of directories, first match wins — so an
    assembly's own static file shadows the kernel's same-named one while
    un-overridden assets still come from the packaged kernel static."""

    def __init__(self, directories: Sequence[str]) -> None:
        super().__init__(directory=directories[0], check_dir=False)
        self.all_directories = list(directories)


async def _run_enabled_seeds(
    manifests: Sequence[AnyManifest], disabled: Set[str]
) -> None:
    """Run each enabled manifest's seed hook off the event loop. DEFERRED,
    NON-FATAL: a failed seed (e.g. an unreachable DATABASE_URL) must never stop
    the app from serving — `/health` stays DB-free and the next boot retries."""
    for manifest in manifests:
        if manifest.name in disabled or not manifest.enabled_by_default:
            continue
        if manifest.seed is not None:
            try:
                await asyncio.to_thread(manifest.seed)
            except Exception as exc:  # swallow: seed failure never downs startup
                logger.warning("Feature %s seed skipped: %s", manifest.name, exc)


def _tenancy_errors() -> list[str]:
    """Enforce `TENANCY=single`: exactly one tenant row, and bind to it.

    Resolved through `resolve_database_runtime()` (kernel-runtime-composition
    -seam) rather than importing `dotmac_kernel.db` directly, so a product
    that sealed its own `DatabaseRuntime` binding is checked against ITS
    tenant table. Absent a binding this falls back to the reference
    assembly's, which is why the import stays function-local for the same
    reason `_required_setting_errors` gives it: the fallback imports
    `dotmac_kernel.db`, which builds the engine from DATABASE_URL, and
    `create_app` must stay importable without a database.

    An unreachable database returns no errors rather than a false one: it says
    nothing about how many tenants exist, and `validate_settings` already covers
    a missing DATABASE_URL.
    """
    from dotmac_kernel.config import settings as _settings

    if _settings.tenancy != "single":
        return []

    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime
    from dotmac_kernel.tenancy import bind_single_tenant

    try:
        with resolve_database_runtime().resolver_session() as db:
            slugs = [t.slug for t in db.query(Tenant).order_by(Tenant.slug).all()]
    except Exception as exc:  # unreachable store: not a tenancy verdict
        logger.warning("Tenancy check skipped: %s", exc)
        return []

    if len(slugs) == 1:
        bind_single_tenant(slugs[0])
        return []
    if not slugs:
        return [
            "TENANCY=single but no tenant exists; the deployment has nothing to serve"
        ]
    return [
        "TENANCY=single but this database holds "
        f"{len(slugs)} tenants ({', '.join(slugs)}); "
        "a single-tenant deployment must not carry another tenant's rows"
    ]


def _defect_summary(exc: BaseException) -> str:
    """Describe a startup defect without rendering any stored value.

    A SQLAlchemy `StatementError` stringifies as the message PLUS the failing
    SQL and its bound parameters. During `seed_settings_from_env` those
    parameters can be a secret setting's value, so the class names are all this
    is allowed to say — ADR-0009 logs names, never values. Everything else
    (`KeyringError` and friends) already names variables and key ids rather
    than key material, so its message is safe to carry.
    """
    from sqlalchemy.exc import StatementError

    if isinstance(exc, StatementError):
        origin = type(exc.orig).__name__ if exc.orig is not None else "unknown"
        return f"{type(exc).__name__} ({origin})"
    return f"{type(exc).__name__}: {exc}"


def _required_setting_errors() -> list[str]:
    """Required-setting failures, or an empty list when the store is unreachable.

    Resolved through `resolve_database_runtime()` (kernel-runtime-composition
    -seam) rather than importing `dotmac_kernel.db` directly, so a product
    that sealed its own `DatabaseRuntime` binding is checked against ITS
    platform store. Absent a binding this falls back to the reference
    assembly's; the import of `resolve_database_runtime` (and, inside it, of
    `dotmac_kernel.db` for that fallback) stays function-local for the same
    reason it always did: importing `dotmac_kernel.db` builds the SQLAlchemy
    engine from `DATABASE_URL`, and `create_app` must stay importable without
    a database (the same reason those APIs are submodule-only in the public
    surface).

    Two failure modes, deliberately not conflated (ADR-0011, amended
    2026-08-20):

    **The store is unreachable** — connection refused, bad host, pool timeout.
    That yields NO errors rather than a false one: reading an unreachable
    database says nothing about whether a setting is configured, and reporting
    "not configured" for a connection failure would be fatal in production for
    the wrong reason. `validate_settings` already covers a missing
    `DATABASE_URL` itself, and `/health` stays DB-free by design, so liveness
    during a real outage is not this function's problem.

    **Anything else is a configuration defect** — a keyring/crypto failure, a
    missing column, a permission error, an integrity violation, a defect in the
    seed itself. Each of those used to be swallowed by one `except Exception`
    and logged as a warning, so a deployment whose encryption keys were
    unreadable started in production with required-setting validation silently
    skipped. A defect is now reported as an error, which the lifespan turns
    into a refusal to start in production and a warning elsewhere — the same
    treatment every other startup check gets.
    """
    from sqlalchemy.exc import InterfaceError, OperationalError
    from sqlalchemy.exc import TimeoutError as SQLTimeoutError

    from dotmac_kernel.session_runtime import resolve_database_runtime
    from dotmac_kernel.settings_resolver import (
        seed_settings_from_env,
        validate_required_settings,
    )

    try:
        with resolve_database_runtime().platform_session() as db:
            # Bootstrap first: a setting configured by environment variable is
            # turned into a real row here, so the check below sees it as
            # configured — and so it behaves like every other value from then
            # on. Env is never consulted at read time.
            seed_settings_from_env(db)
            db.commit()
            return validate_required_settings(db)
    except (OperationalError, InterfaceError, SQLTimeoutError) as exc:
        # Unreachable store only: connection-level failures and pool timeouts.
        # A missing table, a denied privilege or a constraint violation are
        # ProgrammingError/IntegrityError and fall through to the branch below.
        logger.warning("Required-setting validation skipped: %s", _defect_summary(exc))
        return []
    except Exception as exc:
        logger.error("Required-setting validation failed: %s", _defect_summary(exc))
        return [
            "required-setting validation could not run: "
            f"{_defect_summary(exc)}. This is a configuration defect, not an "
            "unreachable database — fix it rather than restarting."
        ]


def _validate_browser_document_runtime(active: bool) -> None:
    """Bound opt-in to the runtime whose request boundary covers response start."""
    if active and (
        getattr(fastapi, "__version__", None),
        getattr(starlette, "__version__", None),
    ) != ("0.140.13", "1.10.0"):
        raise ValueError(
            "browser document policies require FastAPI 0.140.13 and Starlette 1.10.0; "
            "other runtime pairs are not qualified for the response-start boundary"
        )


def _effective_route_contexts(app: FastAPI):
    """Yield served routes with their effective dependency trees.

    Delegates to :func:`dotmac_kernel.effective_routes.iter_effective_routes`,
    the one walker for FastAPI's 0.115 (materialized) and 0.140 (lazy
    ``_IncludedRouter``) representations of included routers.
    """
    return iter_effective_routes(app.routes)


def _referenced_codes(app: FastAPI, attr: str) -> list[tuple[str, str]]:
    """(route label, declared code) for every code a MOUNTED route references
    through a guard that stamps `attr` on its dependency callable.

    ONE walker for both declaration kinds — `PERMISSION_CODE_ATTR` (who may act)
    and `CAPABILITY_CODE_ATTR` (whether the tenant has the feature). The two are
    different decisions but the same discovery problem, and a second copy of
    this traversal would be one more place for the dependency-tree walk to drift.

    Scoped to this app's routes, not a process-wide tally of every guard ever
    imported: an assembly that imports a module's routers without mounting them
    must not be failed for a code it never exposes.
    """
    found: list[tuple[str, str]] = []
    for route in _effective_route_contexts(app):
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        codes: set[str] = set()
        stack = list(dependant.dependencies)
        while stack:
            dep = stack.pop()
            code = getattr(dep.call, attr, None)
            if isinstance(code, str):
                codes.add(code)
            stack.extend(dep.dependencies)
        methods = sorted(getattr(route, "methods", None) or {"?"})
        label = f"{'/'.join(methods)} {getattr(route, 'path', '?')}"
        found.extend((label, code) for code in sorted(codes))
    return found


def _product_startup_errors(spec: ProductAssemblySpec) -> list[str]:
    errors: list[str] = []
    if settings.is_production:
        for profile in spec.authentication_profiles:
            if profile.session is not None and not profile.session.secure_in_production:
                errors.append(
                    f"browser authentication profile {profile.code!r} must use "
                    "Secure cookies in production"
                )
    for check in spec.startup_checks:
        errors.extend(check())
    return errors


async def _run_product_startup_hooks(hooks: Sequence[StartupHook]) -> None:
    for hook in hooks:
        result = hook()
        if inspect.isawaitable(result):
            await result


def _referenced_permissions(app: FastAPI) -> list[tuple[str, str]]:
    """Permission codes referenced by this app's mounted routes."""
    return _referenced_codes(app, PERMISSION_CODE_ATTR)


def _referenced_capabilities(app: FastAPI) -> list[tuple[str, str]]:
    """Capability codes referenced by this app's mounted routes."""
    return _referenced_codes(app, CAPABILITY_CODE_ATTR)


def _refuse_unbound_runtime_requires(
    manifests: Sequence[AnyManifest],
    bindings: Sequence[PrerequisiteBinding],
) -> None:
    """Fail the BOOT when an enabled module calls a kernel facility this assembly
    cannot supply.

    `ModuleManifest.runtime_requires` is the stateless module's declaration that
    it CALLS a facility (`requires` orders migrations, which a stateless module
    has none of). Each entry is resolved through `ProductAssemblySpec.
    prerequisite_bindings`, the same binding table `requires` resolves through at
    migration time; no environment variable is read at app runtime. When
    bindings are ALSO installed process-wide (the migration environment, a test)
    and differ from the spec's, boot refuses: one answer per process.

    That an effect is bound is checked here; that the DATABASE has it is proven at
    migrate time by `require_runtime_prerequisites`.
    """
    supplied = {binding.prerequisite for binding in bindings}
    installed = installed_bindings()
    if bindings and installed and set(installed) != set(bindings):
        raise ModuleRegistryError(
            "the prerequisite bindings installed in this process differ from "
            "`ProductAssemblySpec.prerequisite_bindings` — one assembly, one "
            "answer to 'who supplies each effect'"
        )
    unbound = sorted(
        (str(getattr(manifest, "code", getattr(manifest, "name", "?"))), name)
        for manifest in manifests
        for name in getattr(manifest, "runtime_requires", ())
        if name not in supplied
    )
    if unbound:
        listed = ", ".join(f"{code} -> {name!r}" for code, name in unbound)
        raise ModuleRegistryError(
            "enabled module(s) call a kernel facility this assembly has not "
            f"bound a provider for: {listed} — add a PrerequisiteBinding for "
            "each effect to `ProductAssemblySpec.prerequisite_bindings`"
        )


def _validate_referenced_permissions(app: FastAPI, plan: PermissionPlan) -> None:
    """Fail the BOOT when a mounted route requires a permission no installed
    module declares. Without this a typo'd code is invisible until the first
    request reaches that route — and then denies it, which reads as a
    permissions bug rather than a declaration bug."""
    undeclared = [
        (label, code)
        for label, code in _referenced_permissions(app)
        if not plan.is_declared(code)
    ]
    if undeclared:
        listed = ", ".join(f"{label} -> {code!r}" for label, code in undeclared)
        raise UndeclaredPermissionError(
            f"route(s) require a permission code no installed module declares: "
            f"{listed} — declare it on the owning module's manifest "
            "(`permissions=(PermissionSpec(...),)`)"
        )


def _validate_referenced_capabilities(
    app: FastAPI, catalogue: CapabilityCatalogue
) -> None:
    """Fail the BOOT when a mounted route requires a capability no installed
    module declares (module control-plane directive step 4).

    Worse than the permission case if it were left to request time: an
    undeclared capability code makes `require_capability` raise for EVERY
    tenant, forever, on a route that looks correctly wired. That reads as "no
    one is entitled" — an operations problem someone would go looking for in the
    grant table — when it is really a typo in a declaration.
    """
    undeclared = [
        (label, code)
        for label, code in _referenced_capabilities(app)
        if not catalogue.is_declared(code)
    ]
    if undeclared:
        listed = ", ".join(f"{label} -> {code!r}" for label, code in undeclared)
        raise UndeclaredCapabilityError(
            f"route(s) require a capability code no installed module declares: "
            f"{listed} — declare it on the owning module's manifest "
            "(`capabilities=(...,)`)"
        )


def _normalized_application_code(raw: str) -> str | None:
    """Best-effort conversion of an assembly NAME into a source-application code.

    An assembly name is prose-ish by contract (`ProductAssemblySpec.name`), and
    plenty of real ones — `api-only-probe`, `dedicated-product` — differ from a
    code only in punctuation. Converting those is honest: it is still this
    application naming itself.

    Returns None rather than inventing something when the name cannot be made
    into a code (a single letter, an empty string). NOT installing a host
    identity is the correct outcome there: the process genuinely has not said
    who it is, `write_audit_event` says exactly that when something tries to
    record an unattributed event, and the fix is to set SOURCE_APPLICATION.
    Substituting `"app"` or `"system"` would turn a loud omission into a quiet
    wrong answer in the one column meant to be trustworthy.
    """
    candidate = re.sub(r"[^a-z0-9_]+", "_", raw.strip().lower()).strip("_")
    try:
        return validate_source_application(candidate)
    except InvalidSourceApplicationError:
        return None


def _install_attribution(spec: ProductAssemblySpec) -> None:
    """Install the accepted-peer registry and, when resolvable, the host identity.

    The host's own code is always in the accepted set. That is not a widening:
    "this deployment accepts attribution from itself" is what a host identity
    MEANS, and requiring an operator to also list it would make forgetting to
    a silent way to break every locally originated audit write.
    """
    host = settings.source_application.strip() or _normalized_application_code(
        spec.name
    )
    if host is not None and settings.source_application.strip():
        # An explicitly configured code is never normalized. A typo there must
        # fail at boot naming the variable, not be quietly reshaped into a
        # different application's name.
        validate_source_application(host)

    accepted = set(settings.accepted_source_application_set)
    if host is not None:
        accepted.add(host)
    install_source_applications(SourceApplicationRegistry(accepted))
    if host is not None:
        install_host_application(host)


def _install_profile_defaults(defaults: Mapping[str, object]) -> None:
    """Validate and install the assembly's declared setting defaults.

    Fails the boot rather than degrading. A deployment that declares a default
    is stating intent, and silently ignoring an unusable one would leave the
    settings screen showing a value nothing resolves to.
    """
    from dotmac_kernel.settings_resolver import (
        _check_against_spec,
        get_spec,
        install_setting_defaults,
    )

    for composite, value in defaults.items():
        domain, _, key = composite.partition("/")
        if not domain or not key:
            raise ValueError(
                f"setting default {composite!r} must be keyed '<domain>/<key>'"
            )
        try:
            spec = get_spec(SettingDomain(domain), key)
        except KeyError:
            raise ValueError(
                f"the deployment declares a default for {composite!r}, which no "
                "installed module declares as a setting. A profile supplies "
                "ANSWERS; it cannot introduce a question."
            ) from None
        if value is not None:
            _, error = _check_against_spec(spec, value)
            if error is not None:
                raise ValueError(
                    f"the deployment's default for {composite!r} is rejected by "
                    f"its own spec ({error})"
                )
    install_setting_defaults(defaults)


_RESERVED_SURFACE_ROOTS: Final[tuple[str, ...]] = (
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/static",
    "/api",
)
# A module's JSON `api_routers` may legitimately live under `/api` (and under
# `/health/...`, e.g. a product readiness probe next to the kernel's exact
# `/health`); the exact-twin check already refuses a module taking `/health`
# itself. These subtrees belong to the kernel and may not be entered.
_RESERVED_API_ROOTS: Final[tuple[str, ...]] = (
    "/docs",
    "/redoc",
    "/openapi.json",
    "/static",
)


def _note_absent_surface_selection(name: str, *, production: bool) -> None:
    """`surface_selection=None` is a development convenience only: fatal in
    production (the assembly must say what it serves), a warning elsewhere."""
    if production:
        raise ValueError(
            f"ProductAssemblySpec {name!r} sets no surface_selection: in "
            "production every assembly must state which module API routers and "
            "web surfaces it serves (use SELECT_ALL to say 'everything' "
            "explicitly)"
        )
    logger.warning(
        "ProductAssemblySpec %r sets no surface_selection: every enabled "
        "module's API routers and web surfaces are mounted (compatibility "
        "mode; fatal in production). Declare an explicit selection.",
        name,
    )


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(f"{root}/")


def _dependant_calls(dependant: object) -> Iterator[object]:
    for sub in getattr(dependant, "dependencies", ()):
        yield getattr(sub, "call", None)
        yield from _dependant_calls(sub)


def _platform_first_segment(path: str) -> str | None:
    """The first path segment after ``/platform`` (``None`` when absent)."""
    rest = path[len("/platform") :].lstrip("/")
    return rest.split("/", 1)[0] if rest else None


def _module_api_keys(manifests: Sequence[object]) -> dict[tuple[str, str], str]:
    """``(method, path) -> module code`` for every module ``api_routers`` route.
    A module router may hold only FastAPI routes: a plain Starlette ``Route``
    (``add_route``) or ``Mount`` is copied by ``include_router`` yet invisible to
    every route-composition check, so it is refused here."""
    keys: dict[tuple[str, str], str] = {}
    for manifest in manifests:
        code = manifest.code  # type: ignore[attr-defined]
        for router in manifest.api_routers:  # type: ignore[attr-defined]
            for route in iter_effective_routes(router.routes):
                if isinstance(route.original, APIWebSocketRoute):
                    continue
                if not isinstance(route.original, APIRoute):
                    raise ValueError(
                        f"module {code!r}: module api_routers may contain only "
                        f"FastAPI APIRoutes, found {type(route.original).__name__} "
                        f"{route.path or '?'!r}"
                    )
                for method in route.methods or ():
                    keys[(method, route.path)] = code
    return keys


def _validate_route_collisions(
    app: FastAPI,
    *,
    platform_enabled: bool,
    exempt_prefixes: Sequence[str],
    built_in_prefixes: Sequence[str],
    module_api_keys: Mapping[tuple[str, str], str],
    platform_api_modules: Set[str] = frozenset(),
) -> None:
    """Refuse silent shadowing across the whole composed app.

    After every mount: (1) no two routes share a ``(method, path shape)`` -
    Starlette resolves such twins by first match, so one silently shadows the
    other; (2) no composed browser surface route sits under a reserved root
    (health, docs, static, ``/api``, and ``/platform`` when the platform surface
    is enabled); (3) no module ``api_routers`` route enters a kernel-owned
    subtree (docs, redoc, openapi.json, static, and ``/platform`` when enabled;
    ``/api/...`` and ``/health/...`` stay open to module APIs), whatever its
    route name; a module API route may not be named ``web:...``. ``/platform`` is
    the operator plane: a module API enters it only when the assembly lists the
    module in ``platform_api_modules``, every such route carries
    ``require_platform_admin`` (matched by identity) and starts with a static
    first segment the kernel's own platform routes do not use. Under a ``/``
    facet the facet prefix no longer shields module routes. Contract-1 and
    kernel built-in surfaces are exempt from (2) by their registered flags
    (``exempt_prefixes``), not by anything in a route name.
    """
    reserved = _RESERVED_SURFACE_ROOTS + (("/platform",) if platform_enabled else ())
    api_reserved = _RESERVED_API_ROOTS + (("/platform",) if platform_enabled else ())
    exempt = tuple(exempt_prefixes)
    built_in = tuple(built_in_prefixes)
    seen: dict[tuple[str, str], str] = {}
    problems: list[str] = []
    # First segments under /platform used by routes the kernel itself mounted.
    kernel_segments: set[str | None] = set()
    # The EFFECTIVE route set: FastAPI 0.140 keeps included routers lazy, so a
    # bare ``app.routes`` walk would see none of their routes.
    api_routes = [
        route
        for route in iter_effective_routes(app.routes)
        if isinstance(route.original, APIRoute)
    ]
    for route in api_routes:
        if not any(
            (method, route.path) in module_api_keys for method in route.methods or ()
        ):
            if _under(route.path, "/platform"):
                kernel_segments.add(_platform_first_segment(route.path))
    for route in api_routes:
        shape = _route_shape(route.path)
        for method in sorted(route.methods or set()):
            key = (method, shape)
            if key in seen:
                problems.append(
                    f"{method} {route.path} is mounted twice ({seen[key]!r} and "
                    f"{route.name!r})"
                )
            else:
                seen[key] = route.name
        owners = {
            module_api_keys[(method, route.path)]
            for method in (route.methods or ())
            if (method, route.path) in module_api_keys
        }
        if owners:
            if route.name.startswith("web:"):
                problems.append(
                    f"module API route {route.path} ({route.name!r}) is named "
                    "like a browser surface route"
                )
            if any(
                _under(route.path, root) for root in api_reserved if root != "/platform"
            ):
                problems.append(
                    f"module API route {route.path} ({route.name!r}) is under a "
                    "kernel-owned root"
                )
            if platform_enabled and _under(route.path, "/platform"):
                segment = _platform_first_segment(route.path)
                if not owners <= set(platform_api_modules):
                    problems.append(
                        f"module API route {route.path} ({route.name!r}) is under "
                        "/platform, which only modules listed in "
                        "platform_api_modules may use"
                    )
                elif require_platform_admin not in set(
                    _dependant_calls(route.dependant)
                ):
                    problems.append(
                        f"module API route {route.path} ({route.name!r}) is under "
                        "/platform without require_platform_admin"
                    )
                elif segment is None or "{" in segment or segment in kernel_segments:
                    problems.append(
                        f"module API route {route.path} ({route.name!r}) is under "
                        "/platform but does not start with a static segment the "
                        "kernel's platform routes leave free"
                    )
        elif route.name.startswith("web:"):
            # Legacy (contract-1) surfaces predate the reserved-root rule, but
            # not for `/platform`: only the kernel's built-in surface is exempt
            # there, so a module's web router cannot capture operator routes.
            if any(
                _under(route.path, root)
                and not route.name.startswith(
                    built_in if root == "/platform" else exempt
                )
                for root in reserved
            ):
                problems.append(
                    f"surface route {route.path} ({route.name!r}) is under a "
                    "reserved root"
                )
    if problems:
        raise ValueError(
            "route composition refused: " + "; ".join(sorted(set(problems)))
        )


def create_app(spec: ProductAssemblySpec) -> FastAPI:
    """Compose a FastAPI application for `spec`. Behavior is identical to the
    pre-Task-3 `app/main.py` when given the reference spec; the spec's
    `assembly_template_dir`/`assembly_static_dir` add assembly-over-kernel
    overrides, and `disabled_modules`/`web_enabled` drive the surface.

    `spec.modules` is validated into a `ModuleRegistry` first and mounted in its
    deterministic startup order. For modules declaring no dependencies (every
    `FeatureManifest` today) that order is exactly the declaration order, so
    adding the registry does not move a single route.

    Raises `dotmac_kernel.modules.ModuleRegistryError` (a `ValueError`) if the
    module set is incoherent."""
    # FIRST, before anything else can read it: seal this process's database
    # runtime binding (kernel-runtime-composition-seam). A spec declaring
    # `database_runtime` makes every kernel-owned path — the startup checks
    # below, `dotmac_kernel.deps`, `middleware.tenant`, a machine-key
    # dependency — resolve through THAT instance instead of the reference
    # assembly's `dotmac_kernel.db.runtime`. A spec declaring none binds
    # nothing: `resolve_database_runtime()` then falls back to the reference
    # assembly, unchanged from before this seam existed.
    #
    # `require_database_runtime=True` with no `database_runtime` set is a
    # MISSED BINDING, not "use the reference runtime" — refuse here, before
    # `dotmac_kernel.db` could ever be imported for this deployment, naming
    # exactly what is missing rather than silently defaulting around it. This
    # is a plain attribute check on `spec`, not a bind attempt, so it costs
    # nothing and touches no database either way.
    #
    # `bind_database_runtime` itself is ONE PROCESS, ONE BINDING: reinstalling
    # the identical runtime (the common case — a test harness or a WSGI
    # pre-fork worker calling `create_app` more than once with the same spec)
    # is idempotent; a DIFFERENT runtime, or weakening an already-required
    # binding, refuses rather than silently clobbering whatever the process
    # already sealed. There is no per-`create_app`-call reset: a second,
    # genuinely different application in this process is a configuration
    # conflict this seam surfaces, not a switch it performs quietly.
    from dotmac_kernel.session_runtime import bind_database_runtime

    if spec.database_runtime is None and spec.require_database_runtime:
        raise RuntimeError(
            f"product assembly {spec.name!r} declares require_database_runtime=True "
            "but supplies no database_runtime. Falling back to the reference "
            "assembly's dotmac_kernel.db.runtime is refused for this deployment "
            "— set ProductAssemblySpec.database_runtime."
        )
    if spec.database_runtime is not None:
        bind_database_runtime(
            spec.database_runtime, required=spec.require_database_runtime
        )

    setup_logging()

    disabled = set(spec.disabled_modules)
    web_enabled = spec.web_enabled

    # VALIDATE BEFORE ANYTHING IS MOUNTED (module control-plane directive step
    # 2). Construction of the registry IS the validation — unique codes,
    # supported contract versions, installed dependencies, no cycles — and
    # `enabled_order` additionally proves every enabled module's dependencies
    # are themselves enabled in THIS deployment. Any of those failing raises a
    # `ModuleRegistryError` here, before a single route exists, rather than
    # surfacing as a mystery 500 later.
    registry = ModuleRegistry(spec.modules)
    manifests = list(registry.startup_order())
    enabled_manifests = list(registry.enabled_order(disabled))
    # Facility use is not a surface: refuse an unbound `runtime_requires` on the
    # ENABLED set BEFORE surface selection strips anything.
    _refuse_unbound_runtime_requires(enabled_manifests, spec.prerequisite_bindings)

    unknown_platform_api = sorted(
        set(spec.platform_api_modules) - {manifest.code for manifest in manifests}
    )
    if unknown_platform_api:
        raise ValueError(
            "ProductAssemblySpec.platform_api_modules names modules that are not "
            f"installed: {', '.join(unknown_platform_api)}"
        )
    # Assembly surface selection (fail-closed). Validated against every
    # INSTALLED manifest so an entry naming an absent module/surface refuses
    # the boot; applied to the enabled set so an unselected API router set or
    # web surface is never mounted. None = pre-selection compatibility mode,
    # allowed in development only.
    if spec.surface_selection is not None:
        spec.surface_selection.validate_against(manifests)
        not_selected = spec.surface_selection.unselected(enabled_manifests)
        if not_selected:
            logger.info(
                "Surfaces declared but not selected: %s", ", ".join(not_selected)
            )
        enabled_manifests = spec.surface_selection.apply(enabled_manifests)
    else:
        _note_absent_surface_selection(spec.name, production=settings.is_production)
    logger.info(
        "Module startup order (%d of %d enabled): %s",
        len(enabled_manifests),
        len(manifests),
        ", ".join(f"{m.code}@{m.version}" for m in enabled_manifests) or "(none)",
    )

    # Process-active declaration catalogues (module control-plane step 3), built
    # from the INSTALLED set — not the enabled subset: disabling a module must
    # not turn a real permission code or audit action into an undeclared one for
    # whatever is still running. Installed BEFORE anything is mounted, because
    # both are read at request/write time by code the mount produces.
    permission_catalogue = PermissionCatalogue.from_manifests(manifests)
    install_permissions(permission_catalogue)
    # Storage-neutral and READ-ONLY. Product migrations may diff this plan
    # against their own persistence schema; application startup never writes,
    # creates a role, reactivates a permission, or changes authorization.
    permission_plan = PermissionPlan.from_manifests(
        manifests,
        spec.role_grant_profiles,
        spec.role_definitions,
    )
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    # Attribution: which applications this deployment accepts, and which one it
    # IS. Installed with the other declaration catalogues and for the same
    # reason — both are read at request/write time by code the mount produces —
    # but sourced from CONFIGURATION rather than from manifests, because a peer
    # application is a fact about the deployment's topology and not something
    # any composed module owns. See `dotmac_kernel.source_applications`.
    _install_attribution(spec)
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(manifests))
    # Capabilities join them (step 4). Same installed-not-enabled rule, and the
    # same reason it matters more here: a tenant's entitlement GRANT references a
    # capability code and outlives any deployment's enabled set, so a disabled
    # module must not make an existing grant unexplainable.
    capability_catalogue = CapabilityCatalogue.from_manifests(manifests)
    install_capabilities(capability_catalogue)

    effective_facets = tuple(spec.web_facets) if web_enabled else ()
    effective_profiles = tuple(spec.authentication_profiles) if web_enabled else ()
    effective_ui_contract_version = spec.ui_contract_version if web_enabled else None
    platform_facet_declared = any(
        facet.code == "platform_admin" for facet in effective_facets
    )
    platform_web_enabled = web_enabled and spec.platform_surface_enabled
    if platform_web_enabled and not platform_facet_declared:
        # Before facet composition, ``platform_surface_enabled=True`` mounted
        # the kernel's secured platform UI for every HTML assembly. Preserve
        # that exact audience and guard during the migration window. Unlike the
        # forbidden staff fallback, this profile does not invent authorization:
        # its provider is the existing platform-admin identity boundary.
        effective_facets = (*effective_facets, _PLATFORM_COMPATIBILITY_FACET)
        effective_profiles = (
            *effective_profiles,
            _PLATFORM_COMPATIBILITY_PROFILE,
        )
        if effective_ui_contract_version is None:
            effective_ui_contract_version = 1
    surface_registry = WebSurfaceRegistry(
        manifests=enabled_manifests if web_enabled else (),
        facets=effective_facets,
        authentication_profiles=effective_profiles,
        browser_capabilities=spec.browser_capabilities if web_enabled else (),
        browser_document_policies=spec.browser_document_policies if web_enabled else (),
        ui_contract_version=effective_ui_contract_version,
        built_in_surfaces=(
            (("kernel_platform", PLATFORM_WEB_SURFACE),) if platform_web_enabled else ()
        ),
    )
    _validate_browser_document_runtime(bool(surface_registry.browser_document_policies))
    if (
        surface_registry.browser_document_policies
        and not settings.security_headers_enabled
    ):
        raise ValueError(
            "browser document policies require the Kernel security-header writer "
            "to be enabled"
        )
    for facet in surface_registry.facets:
        if facet.admission_permission is not None:
            permission_catalogue.require(facet.admission_permission)
    # Feature flags (step 5). Same installed-not-enabled rule: an override row
    # references a flag code and outlives any deployment's enabled set.
    install_flags(FlagCatalogue.from_manifests(manifests))
    # Setting domains. Same installed-not-enabled rule: a stored setting row
    # references a domain and outlives any deployment's enabled set.
    install_setting_domains(SettingDomainRegistry.from_manifests(manifests))
    # Setting value types: the kernel's built-ins plus any a module declares.
    install_setting_value_types(SettingValueTypeRegistry.from_manifests(manifests))
    # Scope kinds: the kernel's platform/tenant plus any level a module adds.
    install_scope_kinds(ScopeKindRegistry.from_manifests(manifests))
    # The deployment's declared defaults. Validated against the specs BEFORE
    # installation: a default for a key nothing declares is how settings with
    # no reader appear, and a default its own spec rejects would resolve to the
    # module fallback anyway while looking configured on the settings screen.
    _install_profile_defaults(spec.setting_defaults)

    # Contract-v2 surface state is request-scoped. Reset the contract-v1 Jinja
    # fallback so a second app in the same process cannot inherit another
    # assembly's navigation or stylesheet cascade; `render()` injects the real
    # values from SurfaceContext on every composed browser request.
    install_surface_globals((), set(), False)
    install_stylesheets(())

    # Template precedence, most specific first: the assembly's own directory,
    # then installed packages' (an installable module's admin screens, a
    # packaged theme), then the kernel's. Called UNCONDITIONALLY — passing an
    # empty composition resets to kernel-only, so a second `create_app` in one
    # process cannot inherit a previous spec's override.
    compose_templates(
        assembly_dir=spec.assembly_template_dir,
        packaged_dirs=spec.packaged_template_dirs,
        namespaced_dirs={
            package.namespace: package.root
            for package in surface_registry.template_packages
        },
    )
    validate_template_names(
        tuple(facet.shell.qualified_name for facet in surface_registry.facets)
    )

    # Built HERE, while the application is constructed, so a production process
    # configured for an unusable anonymous-route store never starts rather than
    # discovering it on the first login attempt.
    anonymous_rate_limit = build_anonymous_rate_limit(settings)
    if anonymous_rate_limit is not None and spec.request_evidence is None:
        message = (
            "anonymous rate limit is keyed on the transport peer: this assembly "
            "declares no request_evidence, so behind a reverse proxy every "
            "anonymous caller shares the proxy's bucket. Declare a "
            "RequestEvidenceConfigurationV1 with the trusted proxies."
        )
        if settings.is_production:
            raise AnonymousRateLimitConfigurationError(message)
        logger.warning(message)

    @asynccontextmanager
    async def lifespan(app_: FastAPI):
        for err in validate_settings(settings):
            if settings.is_production:
                raise RuntimeError(f"Configuration error: {err}")
            logger.warning("Config: %s", err)
        for err in _product_startup_errors(spec):
            if settings.is_production:
                raise RuntimeError(f"Product configuration error: {err}")
            logger.warning("Product config: %s", err)
        if anonymous_rate_limit is not None:
            # Against the FINISHED route table: a rule that matches no route
            # silently never limits, so production refuses to start with one.
            for err in anonymous_rate_limit_route_errors(
                anonymous_rate_limit[0], app_.routes
            ):
                if settings.is_production:
                    raise AnonymousRateLimitConfigurationError(err)
                logger.warning("Anonymous rate limit: %s", err)
        await _run_product_startup_hooks(spec.startup_hooks)
        if settings.seed_on_startup:
            await _run_enabled_seeds(enabled_manifests, disabled)
        for err in await asyncio.to_thread(_required_setting_errors):
            if settings.is_production:
                raise RuntimeError(f"Configuration error: {err}")
            logger.warning("Config: %s", err)
        # After the seeds, so a deployment that seeds its first tenant on boot
        # is counted once that has happened rather than before it.
        for err in await asyncio.to_thread(_tenancy_errors):
            if settings.is_production:
                raise RuntimeError(f"Tenancy error: {err}")
            logger.warning("Tenancy: %s", err)
        yield

    # Who may read this assembly's API documentation is DECLARED, never
    # inherited. FastAPI mounts /docs, /docs/oauth2-redirect, /redoc and
    # /openapi.json by default; this factory used to pass none of the four
    # suppression arguments, so every assembly over this kernel served a
    # complete unauthenticated description of its own API.
    #
    # Refusing an absent policy is the load-bearing half. A default here would
    # be a kernel-chosen exposure nobody declared -- exactly the inheritance
    # being repaired -- and it would be chosen by the party with the least
    # information about where the deployment sits.
    if spec.api_documentation is None:
        raise RuntimeError(
            f"product assembly {spec.name!r} declares no api_documentation "
            "policy. FastAPI publishes /docs, /redoc and /openapi.json by "
            "default, so there is no safe fallback for the kernel to choose: "
            "set ProductAssemblySpec.api_documentation, e.g. "
            "environment_api_documentation_policy() to resolve it from "
            "ENVIRONMENT (which fails closed to production)"
        )
    documentation_policy = spec.api_documentation

    app = FastAPI(
        title=spec.name,
        lifespan=lifespan,
        **documentation_arguments(documentation_policy),
    )
    # FastAPI can only mount the document unguarded, so a bearer-protected
    # document is suppressed above and mounted here behind the platform guard.
    # Nothing is deleted: the guarded route is the only one that ever exists.
    if documentation_policy.document is DocumentationExposure.PLATFORM_BEARER:
        mount_bearer_protected_document(app)

    # Installed-module inventory for health/diagnostics consumers. The kernel
    # exposes the CONTRACT on app state, not an endpoint: public `/health` below
    # is liveness only and must disclose nothing about what is installed, and an
    # authenticated platform diagnostics surface is the control plane's own
    # step. A product composes `inventory_payload()` into whichever surface its
    # deployment profile permits.
    app.state.module_registry = registry
    app.state.module_inventory = registry.inventory(disabled)
    app.state.permission_plan = permission_plan
    # Request-scoped by construction: read through `request.app.state`, never a
    # process global, so two composed apps in one process keep their own.
    app.state.status_vocabulary_registry = StatusVocabularyRegistry.from_manifests(
        manifests
    )

    # FastAPI/Starlette runs the LAST added middleware first — order preserved
    # from the reference app (innermost CSRF → outermost SecurityHeaders).
    app.add_middleware(
        CSRFMiddleware,
        enabled=settings.csrf_enabled,
        secret=settings.csrf_secret,
        production=settings.is_production,
        max_age_seconds=settings.csrf_token_ttl_seconds,
        session_cookie_names=surface_registry.session_cookie_names,
    )
    app.add_middleware(
        RateLimitMiddleware,
        enabled=settings.rate_limit_enabled,
        requests=settings.rate_limit_requests,
        window_seconds=settings.rate_limit_window_seconds,
        max_keys=settings.rate_limit_max_keys,
        anonymous_policy=(
            anonymous_rate_limit[0] if anonymous_rate_limit is not None else None
        ),
        anonymous_store=(
            anonymous_rate_limit[1] if anonymous_rate_limit is not None else None
        ),
        production=settings.is_production,
    )
    if spec.request_evidence is not None:
        # Inside the tenant resolver's BaseHTTPMiddleware task boundary, so
        # the snapshot observes actor binds in downstream async dependencies.
        app.add_middleware(_RequestEvidenceSnapshotMiddleware)
    app.add_middleware(TenantResolverMiddleware)
    if settings.trusted_hosts:
        hosts = [h.strip() for h in settings.trusted_hosts.split(",") if h.strip()]
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    if spec.request_evidence is None:
        app.add_middleware(
            ObservabilityMiddleware,
            trust_inbound_request_id=settings.trust_inbound_request_id,
        )
    else:
        app.add_middleware(RequestEvidenceObserverMiddleware)
        app.add_middleware(
            RequestEvidenceContextV1,
            trusted_proxies=spec.request_evidence.trusted_proxies,
        )
    configured_csp = (
        settings.content_security_policy or spec.security_policy.content_security_policy
    )
    # Validate synchronously during construction. Starlette instantiates its
    # middleware stack lazily, which is too late for a security-policy error:
    # the first production request must not be the CSP configuration canary.
    _validate_content_security_policy_override(
        configured_csp, surface_registry.browser_security_requirements
    )
    compiled_document_policies = _compile_browser_document_policies(
        configured_csp
        or compose_content_security_policy(
            surface_registry.browser_security_requirements
        ),
        surface_registry.browser_document_policies,
    )
    # OUTERMOST: security headers + CSP on every response.
    app.add_middleware(
        SecurityHeadersMiddleware,
        enabled=settings.security_headers_enabled,
        content_security_policy=configured_csp,
        browser_document_policies=compiled_document_policies,
        browser_security_requirements=(surface_registry.browser_security_requirements),
        cross_origin_opener_policy=(spec.security_policy.cross_origin_opener_policy),
        cross_origin_resource_policy=(
            spec.security_policy.cross_origin_resource_policy
        ),
    )

    register_error_handlers(app)

    # Static mount — first match wins, most specific authority first: the
    # assembly's own dir (Task 3A static override), then any installed
    # presentation package's packaged static (U1), then the kernel's. A product
    # can therefore shadow one file from a shipped design system without
    # vendoring the rest of it. Absent in API-only mode (web_enabled=False),
    # exactly like the reference app.
    if web_enabled:
        for package in surface_registry.static_packages:
            app.mount(
                f"/static/{package.namespace}",
                StaticFiles(directory=str(package.root)),
                name=f"static:{package.namespace}",
            )
        static: StaticFiles
        layers = [
            str(directory)
            for directory in (
                spec.assembly_static_dir,
                *spec.packaged_static_dirs,
            )
            if directory is not None
        ]
        if layers:
            static = LayeredStaticFiles([*layers, str(static_dir())])
        else:
            static = StaticFiles(directory=str(static_dir()))
        app.mount("/static", static, name="static")

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness — does not touch DB."""
        return {"status": "ok"}

    # Platform auth mounts DIRECTLY (not a feature manifest) — the platform
    # control plane must exist even with every feature disabled.
    if spec.platform_surface_enabled:
        app.include_router(platform_auth_router)
    module_api_keys = _module_api_keys(enabled_manifests)
    mount_features(
        app,
        manifests=enabled_manifests,
        disabled=disabled,
        web_enabled=False,
    )

    if web_enabled:
        mount_web_surfaces(
            app,
            registry=surface_registry,
            enabled_modules=frozenset(manifest.code for manifest in enabled_manifests),
            stylesheets=tuple(spec.stylesheets),
        )

    _validate_route_collisions(
        app,
        platform_enabled=spec.platform_surface_enabled,
        exempt_prefixes=surface_registry.exempt_route_name_prefixes,
        built_in_prefixes=surface_registry.built_in_route_name_prefixes,
        module_api_keys=module_api_keys,
        platform_api_modules=spec.platform_api_modules,
    )

    # Inspect the effective, post-include dependency tree (including lazy
    # FastAPI route contexts). An earlier parent/global yield dependency would
    # finalize outside our exception guard, so fail construction rather than
    # assuming include_router preserved the required lifecycle boundary.
    for binding in surface_registry.browser_document_policies:
        routes = [
            route
            for route in _effective_route_contexts(app)
            if getattr(route, "name", None) == binding.qualified_route
        ]
        dependencies = (
            getattr(getattr(routes[0], "dependant", None), "dependencies", ())
            if len(routes) == 1
            else ()
        )
        first = dependencies[0] if dependencies else None
        first_dependencies: object = getattr(first, "dependencies", ())
        if (
            first is None
            or getattr(getattr(first, "call", None), "_dotmac_document_lifecycle", None)
            is not binding
            or first_dependencies
            or getattr(first, "scope", None) != "request"
        ):
            raise ValueError(
                "browser document lifecycle guard must be the first "
                "effective dependency in request scope"
            )

    # AFTER mounting: every route that now exists must reference only declared
    # permission codes. Fails the boot, before the app is ever returned.
    _validate_referenced_permissions(app, permission_plan)
    _validate_referenced_capabilities(app, capability_catalogue)
    # The arguments above are what the assembly MEANT; this reads what it
    # actually serves, after every router is mounted. A policy nobody applied
    # fails here just as loudly as a policy applied wrongly, and a later
    # `include_router` that re-introduces a documentation path is caught.
    documentation_violations = audit_api_documentation(app, documentation_policy)
    if documentation_violations:
        raise ApiDocumentationPolicyViolation(
            f"product assembly {spec.name!r} serves API documentation its "
            "declared policy forbids: " + "; ".join(documentation_violations)
        )

    return app


__all__ = ["LayeredStaticFiles", "create_app"]
