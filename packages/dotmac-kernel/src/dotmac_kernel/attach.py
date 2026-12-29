"""`attach_modules(app, spec)` — module screens inside an app that builds its own
FastAPI.

The same composition as `create_app` (catalogues, start-up checks, templates,
guards, form tokens) is built as a sub-application and mounted under ONE path
prefix, so its middleware and error handlers cover that prefix and nothing else.
It uses its own form-token cookie.

The app must exempt EXACTLY that prefix from its own form-token check: under it,
the kernel's check (signed and session-bound) applies instead, and start-up
refuses a changing route that has neither it nor a header-only guard.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from starlette.datastructures import URLPath
from starlette.routing import Mount, NoMatchFound
from starlette.types import Message, Receive, Scope, Send

from dotmac_kernel.app_factory import _Attachment, _compose
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.config import settings
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.exceptions import StartRefused
from dotmac_kernel.host_app import HOST_SCOPE_KEY, MODULES_ATTR
from dotmac_kernel.middleware.csrf import CSRF_COOKIE, CSRF_HOST_COOKIE
from dotmac_kernel.middleware.security_headers import SecurityHeadersMiddleware
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.route_guards import kernel_sign_in_on, may_answer_under

logger = logging.getLogger(__name__)

DEFAULT_PREFIX = "/modules"
DEFAULT_CSRF_COOKIE = "modules_csrf_token"
_ATTACHED_ATTR = "dotmac_modules_attached"
_DEFAULT_SECRET = "dev-insecure-change-me"  # noqa: S105 # nosec B105


def _checked_prefix(prefix: str) -> str:
    if (
        not prefix.startswith("/")
        or prefix.endswith("/")
        or "//" in prefix
        or any(c in prefix for c in "{}?#")
    ):
        raise ValueError(
            f"attach prefix {prefix!r} must be a fixed path such as '/modules'"
        )
    if prefix == "/platform" or prefix.startswith("/platform/"):
        raise ValueError(
            f"attach prefix {prefix!r} is inside the operator plane: attached "
            "modules may not mount under /platform"
        )
    return prefix


def is_attached_path(path: str, prefix: str = DEFAULT_PREFIX) -> bool:
    """Whether a request path belongs to the attached part.

    For the app's own checks (its form-token exemption above all): a plain
    `startswith(prefix)` would also exempt `/modules-old`."""
    return path.startswith(f"{prefix}/")


def _routes_under(app: FastAPI, prefix: str, own: tuple[Any, ...] = ()) -> list[str]:
    """Host routes that live under the prefix, or could answer it (`/{page}`)
    or a path under it. Each with its name, so the app finds it."""
    mine = {id(route) for route in own}
    found: list[str] = []
    for route in iter_effective_routes(app.router.routes):
        if id(route.original) in mine or not may_answer_under(
            route, prefix, itself=True
        ):
            continue
        name = getattr(route.original, "name", None)
        where = route.path or type(route.original).__name__
        found.append(f"{where} ({name})" if name else where)
    return found


def _refuse_host(
    app: FastAPI, prefix: str, operator_console: bool, own: tuple[Any, ...] = ()
) -> None:
    taken = _routes_under(app, prefix, own)
    if taken:
        raise ValueError(
            "the app already serves routes under "
            f"{prefix!r}, or that can answer it: {', '.join(taken)}"
        )
    kernel = kernel_sign_in_on(
        app, operator_console=operator_console, attached_part=own
    )
    if kernel:
        raise ValueError(
            "the app's own routes use the kernel's sign-in, which is a second "
            f"login: {', '.join(kernel)}"
        )


class _Isolated:
    """Give the attached part its own copy of the request scope and state, so it
    cannot overwrite the app's `request.state` or `request.app`. The app's own
    scope stays reachable through `dotmac_kernel.host_app.host_request`."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.answer = SecurityHeadersMiddleware(app, **app.state.security_headers)

    @property
    def routes(self) -> Any:  # `url_for` looks inside the mount
        return self.app.routes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        inner = dict(scope)
        inner["state"] = dict(scope.get("state") or {})
        inner[HOST_SCOPE_KEY] = scope
        answered = False

        async def watched(message: Message) -> None:
            nonlocal answered
            await send(message)
            answered = message["type"] == "http.response.body" and not message.get(
                "more_body", False
            )

        try:
            await self.answer(inner, receive, watched)
        except Exception as error:
            # The error page was sent and the fault logged. Raised on, the server
            # would write its text through the app's log, which hides nothing here.
            if not answered:
                raise _sealed(error, "A page broke off") from None


class _PartFailed(RuntimeError):
    """Starter's part failed. The log line before it, redacted, says how."""


