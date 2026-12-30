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
import os
from collections.abc import Iterator, Mapping, Sequence, Set
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final
from urllib.parse import parse_qs

import fastapi
import starlette
from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.routing import WebSocketRoute
from starlette.types import Scope

from dotmac_kernel import (  # noqa: F401  (own kinds)
    given_up,
    party_held,
    places,
    record_kinds,
    regions,
)
from dotmac_kernel import map_settings as _map_settings  # noqa: F401  (declares)
from dotmac_kernel.access_links import check_link_purposes, settings_of_uncomposed
from dotmac_kernel.action_preview import unaudited_previews
from dotmac_kernel.api_documentation import (
    ApiDocumentationPolicyViolation,
    DocumentationExposure,
    audit_api_documentation,
    documentation_arguments,
    mount_bearer_protected_document,
)
from dotmac_kernel.asked_actions import check_all as check_asked
from dotmac_kernel._router_starts import start_side_by_side
from dotmac_kernel.assembly import ProductAssemblySpec, StartupHook
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.audit_columns import check_copies
from dotmac_kernel.audit_record import refuse_unrecorded_cascades
from dotmac_kernel.booking import settle_ledger
from dotmac_kernel.brand_identity import (
    log_ignored_legacy_sources,
    validate_brand_source,
)
from dotmac_kernel.capabilities import (
    CAPABILITY_CODE_ATTR,
    CapabilityCatalogue,
    UndeclaredCapabilityError,
    install_capabilities,
)
from dotmac_kernel.commands import grounded_commands
from dotmac_kernel.config import (
    keep_production,
    resolve_own_mail,
    resolve_production,
    settings,
    validate_attached_settings,
    validate_settings,
)
from dotmac_kernel.contributions import check_lets_see, install_contributions
from dotmac_kernel.database_errors import install_database_error_cleaning
from dotmac_kernel.doctype import check_kinds, kind_permissions
from dotmac_kernel.doctype_resource import check_narrowed_links, unanswered_switches
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.exceptions import StartRefused
from dotmac_kernel.features import mount_features
from dotmac_kernel.flags import FlagCatalogue, install_flags
from dotmac_kernel.jobs import install_jobs
from dotmac_kernel.lists import (
    ACTION_WORDS,
    DEFAULT_FIGURE_LEVELS,
    FIELD_ERROR_WORDS,
    LIST_SLOT_ATTR,
    validate_list_slots,
    validate_lists,
)
from dotmac_kernel.locked_reads import install_fresh_locked_reads
from dotmac_kernel.logging import setup_attached_logging, setup_logging
from dotmac_kernel.machine_auth import (
    KeyRight,
    hold_installation_secrets,
    install_key_rights,
)
from dotmac_kernel.middleware.csrf import (
    CSRF_PROTECTED_ATTR,
    CSRFMiddleware,
    require_csrf,
)
from dotmac_kernel.middleware.observability import (
    ObservabilityMiddleware,
    RequestEvidenceObserverMiddleware,
    _RequestEvidenceSnapshotMiddleware,
)
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptLimit,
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
from dotmac_kernel.models import Base
from dotmac_kernel.modules import AnyManifest, ModuleRegistry, ModuleRegistryError
from dotmac_kernel.money_checks import refuse_unknown
from dotmac_kernel.monitoring import setup_monitoring
from dotmac_kernel.monitoring.schema import SchemaCheck
from dotmac_kernel.needed_ports import check_ports
from dotmac_kernel.needs_net import install_net
from dotmac_kernel.never_out import check_never_out
from dotmac_kernel.open_pages import (
    OpenPagesMiddleware,
    Table,
    check_open_pages,
)
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from dotmac_kernel.outside_switches import with_switch_page
from dotmac_kernel.page_addresses import set_sign_in_pages, unanswered_pages
from dotmac_kernel.page_types import gathered
from dotmac_kernel.permission_provisioning import PermissionPlan, catalogue_of_assembly
from dotmac_kernel.permissions import (
    PERMISSION_CODE_ATTR,
    PermissionCatalogue,
    UndeclaredPermissionError,
    install_permissions,
)
from dotmac_kernel.person_now import install_person_source
from dotmac_kernel.platform_auth import (
    PLATFORM_COOKIE,
    PLATFORM_COOKIE_AUTHENTICATION,
    platform_auth_router,
    require_platform_admin,
    require_platform_web_auth,
)
from dotmac_kernel.platform_web import PLATFORM_WEB_SURFACE
from dotmac_kernel.portal_auth import PORTAL_SIGNIN_SURFACE, PortalSource
from dotmac_kernel.prerequisites import PrerequisiteBinding, installed_bindings
from dotmac_kernel.public_routes import (
    RESERVED_ROOTS as RESERVED_PUBLIC_ROOTS,
)
from dotmac_kernel.public_routes import (
    PublicRoutesAddressMiddleware,
    PublicRoutesTenantMiddleware,
    mount_public_routes,
    new_limiter,
    plan_public_routes,
    verify_public_routes,
)
from dotmac_kernel.record_actions import (
    check_bulk,
    check_even_off,
    check_given,
    check_statuses,
    has_own,
    wired_commands,
)
from dotmac_kernel.record_numbers import check_numbers
from dotmac_kernel.record_own_fields import set_money_rows
from dotmac_kernel.records import (
    RECORD_PAGE_HANDLER_ATTR,
    RECORD_SLOT_ATTR,
    install_record_register,
    validate_record_slots,
    validate_records,
)
from dotmac_kernel.request_evidence import RequestEvidenceContextV1
from dotmac_kernel.request_session_checks import (
    check_fastapi_supported,
    check_route_sessions,
    run_save_timing_probe,
)
from dotmac_kernel.route_guards import may_answer_under, unguarded_routes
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
from dotmac_kernel.settings_pages import (
    merge_settings_groups,
    validate_settings_pages,
)
from dotmac_kernel.settings_resolver import all_specs
from dotmac_kernel.signed_in import HEADER_AUTHENTICATED_ATTR, READ_METHODS
from dotmac_kernel.source_applications import (
    declare_application,
    declare_command_application,
)
from dotmac_kernel.status_vocabulary import StatusVocabularyRegistry
from dotmac_kernel.templating import (
    compose_static,
    compose_templates,
    file_version,
    install_stylesheets,
    install_surface_globals,
    static_dir,
    validate_template_names,
)
from dotmac_kernel.viewer_rights import unnamed_rights
from dotmac_kernel.web_deps import require_web_party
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
    qualified_route_name,
)
from dotmac_kernel.wording import ColumnSpec, WordingRegistry, register_wording_specs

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


