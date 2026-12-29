"""Start-up checks for an app that brings its own sign-in (`person_source`).

A check the port cannot see is a route anybody can reach, so each of these
refuses the start:

* a served route that no sign-in guard stands behind, unless the assembly names
  it in `ProductAssemblySpec.unguarded_routes`; websockets and other route kinds
  are refused outright, because no guard of the port covers them;
* the kernel's own operator guards on an attached part, unless the app composes
  the operators' console on purpose;
* the kernel's sign-in guards on the host app's own routes;
* a host route that could answer a path under the attached prefix.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import Mount, Route, WebSocketRoute, compile_path

from dotmac_kernel.deps import require_user_auth
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.platform_auth import (
    require_platform_admin,
    require_platform_web_auth,
)
from dotmac_kernel.signed_in import SIGNED_IN_GUARD_ATTR
from dotmac_kernel.web_deps import require_web_party

OPERATOR_GUARDS = (require_platform_admin, require_platform_web_auth)
_CONVERTORS = frozenset({"str", "int", "float", "uuid", "path"})
_PARAMETER = re.compile(r"{[^{}:]*(?::([^{}]*))?}")


def _calls(dependant: object) -> Iterator[Any]:
    for sub in getattr(dependant, "dependencies", ()):
        yield getattr(sub, "call", None)
        yield from _calls(sub)


def unguarded_routes(
    app: FastAPI,
    *,
    attached: bool,
    operator_console: bool,
    module_api_keys: Mapping[tuple[str, str], str],
    built_in_prefixes: tuple[str, ...],
    declared: Collection[str],
    public_paths: Collection[str] = (),
) -> list[str]:
    """Why this composition may not start; empty when every route is covered.

    A whole app (`attached=False`) is judged on its modules' routes; an attached
    part on every route it serves, its API documentation aside."""
    documentation = {
        app.docs_url,
        app.redoc_url,
        app.openapi_url,
        app.swagger_ui_oauth2_redirect_url,
    } - {None}
    unused = set(declared)
    found: list[str] = []
    for route in iter_effective_routes(app.routes):
        path = route.path
        original = route.original
        if not isinstance(original, APIRoute):
            if isinstance(original, Mount) and not attached:
                continue
            if isinstance(original, Route) and path in documentation:
                continue
            found.append(f"{type(original).__name__} {path or '?'}")
            continue
        calls = set(_calls(route.dependant))
        operator = any(guard in calls for guard in OPERATOR_GUARDS)
        if operator and attached and not operator_console:
            found.append(f"operator guard on {path}")
            continue
        name = str(route.name or "")
        methods = sorted(route.methods or ())
        owned = (
            attached
            or any((method, path) in module_api_keys for method in methods)
            or (name.startswith("web:") and not name.startswith(built_in_prefixes))
        )
        if not owned or operator or path in public_paths:
            continue
        if any(getattr(call, SIGNED_IN_GUARD_ATTR, False) for call in calls):
            continue
        for method in methods:
            entry = f"{method} {path}"
            unused.discard(entry)
            # An attached part has no sign-in limit of the kernel's, so nothing
            # that changes may be open there.
            if entry not in declared or (attached and method not in {"GET", "HEAD"}):
                found.append(f"no sign-in guard on {entry}")
    found.extend(f"unguarded_routes names no unguarded route: {e}" for e in unused)
    return sorted(set(found))


def kernel_sign_in_on(
    app: FastAPI, *, operator_console: bool, attached_part: Collection[Any] = ()
) -> list[str]:
    """The host app's routes that still use the kernel's own sign-in, outside
    the attached part."""
    refused: tuple[Any, ...] = (require_web_party, require_user_auth)
    if not operator_console:
        refused += OPERATOR_GUARDS
    found: list[str] = []

    def walk(routes: Iterable[Any], prefix: str) -> None:
        for route in iter_effective_routes(routes):
            path = f"{prefix}{route.path or ''}"
            if any(route.original is part for part in attached_part):
                continue
            if isinstance(route.original, Mount):
                walk(route.routes or (), path)
            elif any(call in refused for call in _calls(route.dependant)):
                found.append(path)

    walk(app.router.routes, "")
    return found


def _segment_matches(segment: str, part: str) -> bool:
    if "{" not in segment:
        return segment == part
    return compile_path(f"/{segment}")[0].match(f"/{part}") is not None


def may_answer_under(route: Any, prefix: str, *, itself: bool = False) -> bool:
    """Whether a host route could answer some path under `prefix`.

    With `itself`, answering the address `prefix` through a variable segment
    (`/{area}`) counts too.

    True also when it cannot be decided: a route without a path, a custom
    matcher, or a path parameter of a kind the kernel does not know."""
    original = getattr(route, "original", route)
    path = getattr(route, "path", None)
    if not isinstance(original, APIRoute | Route | WebSocketRoute | Mount):
        return True
    if not isinstance(path, str):
        return True
    if any((kind or "str") not in _CONVERTORS for kind in _PARAMETER.findall(path)):
        return True
    wanted = prefix.strip("/").split("/")
    segments = path.split("/")[1:]
    for index, part in enumerate(wanted):
        if index >= len(segments):
            # A mount answers everything beneath its own path.
            return isinstance(original, Mount)
        if ":path}" in segments[index]:
            return True
        if not _segment_matches(segments[index], part):
            return False
    # Longer than the prefix: it answers below it. A mount at the prefix too.
    if len(segments) > len(wanted) or isinstance(original, Mount):
        return True
    return itself or "{" not in path


__all__ = [
    "OPERATOR_GUARDS",
    "kernel_sign_in_on",
    "may_answer_under",
    "unguarded_routes",
]