def _sealed(error: Exception, message: str) -> Exception:
    """What the app may see of a failure in Starter's part."""
    if isinstance(error, StartRefused | _PartFailed) or (
        # Starlette's fixed text for a browser that left; apps look for it.
        type(error) is RuntimeError and str(error) == "No response returned."
    ):
        return error
    logger.critical("Starter's part failed", exc_info=error)
    return _PartFailed(f"{message}: {type(error).__name__}")


class _Sealed:
    """The part's own start and stop. The app's failure passes through as it is."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def __aenter__(self) -> Any:
        try:
            return await self.inner.__aenter__()
        except Exception as error:
            raise _sealed(error, "Starter's part did not start") from None

    async def __aexit__(self, kind: Any, error: Any, trace: Any) -> Any:
        try:
            return await self.inner.__aexit__(kind, error, trace)
        except Exception as mine:
            if mine is error:
                return False
            raise _sealed(mine, "Starter's part did not stop") from None


class _ModulesMount(Mount):
    """Answers `url_for` for module pages only: an attached route may carry the
    name of one of the app's own."""

    def url_path_for(self, name: str, /, **path_params: Any) -> URLPath:
        if not name.startswith("web:"):
            raise NoMatchFound(name, path_params)
        return super().url_path_for(name, **path_params)


def attach_modules(
    app: FastAPI,
    spec: ProductAssemblySpec,
    *,
    prefix: str = DEFAULT_PREFIX,
    csrf_cookie_name: str = DEFAULT_CSRF_COOKIE,
    operator_console: bool = False,
) -> FastAPI:
    """Mount `spec`'s modules under `prefix` on `app`; return the sub-app.

    Call it once, after the app has declared its own routes. Every check
    `create_app` makes is made here, and the sub-app's start-up runs inside the
    host's lifespan. The app brings its sign-in (`spec.person_source`) and states
    its environment (`spec.environment`); unstated is production.
    `operator_console=True` admits screens and routes behind the kernel's
    operator sign-in; nothing else does.
    """
    prefix = _checked_prefix(prefix)
    if csrf_cookie_name in (CSRF_COOKIE, CSRF_HOST_COOKIE) or not csrf_cookie_name:
        raise ValueError(
            "attach_modules needs its own form-token cookie name, not the "
            "kernel default the app may already use"
        )
    if getattr(app.state, _ATTACHED_ATTR, None) is not None or hasattr(
        app.state, "module_registry"
    ):
        raise ValueError("this app already composes modules: attach_modules once")
    if spec.person_source is None:
        raise ValueError(
            "attach_modules needs ProductAssemblySpec.person_source: without it "
            "the modules would add the kernel's sign-in as a second login"
        )
    if not settings.csrf_enabled or settings.csrf_secret == _DEFAULT_SECRET:
        raise StartRefused(
            "attach_modules needs CSRF_ENABLED on and a CSRF_SECRET of its own in "
            "every environment: the app exempts the prefix from its own check"
        )
    if spec.platform_surface_enabled:
        raise ValueError(
            "attach_modules never mounts the platform surface: set "
            "ProductAssemblySpec.platform_surface_enabled=False"
        )
    if spec.public_route_paths:
        raise ValueError("attach_modules does not serve public_route_paths")
    _refuse_host(app, prefix, operator_console)
    modules, static_mounts = _compose(
        spec,
        _Attachment(prefix, csrf_cookie_name, operator_console),
        ModuleRegistry(spec.modules),
    )
    for path, files, name in static_mounts:
        app.mount(path, files, name=name)
    # Unnamed on purpose: `url_for` asks the host's router, which looks inside
    # an unnamed mount for a module route's qualified name and keeps the prefix.
    app.router.routes.append(_ModulesMount(prefix, app=_Isolated(modules)))
    setattr(app.state, _ATTACHED_ATTR, prefix)
    setattr(app.state, MODULES_ATTR, modules)
    own = tuple(
        route
        for route in app.router.routes
        if isinstance(route, Mount)
        and (route.path == prefix or route.path.startswith(f"{prefix}/"))
    )

    host_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(host: Any) -> AsyncIterator[Any]:
        def check() -> None:
            try:
                _refuse_host(host, prefix, operator_console, own)
            except ValueError as error:
                raise RuntimeError(f"after attaching: {error}") from None

        started = False
        try:
            check()
            async with _Sealed(modules.router.lifespan_context(modules)):
                async with host_lifespan(host) as state:
                    check()  # an app may add its routes while it starts
                    started = True
                    yield state
        except Exception as error:
            # A server writes the failure as one built text. An app that uses
            # Starter's log set-up would not see its reason there.
            if not started and not isinstance(error, _PartFailed):
                logger.critical("The app did not start", exc_info=True)
            raise

    app.router.lifespan_context = lifespan
    return modules


__all__ = [
    "DEFAULT_CSRF_COOKIE",
    "DEFAULT_PREFIX",
    "attach_modules",
    "is_attached_path",
]