class VersionedStaticFiles(StaticFiles):
    """Static files with a cache rule.

    Kept for a year only when the link names the version of the bytes being SENT:
    during a release a new page can reach an old server, and old bytes stored
    under the new link would stay for that year. Any other version revalidates
    (`no-cache`: asks again, 304 when unchanged), and a link with no version is
    kept for `unversioned_max_age` seconds. The version is hashed from the file
    Starlette already resolved, so a request cannot choose what is hashed.
    """

    unversioned_max_age = 3600

    def file_response(
        self,
        full_path: Any,
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        query = parse_qs(scope.get("query_string", b""), keep_blank_values=True)
        asked = query.get(b"v")
        if asked is None:
            rule = f"public, max-age={self.unversioned_max_age}"
        elif asked == [file_version(os.path.realpath(full_path)).encode()]:
            rule = "public, max-age=31536000, immutable"
        else:
            rule = "no-cache"
        response.headers["Cache-Control"] = rule
        return response


class LayeredStaticFiles(VersionedStaticFiles):
    """Serve from an ordered list of directories, first match wins — so an
    assembly's own static file shadows the kernel's same-named one while
    un-overridden assets still come from the packaged kernel static."""

    def __init__(self, directories: Sequence[str]) -> None:
        super().__init__(directory=directories[0], check_dir=False)
        self.all_directories = list(directories)


def _shells_off(manifests: Sequence[AnyManifest], off: Set[str]) -> frozenset[str]:
    """The template namespaces only switched-off modules bring."""
    gone: set[str] = set()
    here: set[str] = set()
    for manifest in manifests:
        for surface in getattr(manifest, "web_surfaces", ()):
            if surface.templates is not None:
                found = gone if manifest.name in off else here
                found.add(surface.templates.namespace)
    return frozenset(gone - here)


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

    The same `resolve_single_tenant` a worker or script calls. An unreadable
    database is an error like any other: a deployment that cannot prove it
    holds one tenant does not start. The one exception: a deployment that says
    nothing about tenancy and has no organisation yet starts, unbound, so that
    its first can be made.
    """
    from dotmac_kernel.config import settings as _settings

    if _settings.tenancy != "single":
        return []

    from dotmac_kernel.tenancy import (
        NoTenant,
        SingleTenantError,
        resolve_single_tenant,
    )

    try:
        resolve_single_tenant()
    except NoTenant as exc:
        if "tenancy" not in _settings.model_fields_set:
            return []
        return [str(exc)]
    except SingleTenantError as exc:
        return [str(exc)]
    return []


def _check_app_keys() -> None:
    """Load and verify this process's app keys (`app_keys.start_check`).

    A missing or wrong key raises in every environment. An unreachable database
    is tolerated only where no key is expected: not production, and no key file.
    """
    from sqlalchemy.exc import InterfaceError, OperationalError
    from sqlalchemy.exc import TimeoutError as SQLTimeoutError

    from dotmac_kernel import app_keys
    from dotmac_kernel.session_runtime import resolve_database_runtime

    try:
        with resolve_database_runtime().platform_session() as db:
            app_keys.start_check("web", db)
    except app_keys.AppKeyError as exc:
        # Its messages carry ids and paths, never key material.
        raise StartRefused(str(exc)) from exc
    except (OperationalError, InterfaceError, SQLTimeoutError) as exc:
        if app_keys.keys_expected():
            raise
        logger.warning("App key check skipped: %s", _defect_summary(exc))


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


def _product_startup_errors(
    spec: ProductAssemblySpec, *, production: bool
) -> list[str]:
    errors: list[str] = []
    if production:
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


def _settings_group_codes(groups: Sequence[object] | None) -> list[str] | None:
    """The group codes, or None. A repeated code is refused."""
    if groups is None:
        return None
    codes = [str(getattr(group, "code", "")) for group in groups]
    if len(set(codes)) != len(codes) or not all(codes):
        raise ValueError("settings groups need unique, non-empty codes")
    return codes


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


def _bind_runtime(spec: ProductAssemblySpec) -> None:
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


def _install_setting_words(
    spec: ProductAssemblySpec, manifests: Sequence[AnyManifest]
) -> None:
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


def prepare_command(spec: ProductAssemblySpec | None) -> str:
    """What a server command needs of the application it serves, before its first
    session; returns the application's name in the history. The same words, rights,
    setting defaults and database the web start installs, without building pages,
    routes or anything that waits for a request.

    ``spec`` None: the command was given no composition. `SOURCE_APPLICATION`
    must then say the name, and only the kernel's own words are there.
    `HostApplicationNotInstalledError`: nothing says it. Keys are not loaded."""
    install_database_error_cleaning()
    install_fresh_locked_reads()
    name = declare_command_application("" if spec is None else spec.name)
    if spec is None:
        install_audit_actions(AuditActionRegistry.from_manifests(()))
        return name
    _bind_runtime(spec)
    manifests = list(ModuleRegistry(spec.modules).startup_order())
    install_permissions(catalogue_of_assembly(spec))
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(manifests))
    _install_setting_words(spec, manifests)
    return name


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


#: Roots no variable segment may reach: a route answering one, or an address
#: under it, is written under it. `/platform` joins them when that plane is on.
_WRITTEN_ROOTS: Final[tuple[str, ...]] = (
    "/modules",
    "/admin",
    *_RESERVED_SURFACE_ROOTS,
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


def _check_list_scopes(
    manifests: Sequence[object],
    catalogue: PermissionCatalogue,
    enabled: Sequence[object] | None = None,
) -> None:
    """A key carries only declared, non-sensitive rights: a published list whose
    read scope is none of those could never be read.

    Every installed module is checked. Installs the rights a key for a connection
    may carry, from the enabled ones only (what is really served): those of the
    published lists, and what another machine route declares of itself."""
    served = {m.code for m in (manifests if enabled is None else enabled)}  # type: ignore[attr-defined]
    rights: dict[str, KeyRight] = {}
    for manifest in manifests:
        for router in getattr(manifest, "api_routers", ()):
            for route in iter_effective_routes(router.routes):
                endpoint = getattr(route.original, "endpoint", None)
                for scope in getattr(endpoint, "__dotmac_list_scopes__", ()):
                    spec = catalogue.spec(scope)
                    if spec is None or spec.sensitive:
                        raise ValueError(
                            f"module {manifest.code!r}: the published list "  # type: ignore[attr-defined]
                            f"{route.path} is read with {scope!r}, which no key "
                            "can carry: declare it as a right that is not sensitive"
                        )
                    if manifest.code not in served:  # type: ignore[attr-defined]
                        continue
                    name, apart = getattr(endpoint, "__dotmac_list__", ("", False))
                    held = rights.get(scope, KeyRight())
                    rights[scope] = KeyRight(
                        apart=held.apart or apart,
                        lists=(*held.lists, name) if name else held.lists,
                    )
                # asked now, when every module has said what may be found
                declared = getattr(endpoint, "__dotmac_key_scopes__", None)
                if manifest.code not in served:  # type: ignore[attr-defined]
                    continue
                for scope in declared() if declared else ():
                    spec = catalogue.spec(scope)
                    if spec is not None and not spec.sensitive:
                        rights.setdefault(scope, KeyRight())
    install_key_rights(rights)


def _platform_page_problem(
    route: Any,
    *,
    listed: bool,
    kernel_segments: Set[str | None],
    others: Set[str],
) -> str | None:
    """Why a module's page may not be served under ``/platform``, if it may not."""
    if not listed:
        return (
            "is under a reserved root: /platform, which only pages of modules "
            "listed in platform_web_modules may use"
        )
    # An own route class may answer without running the declared dependencies.
    if type(route.original) is not APIRoute:
        return "is under /platform with its own route class; only APIRoute may be"
    calls = set(_dependant_calls(route.dependant))
    if require_platform_web_auth not in calls:
        return "is under /platform without the operator sign-in"
    if set(route.methods or ()) - READ_METHODS and require_csrf not in calls:
        return "changes something under /platform without the form-token check"
    segment = _platform_first_segment(route.path)
    if segment is None or "{" in segment or segment in kernel_segments:
        return (
            "is under /platform but does not start with a static segment the "
            "kernel's platform routes leave free"
        )
    if others:
        return (
            "shares its first segment under /platform with module "
            f"{', '.join(sorted(others))}"
        )
    return None


def _module_page_owners(registry: WebSurfaceRegistry) -> dict[str, str]:
    """``runtime route name -> module code`` for every page a module declares
    (the kernel's built-in surfaces are not a module's)."""
    return {
        qualified_route_name(
            surface.contribution.facet,
            surface.owner,
            surface.contribution.code,
            route.name,
        ): surface.owner
        for surface in registry.surfaces
        if not surface.built_in
        for router in surface.contribution.routers
        for route in router.routes
        if isinstance(route, APIRoute)
    }


def _validate_route_collisions(
    app: FastAPI,
    *,
    platform_enabled: bool,
    exempt_prefixes: Sequence[str],
    built_in_prefixes: Sequence[str],
    module_api_keys: Mapping[tuple[str, str], str],
    platform_api_modules: Set[str] = frozenset(),
    platform_web_modules: Set[str] = frozenset(),
    module_page_owners: Mapping[str, str] = MappingProxyType({}),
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
    facet the facet prefix no longer shields module routes. A module's page
    enters ``/platform`` only when the module is in ``platform_web_modules``, the
    route depends on ``require_platform_web_auth``, an unsafe method also depends
    on ``require_csrf`` (both matched by identity), it is a plain ``APIRoute``,
    and its static first segment is used neither by the kernel nor by another
    module. No route written elsewhere may be able to answer a reserved root or
    an address under it (``_WRITTEN_ROOTS``, and ``/platform`` with the plane
    on), and no websocket sits under ``/platform``. Contract-1 and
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
    written = _WRITTEN_ROOTS + (("/platform",) if platform_enabled else ())
    for any_route in iter_effective_routes(app.routes):
        path = getattr(any_route, "path", "")
        if platform_enabled and _under(path, "/platform"):
            if isinstance(any_route.original, APIWebSocketRoute | WebSocketRoute):
                problems.append(
                    f"websocket {path} is under /platform, where there is none"
                )
        for root in written:
            if not _under(path, root) and may_answer_under(
                any_route, root, itself=True
            ):
                problems.append(
                    f"route {path!r} is not written under {root} but can answer "
                    f"an address under it or {root} itself"
                )
    # Which modules use each first segment under /platform (pages and APIs).
    segment_modules: dict[str | None, set[str]] = {}
    for route in api_routes:
        if not _under(route.path, "/platform"):
            continue
        users = {
            module_api_keys[(method, route.path)]
            for method in (route.methods or ())
            if (method, route.path) in module_api_keys
        }
        if not users and route.name in module_page_owners:
            users = {module_page_owners[route.name]}
        segment = _platform_first_segment(route.path)
        if users:
            segment_modules.setdefault(segment, set()).update(users)
        else:
            kernel_segments.add(segment)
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
                elif type(route.original) is not APIRoute:
                    # It may answer without running the declared dependencies.
                    problems.append(
                        f"module API route {route.path} ({route.name!r}) is under "
                        "/platform with its own route class; only APIRoute may be"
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
        elif (
            platform_enabled
            and route.name in module_page_owners
            and _under(route.path, "/platform")
        ):
            owner = module_page_owners[route.name]
            users = segment_modules.get(_platform_first_segment(route.path), set())
            problem = _platform_page_problem(
                route,
                listed=owner in platform_web_modules,
                kernel_segments=kernel_segments,
                others=users - {owner},
            )
            if problem:
                problems.append(
                    f"surface route {route.path} ({route.name!r}) {problem}"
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


def _validate_person_source(
    spec: ProductAssemblySpec, registry: WebSurfaceRegistry
) -> None:
    """With an app's sign-in bound, a tenant facet may not authenticate any
    other way: the only provider is the kernel dependency that asks the source,
    and the source must read the cookie the profile names."""
    if spec.person_source is None:
        return
    for facet in registry.facets:
        if facet.authentication_profile is None:
            continue
        profile = registry.authentication_profile(facet.authentication_profile)
        if (
            profile.security_plane is BrowserSecurityPlane.TENANT
            and profile.provider is not None
            and profile.provider.dependency is not require_web_party
        ):
            raise ValueError(
                f"facet {facet.code!r}: with person_source bound, tenant profile "
                f"{profile.code!r} must use TENANT_COOKIE_AUTHENTICATION (which "
                "asks the source); a second way to sign in is refused"
            )
        if (
            profile.security_plane is BrowserSecurityPlane.TENANT
            and profile.session is not None
            and profile.session.cookie_name not in spec.person_source.cookie_names
        ):
            raise ValueError(
                f"facet {facet.code!r}: profile {profile.code!r} names cookie "
                f"{profile.session.cookie_name!r}, which person_source.cookie_names "
                "does not declare; form tokens would be bound to nothing"
            )


def _validate_attached_facets(
    registry: WebSurfaceRegistry, *, operator_console: bool
) -> None:
    """An attached part adds no sign-in of its own."""
    for facet in registry.facets:
        if facet.login_route is not None or facet.entry_routes:
            raise ValueError(
                f"facet {facet.code!r} declares a login or entry route; an "
                "attached part signs people in through the app's person_source"
            )
        if facet.authentication_profile is None or operator_console:
            continue
        profile = registry.authentication_profile(facet.authentication_profile)
        if profile.security_plane is not BrowserSecurityPlane.TENANT:
            raise ValueError(
                f"facet {facet.code!r} uses the operator sign-in; pass "
                "attach_modules(operator_console=True) to compose it on purpose"
            )


def _unprotected_changing_routes(app: FastAPI, *, platform_enabled: bool) -> list[str]:
    """Changing routes a browser could be made to call: no form-token check and
    no header-only guard."""
    found: list[str] = []
    for route in _effective_route_contexts(app):
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        methods = sorted(set(getattr(route, "methods", None) or ()) - READ_METHODS)
        path = getattr(route, "path", "?")
        if not methods or (platform_enabled and _under(path, "/platform")):
            continue
        if not any(
            getattr(call, CSRF_PROTECTED_ATTR, False)
            or getattr(call, HEADER_AUTHENTICATED_ATTR, False)
            or call is require_platform_admin
            for call in _dependant_calls(dependant)
        ):
            found.append(f"{'/'.join(methods)} {path}")
    return sorted(found)


@dataclass(frozen=True)
class _Attachment:
    """`attach_modules`' differences from a whole application."""

    prefix: str
    csrf_cookie_name: str
    operator_console: bool


def _bound_cookie_names(
    spec: ProductAssemblySpec, registry: WebSurfaceRegistry
) -> tuple[str, ...]:
    """Every cookie a form token is bound to: the profiles', and every one the
    app's source reads a sign-in from."""
    names = tuple(registry.session_cookie_names)
    if spec.person_source is None:
        return names
    return tuple(sorted({*names, *spec.person_source.cookie_names}))


def _check_way_in(catalogue: PermissionCatalogue) -> None:
    """A right that stays under a suspension is never one a record is changed
    with: refused at the start, naming both."""
    stays = {c for c in catalogue.codes() if catalogue.require(c).way_in}
    for mapper in Base.registry.mappers:
        kind = getattr(mapper.class_, "__kind__", None)
        if kind is None:
            continue
        changing = {kind.change} | {
            a.right for a in (*kind.lifecycle.actions, *kind.record_actions)
        }
        if wrong := sorted(stays & changing):
            raise StartRefused(
                f"{', '.join(wrong)} says way_in and changes a {kind.name}: a "
                "right that changes a record may not stay under a suspension"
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
    app = _compose(spec, None, ModuleRegistry(spec.modules))[0]
    # Last, so the request metrics wrap everything else.
    setup_monitoring(app, default_service_name=spec.name)
    return app


def _compose(
    spec: ProductAssemblySpec,
    attached: _Attachment | None,
    registry: ModuleRegistry,
) -> tuple[FastAPI, list[tuple[str, StaticFiles, str]]]:
    """The one composition, for a whole app and for `attach_modules`.

    Returns the application and, when attached, the static mounts the HOST
    application must serve (path, files, name)."""
    host_mounts: list[tuple[str, StaticFiles, str]] = []
    hold_installation_secrets()
    asset_prefix = "" if attached is None else attached.prefix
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
    _bind_runtime(spec)

    # Every environment: a FastAPI version on which a request session cannot
    # commit before the answer is refused before anything is built.
    check_fastapi_supported()

    if attached is None:
        setup_logging()
    else:
        setup_attached_logging(spec.name)

    production = resolve_production(spec.environment, attached=attached is not None)
    keep_production(
        production,
        mail_reaches_nobody=resolve_own_mail(
            spec.own_mail_reaches_nobody,
            attached=attached is not None,
            production=production,
        ),
    )
    if spec.unguarded_routes and spec.person_source is None:
        raise ValueError("unguarded_routes applies only with a person_source")

    disabled = set(spec.disabled_modules)
    web_enabled = spec.web_enabled

    # VALIDATE BEFORE ANYTHING IS MOUNTED (module control-plane directive step
    # 2). Construction of the registry (by the caller) IS the validation — unique codes,
    # supported contract versions, installed dependencies, no cycles — and
    # `enabled_order` additionally proves every enabled module's dependencies
    # are themselves enabled in THIS deployment. Any of those failing raises a
    # `ModuleRegistryError` here, before a single route exists, rather than
    # surfacing as a mystery 500 later.
    manifests = list(registry.startup_order())
    enabled_manifests = list(registry.enabled_order(disabled))
    # Attribution: which applications this deployment accepts, and which one it
    # IS. From CONFIGURATION rather than from manifests, because a peer
    # application is a fact about the deployment's topology and not something any
    # composed module owns (`dotmac_kernel.source_applications`). Before the
    # modules' points, as in the job runner: what Integration's modules ask of
    # outside is installed under this application's name.
    declare_application(spec.name)
    install_contributions(registry.contributions, disabled)
    books = next((m.code for m in enabled_manifests if m.keeps_books), None)
    if said := settle_ledger(books, wired_commands()):
        logger.warning(said)
    check_narrowed_links()
    check_copies()
    check_asked(has_own)
    check_ports(m.code for m in enabled_manifests)
    check_numbers(enabled_manifests)
    check_even_off()
    install_net()
    if unsaid := unanswered_switches():
        logger.info("a switch with a check, no always_off: %s", ", ".join(unsaid))
    if beside := check_statuses():
        logger.info("status without a plain press: %s", "; ".join(beside))
    set_money_rows(
        {
            table.table.rpartition(".")[2]
            for manifest in manifests
            for table in manifest.money_tables
        }
    )
    check_given()
    check_bulk(
        {
            table.table.rpartition(".")[2]
            for manifest in manifests
            for table in manifest.money_tables
            if table.kind in ("money", "quantity")
        }
    )
    for name, grounds in sorted(grounded_commands().items()):
        logger.info("command runs on a ground too: %s (%s)", name, ", ".join(grounds))
    for said in unaudited_previews():
        logger.warning("no preview, a reached table has no audit: %s", said)
    unnamed, unread = unnamed_rights()
    for said in unnamed:
        logger.warning("a right asked and never looked up, so always no: %s", said)
    if unread:
        logger.info("rights a start check can't read: %s", "; ".join(unread))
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
    uncomposed_platform_web = sorted(
        set(spec.platform_web_modules)
        - {manifest.code for manifest in enabled_manifests}
    )
    if uncomposed_platform_web:
        raise ValueError(
            "ProductAssemblySpec.platform_web_modules names modules that are not "
            f"composed: {', '.join(uncomposed_platform_web)}"
        )
    if spec.platform_web_modules and not spec.platform_surface_enabled:
        raise ValueError(
            "ProductAssemblySpec.platform_web_modules needs "
            "platform_surface_enabled: there is no operator plane to enter"
        )
    # Assembly surface selection (fail-closed). Validated against every
    # INSTALLED manifest so an entry naming an absent module/surface refuses
    # the boot; applied to the enabled set so an unselected API router set or
    # web surface is never mounted. None = pre-selection compatibility mode,
    # allowed in development only.
    lists_left_out: frozenset[str] = frozenset()
    records_left_out: frozenset[str] = frozenset()
    if spec.surface_selection is not None:
        spec.surface_selection.validate_against(manifests)
        lists_left_out = spec.surface_selection.unselected_slots(
            enabled_manifests, LIST_SLOT_ATTR
        )
        records_left_out = spec.surface_selection.unselected_slots(
            enabled_manifests, RECORD_SLOT_ATTR
        )
        not_selected = spec.surface_selection.unselected(enabled_manifests)
        if not_selected:
            logger.info(
                "Surfaces declared but not selected: %s", ", ".join(not_selected)
            )
        enabled_manifests = spec.surface_selection.apply(enabled_manifests)
    else:
        _note_absent_surface_selection(spec.name, production=production)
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
    # A record kind whose link names nothing would fail at the first save.
    check_kinds(manifests)
    check_never_out(enabled_manifests)
    check_lets_see(manifests)
    check_link_purposes(enabled_manifests)
    # the page of what people outside can do, made from the declarations
    manifests = with_switch_page(manifests, enabled_manifests)
    if quiet := party_held.silent():
        logger.warning(
            "%d columns name a person or company and say nothing, so each holds "
            "a merge and a retirement: %s",
            len(quiet),
            ", ".join(quiet),
        )
    # A kind on an existing public table may belong to a module: a right that
    # module declares (with its default roles) is its own, not the kernel's.
    of_modules = {p.code for m in manifests for p in getattr(m, "permissions", ())}
    kernel_rights = tuple(p for p in kind_permissions() if p.code not in of_modules)
    permission_catalogue = PermissionCatalogue.from_manifests(
        manifests, kernel=kernel_rights
    )
    install_permissions(permission_catalogue)
    _check_list_scopes(manifests, permission_catalogue, enabled_manifests)
    _check_way_in(permission_catalogue)
    # A money check nobody could be shown would be a finding nobody sees.
    refuse_unknown({m.code for m in manifests}, permission_catalogue.is_declared)
    # Storage-neutral and READ-ONLY. Product migrations may diff this plan
    # against their own persistence schema; application startup never writes,
    # creates a role, reactivates a permission, or changes authorization.
    permission_plan = PermissionPlan.from_manifests(
        manifests,
        spec.role_grant_profiles,
        spec.role_definitions,
        kernel=kernel_rights,
    )
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(manifests))
    given_up.install_listeners(manifests, spec)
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
    # A portal whose sign-in module is switched off is not mounted, and no
    # module's pages for it either; nor one whose shell is a template of a
    # module that is off (its sign-in pages would have nothing to be drawn in).
    off = {m.name for m in manifests} - {m.name for m in enabled_manifests}
    shells = _shells_off(manifests, off)
    closed = frozenset(
        facet.code
        for facet in effective_facets
        if (facet.login_route is not None and facet.login_route.module in off)
        or facet.shell.qualified_name.partition("/")[0] in shells
    )
    effective_facets = tuple(f for f in effective_facets if f.code not in closed)
    surface_registry = WebSurfaceRegistry(
        closed_facets=closed,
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
    _validate_person_source(spec, surface_registry)
    if attached is not None:
        _validate_attached_facets(
            surface_registry, operator_console=attached.operator_console
        )
        if not settings.security_headers_enabled:
            # The app's own headers step aside for these pages.
            raise StartRefused(
                "Starter's pages inside an app need their browser protection: "
                "SECURITY_HEADERS_ENABLED is off"
            )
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
            entry = permission_catalogue.require(facet.admission_permission)
            # outsiders hold their portal right otherwise; a suspension is staff's
            if entry.audience == "staff" and not entry.way_in:
                logger.warning(
                    "%s asks %s to come in and that right does not say way_in: "
                    "a suspended person is shut out of these pages entirely",
                    facet.code,
                    entry.code,
                )
    # Feature flags (step 5). Same installed-not-enabled rule: an override row
    # references a flag code and outlives any deployment's enabled set.
    flag_catalogue = FlagCatalogue.from_manifests(manifests)
    install_flags(flag_catalogue)
    _install_setting_words(spec, manifests)
    # Words, value lists and columns (kernel domain `wording`), the settings
    # pages and the brand source. All three are refused at start when
    # incoherent; none is read by anything that did not opt in.
    figure_levels = tuple(spec.figure_levels or DEFAULT_FIGURE_LEVELS)
    placeable = gathered(manifests)
    wording_registry = WordingRegistry.from_manifests(
        manifests,
        extra_columns={
            code: tuple(
                ColumnSpec(key, part.label, default=False)
                for key, part in parts.items()
            )
            for code, parts in placeable.items()
        },
        assembly_words=[
            *(g.title for g in (spec.settings_groups or ()) if hasattr(g, "title")),
            *(lv.label for lv in figure_levels),
            *FIELD_ERROR_WORDS.values(),
            *ACTION_WORDS.values(),
            *(rel.label for rel in spec.relations),
            *(
                region.label
                for facet in spec.web_facets
                for region in facet.navigation_regions
                if region.label is not None
            ),
        ],
    )
    register_wording_specs(wording_registry)
    settings_group_codes = _settings_group_codes(spec.settings_groups)
    settings_groups = merge_settings_groups(manifests, spec.settings_groups or ())
    settings_page_registry = validate_settings_pages(
        manifests,
        groups=settings_group_codes,
        permissions=permission_catalogue,
        flags=flag_catalogue,
        secret_settings={(str(s.domain), s.key) for s in all_specs() if s.is_secret},
        registered_settings={(str(s.domain), s.key) for s in all_specs()}
        - settings_of_uncomposed(manifests),
        owned_settings={
            (str(s.domain), s.key) for s in all_specs() if s.owned_by is not None
        },
        owned_settings_incomplete={
            f"{s.domain}/{s.key}"
            for s in all_specs()
            if bool(s.owned_by) != bool(s.change_in)
        },
        wording=wording_registry,
    )
    list_registry = validate_lists(
        manifests,
        permissions=permission_catalogue,
        catalogues=wording_registry.catalogue_map(),
        levels=figure_levels,
        enabled={m.name for m in enabled_manifests},
    )
    record_registry = validate_records(
        manifests,
        lists=list_registry,
        permissions=permission_catalogue,
        catalogues=wording_registry.catalogue_map(),
        app_relations=spec.relations,
        enabled={m.name for m in enabled_manifests},
    )
    brand_source = None
    if spec.branding is not None:
        brand_source = validate_brand_source(spec.branding)
        log_ignored_legacy_sources()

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
    # An attached app has no anonymous sign-in route of the kernel's: the host
    # limits its own.
    anonymous_rate_limit = (
        build_anonymous_rate_limit(
            settings.model_copy(
                update={"environment": "production" if production else "test"}
            )
        )
        if attached is None
        else None
    )
    if anonymous_rate_limit is not None and spec.request_evidence is None:
        message = (
            "anonymous rate limit is keyed on the transport peer: this assembly "
            "declares no request_evidence, so behind a reverse proxy every "
            "anonymous caller shares the proxy's bucket. Declare a "
            "RequestEvidenceConfigurationV1 with the trusted proxies."
        )
        if production:
            raise AnonymousRateLimitConfigurationError(message)
        logger.warning(message)

    @asynccontextmanager
    async def lifespan(app_: FastAPI):
        # Proves the commit-before-answer order on the INSTALLED FastAPI with a
        # tiny in-memory app, so a FastAPI change cannot silently undo it.
        await run_save_timing_probe()
        app_.state.judge_open_pages()  # routes added after composing
        stated = settings.model_copy(
            update={"environment": "production" if production else "test"}
        )
        validate = (
            validate_attached_settings
            if attached is not None and not attached.operator_console
            else validate_settings
        )
        for err in validate(stated):
            if production:
                raise StartRefused(f"Configuration error: {err}")
            logger.warning("Config: %s", err)
        for err in _product_startup_errors(spec, production=production):
            if production:
                raise StartRefused(f"Product configuration error: {err}")
            logger.warning("Product config: %s", err)
        if anonymous_rate_limit is not None:
            # Against the FINISHED route table: a rule that matches no route
            # silently never limits, so production refuses to start with one.
            for err in anonymous_rate_limit_route_errors(
                anonymous_rate_limit[0], app_.routes
            ):
                if production:
                    raise AnonymousRateLimitConfigurationError(err)
                logger.warning("Anonymous rate limit: %s", err)
        # Before any hook or seed, which may write a secret.
        await asyncio.to_thread(_check_app_keys)
        await _run_product_startup_hooks(spec.startup_hooks)
        if settings.seed_on_startup:
            await _run_enabled_seeds(enabled_manifests, disabled)
        for err in await asyncio.to_thread(_required_setting_errors):
            if production:
                raise StartRefused(f"Configuration error: {err}")
            logger.warning("Config: %s", err)
        # After the seeds, so a deployment that seeds its first tenant on boot
        # is counted once that has happened rather than before it.
        for err in await asyncio.to_thread(_tenancy_errors):
            if production:
                raise StartRefused(f"Tenancy error: {err}")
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
    # An attached part serves no operator-token document unless the app composes
    # the operators' console: that token must open nothing there.
    if (
        attached is not None
        and not attached.operator_console
        and documentation_policy.document is DocumentationExposure.PLATFORM_BEARER
    ):
        documentation_policy = replace(
            documentation_policy, document=DocumentationExposure.DISABLED
        )

    # Public read-only routes: declared by modules, opted in by the assembly path
    # by path, refused at start on any fault (`dotmac_kernel.public_routes`).
    public_plan = plan_public_routes(
        enabled_manifests,
        spec.public_route_paths,
        switched_off=[m for m in manifests if m not in enabled_manifests],
        production=production,
        trusted_proxies_declared=(
            spec.request_evidence is not None
            and bool(spec.request_evidence.trusted_proxies.networks)
        ),
        reserved_roots=(
            *RESERVED_PUBLIC_ROOTS,
            *(
                facet.url_prefix
                for facet in surface_registry.facets
                if getattr(facet, "url_prefix", "")
            ),
        ),
    )
    public_limiter = new_limiter(
        window_seconds=settings.public_route_window_seconds,
        max_keys=settings.public_route_max_keys,
    )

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
    install_jobs(registry.jobs(disabled, module_planes=spec.module_planes))
    app.state.assembly_spec = spec
    app.state.module_inventory = registry.inventory(disabled)
    app.state.permission_plan = permission_plan
    if spec.migration_config is not None:
        app.state.schema_check = SchemaCheck(
            spec.migration_config, spec.prerequisite_bindings, spec.module_planes
        )
    # The per-account sign-in limit shares the strict limiter's store (shared in
    # production), so the e-mail is only ever kept as an HMAC. No limit without it.
    app.state.account_attempts = (
        AccountAttemptLimit(
            store=anonymous_rate_limit[1],
            requests=settings.anonymous_rate_limit_account_requests,
            window_seconds=settings.anonymous_rate_limit_account_window_seconds,
            wide_requests=settings.anonymous_rate_limit_account_wide_requests,
            wide_window_seconds=settings.anonymous_rate_limit_account_wide_window_seconds,
            browser_requests=settings.anonymous_rate_limit_browser_requests,
            browser_window_seconds=settings.anonymous_rate_limit_browser_window_seconds,
        )
        if anonymous_rate_limit is not None
        else None
    )
    # Request-scoped by construction: read through `request.app.state`, never a
    # process global, so two composed apps in one process keep their own.
    app.state.gathered_parts = placeable
    app.state.status_vocabulary_registry = StatusVocabularyRegistry.from_manifests(
        manifests
    )
    app.state.wording_registry = wording_registry
    app.state.settings_page_registry = settings_page_registry
    app.state.settings_groups = settings_groups
    providers = [m for m in manifests if getattr(m, "settings_workspace", None)]
    if len(providers) > 1:
        raise RuntimeError(
            "only one module may provide the settings workspace: "
            + ", ".join(m.name for m in providers)
        )
    app.state.settings_workspace = (
        providers[0].settings_workspace if providers else None
    )
    app.state.brand_source = brand_source
    app.state.person_source = spec.person_source
    install_person_source(spec.person_source)
    app.state.portal_source = (
        PortalSource()
        if spec.person_source is None
        and any(
            surface.contribution.code == PORTAL_SIGNIN_SURFACE
            for surface in surface_registry.surfaces
        )
        else None
    )
    sign_in = surface_registry.login_paths()
    set_sign_in_pages(
        sign_in
        | {
            surface.contribution.audience: sign_in[surface.contribution.facet]
            for surface in surface_registry.surfaces
            if surface.contribution.code == PORTAL_SIGNIN_SURFACE
            and surface.contribution.facet in sign_in
        }
    )
    app.state.api_audiences = frozenset(spec.api_audiences)
    app.state.facet_audiences = {
        facet.code: frozenset(facet.accepted_audiences)
        for facet in surface_registry.facets
    }
    app.state.asset_prefix = asset_prefix
    app.state.list_registry = list_registry

    # FastAPI/Starlette runs the LAST added middleware first — order preserved
    # from the reference app (innermost CSRF → outermost SecurityHeaders).
    # Added first, so it runs innermost; the table is filled once the routes
    # are checked.
    open_table: Table = []
    app.add_middleware(OpenPagesMiddleware, table=open_table)

    app.add_middleware(
        CSRFMiddleware,
        enabled=settings.csrf_enabled,
        secret=settings.csrf_secret,
        production=production,
        max_age_seconds=settings.csrf_token_ttl_seconds,
        session_cookie_names=_bound_cookie_names(spec, surface_registry),
        **({} if attached is None else {"cookie_name": attached.csrf_cookie_name}),
    )
    app.add_middleware(
        RateLimitMiddleware,
        exempt_paths=public_plan.paths,
        enabled=settings.rate_limit_enabled,
        requests=settings.rate_limit_requests,
        window_seconds=settings.rate_limit_window_seconds,
        person_requests=settings.rate_limit_person_requests,
        static_requests=settings.rate_limit_static_requests,
        session_cookie_names=surface_registry.session_cookie_names,
        max_keys=settings.rate_limit_max_keys,
        anonymous_policy=(
            anonymous_rate_limit[0] if anonymous_rate_limit is not None else None
        ),
        anonymous_store=(
            anonymous_rate_limit[1] if anonymous_rate_limit is not None else None
        ),
        production=production,
    )
    if spec.request_evidence is not None:
        # Inside the tenant resolver's BaseHTTPMiddleware task boundary, so
        # the snapshot observes actor binds in downstream async dependencies.
        app.add_middleware(_RequestEvidenceSnapshotMiddleware)
    if public_plan:
        app.add_middleware(
            PublicRoutesTenantMiddleware,
            paths=public_plan.paths,
            platform_paths=public_plan.platform_paths,
            platform_root=settings.platform_root_domain,
            limiter=public_limiter,
            per_tenant_address=settings.public_route_limit_per_tenant_address,
        )
    app.add_middleware(TenantResolverMiddleware, attached=attached is not None)
    if public_plan:
        # Outside the tenant lookup: the per-address limit runs BEFORE it.
        app.add_middleware(
            PublicRoutesAddressMiddleware,
            paths=public_plan.paths,
            limiter=public_limiter,
            per_address=settings.public_route_limit_per_address,
        )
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
    security_headers: dict[str, Any] = {
        "enabled": settings.security_headers_enabled,
        "content_security_policy": configured_csp,
        "browser_document_policies": compiled_document_policies,
        "browser_security_requirements": (
            surface_registry.browser_security_requirements
        ),
        "cross_origin_opener_policy": (spec.security_policy.cross_origin_opener_policy),
        "cross_origin_resource_policy": (
            spec.security_policy.cross_origin_resource_policy
        ),
    }
    if attached is None:
        app.add_middleware(SecurityHeadersMiddleware, **security_headers)
    else:
        # Around the whole part, so an unhandled error's page has them too.
        app.state.security_headers = security_headers

    register_error_handlers(app)

    # Static mount — first match wins, most specific authority first: the
    # assembly's own dir (Task 3A static override), then any installed
    # presentation package's packaged static (U1), then the kernel's. A product
    # can therefore shadow one file from a shipped design system without
    # vendoring the rest of it. Absent in API-only mode (web_enabled=False),
    # exactly like the reference app.
    if web_enabled:

        def serve(path: str, files: StaticFiles, name: str) -> None:
            if attached is None:
                app.mount(path, files, name=name)
            else:  # public files: the host serves them, outside our middleware
                host_mounts.append((attached.prefix + path, files, f"modules:{name}"))

        for package in surface_registry.static_packages:
            serve(
                f"/static/{package.namespace}",
                VersionedStaticFiles(directory=str(package.root)),
                f"static:{package.namespace}",
            )
        static: VersionedStaticFiles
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
            static = VersionedStaticFiles(directory=str(static_dir()))
        static.unversioned_max_age = settings.static_unversioned_max_age_seconds
        serve("/static", static, "static")
        compose_static(
            [
                *(
                    (f"/static/{package.namespace}/", (Path(str(package.root)),))
                    for package in surface_registry.static_packages
                ),
                ("/static/", tuple(Path(d) for d in (*layers, str(static_dir())))),
            ]
        )

    if attached is None:  # an attached app keeps its own health route

        @app.get("/health")
        async def health() -> dict[str, str]:
            """Liveness — does not touch DB.

            `async def` on purpose: a plain `def` runs in the shared
            worker-thread pool, so a burst of requests waiting on the database
            (all threads held) would make the liveness probe queue behind them.
            This does no I/O, so running it on the loop cannot block anything.
            """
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

    mount_public_routes(app, public_plan)

    if web_enabled:
        mount_web_surfaces(
            app,
            registry=surface_registry,
            enabled_modules=frozenset(manifest.code for manifest in enabled_manifests),
            stylesheets=tuple(
                asset_prefix + href if href.startswith("/static/") else href
                for href in spec.stylesheets
            ),
        )

    # After every router and mount: no other route may cover a public path, and
    # no public route may carry a session-like dependency.
    verify_public_routes(app, public_plan)
    # Every other route a module opens to the world says so.
    judge_open_pages = partial(
        check_open_pages,
        app,
        enabled_manifests,
        tuple(public_plan.paths),
        registry=surface_registry if web_enabled else None,
        web_enabled=web_enabled,
        documentation=frozenset(
            path
            for path in (
                app.docs_url,
                app.redoc_url,
                app.openapi_url,
                app.swagger_ui_oauth2_redirect_url,
            )
            if path
        ),
        unguarded=frozenset(spec.unguarded_routes),
    )
    open_table.extend(judge_open_pages())
    # asked again at start: for what the application adds after composing
    app.state.judge_open_pages = judge_open_pages

    _validate_route_collisions(
        app,
        platform_enabled=spec.platform_surface_enabled,
        exempt_prefixes=surface_registry.exempt_route_name_prefixes,
        built_in_prefixes=surface_registry.built_in_route_name_prefixes,
        module_api_keys=module_api_keys,
        platform_api_modules=spec.platform_api_modules,
        platform_web_modules=spec.platform_web_modules,
        module_page_owners=_module_page_owners(surface_registry),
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
    check_route_sessions(app)
    refuse_unrecorded_cascades()
    if spec.person_source is not None:
        refused = unguarded_routes(
            app,
            attached=attached is not None,
            operator_console=attached is not None and attached.operator_console,
            module_api_keys=module_api_keys,
            built_in_prefixes=tuple(surface_registry.built_in_route_name_prefixes),
            declared=spec.unguarded_routes,
            public_paths=public_plan.paths,
        )
        if refused:
            raise ValueError(
                "routes the signed-in person port cannot stand behind: "
                + ", ".join(refused)
            )
        unprotected = _unprotected_changing_routes(
            app, platform_enabled=spec.platform_surface_enabled
        )
        if unprotected:
            raise ValueError(
                "changing routes without the form-token check or a header-only "
                "guard: " + ", ".join(unprotected)
            )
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

    if spec.list_page_handler is not None:
        app.state.list_page_handler = spec.list_page_handler
    if spec.list_export_road is not None:
        app.state.list_export_road = spec.list_export_road
    if web_enabled:  # no web surface mounted, so no list or record page to find
        # A module that is switched off mounts no page, so its lists and records
        # have no slot to find. A module that is on is checked as before.
        on = {m.name for m in enabled_manifests}
        lists_left_out |= {
            s.code
            for s in list_registry.lists()
            if list_registry.owner(s.code) not in on
        }
        records_left_out |= {
            kind
            for kind in record_registry.kinds()
            if record_registry.owner(kind) not in on
        }
        validate_list_slots(app, list_registry, unselected=lists_left_out)
        if record_registry:
            if spec.record_page_handler is not None:
                setattr(app.state, RECORD_PAGE_HANDLER_ATTR, spec.record_page_handler)
            validate_record_slots(app, record_registry, unselected=records_left_out)
        served = frozenset(
            route.path
            for route in iter_effective_routes(app.routes)
            if "GET" in (getattr(route, "methods", None) or ())
        )
        pages = frozenset(record_registry.kinds()) - records_left_out
        if lost := unanswered_pages(served, pages):
            raise RuntimeError(f"no route answers: {', '.join(lost)}")
    app.state.record_registry = record_registry
    # for the roads that pass no register: the API, imports, automations
    install_record_register(record_registry)
    start_side_by_side(app)  # after the last router

    return app, host_mounts


__all__ = ["LayeredStaticFiles", "create_app", "prepare_command"]
