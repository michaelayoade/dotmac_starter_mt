"""The EFFECTIVE route set of an app or router, on every supported FastAPI.

Through FastAPI 0.115 ``include_router`` copies the included ``APIRoute``
objects (prefix and dependencies baked in) into ``app.routes``. FastAPI 0.140
instead appends one lazy ``_IncludedRouter`` entry that is NOT an ``APIRoute``
and exposes the flattened, prefix-aware routes through
``effective_route_contexts()``. Any check written as
``for route in app.routes: if isinstance(route, APIRoute)`` therefore sees
nothing under 0.140: an inventory comes back almost empty and a duplicate or
reserved-root route inside an included router is never refused.

``iter_effective_routes`` is the ONE walker every route-enforcing or
route-inventorying kernel check uses. It duck-types on
``effective_route_contexts`` so it never imports FastAPI's private wrapper
class, and on 0.115 it yields every route unchanged.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class EffectiveRoute:
    """One mounted route as it is actually served.

    ``original`` is the route object as authored (use it for ``isinstance``
    kind checks: ``APIRoute``, ``APIWebSocketRoute``, a plain Starlette route,
    a ``Mount``). ``effective`` is the route itself on FastAPI <= 0.115 and the
    prefix-aware effective context on 0.140. ``path``, ``name``, ``methods``,
    ``dependant``, ``matches`` and ``routes`` always describe the SERVED route,
    never the un-prefixed authored one.
    """

    original: Any
    effective: Any

    @property
    def _matcher(self) -> Any:
        # 0.140 keeps a prefixed Starlette copy for non-API routes (plain
        # routes, websockets, mounts); API routes match through the context.
        return getattr(self.effective, "starlette_route", None) or self.effective

    # ``path``/``name``/``methods`` are ``None`` only for a route that has no
    # such attribute (a lazy entry, a bare ``Host``); typed ``Any`` so the
    # APIRoute-narrowed callers keep the typing they had on ``APIRoute``.
    @property
    def path(self) -> Any:
        return getattr(self._matcher, "path", None)

    @property
    def name(self) -> Any:
        return getattr(self._matcher, "name", None)

    @property
    def methods(self) -> Any:
        return getattr(self._matcher, "methods", None)

    @property
    def dependant(self) -> Any:
        return getattr(self.effective, "dependant", None)

    @property
    def routes(self) -> Any:
        """Child routes of a ``Mount``-like route, else ``None``."""
        return getattr(self._matcher, "routes", None)

    def matches(self, scope: Any) -> Any:
        return self._matcher.matches(scope)

    def __getattr__(self, attribute: str) -> Any:
        # Only reached for names not defined above (``endpoint`` and friends).
        if attribute in {"original", "effective"}:
            raise AttributeError(attribute)
        return getattr(self.effective, attribute)


def iter_effective_routes(routes: Iterable[Any]) -> Iterator[EffectiveRoute]:
    """Flatten ``routes`` (``app.routes`` / ``router.routes``) to served routes."""
    for route in routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if callable(contexts):
            for context in contexts():
                yield EffectiveRoute(
                    getattr(context, "original_route", context), context
                )
        else:
            yield EffectiveRoute(route, route)


def includes_unflattened_router(routes: Iterable[Any]) -> bool:
    """Whether ``routes`` holds a lazy included-router entry (FastAPI 0.140)."""
    return any(
        callable(getattr(route, "effective_route_contexts", None)) for route in routes
    )


def unflattened_router_prefixes(routes: Iterable[Any]) -> list[str]:
    """The include prefixes of every lazy included-router entry in ``routes``."""
    return [
        str(getattr(getattr(route, "include_context", None), "prefix", "") or "")
        for route in routes
        if callable(getattr(route, "effective_route_contexts", None))
    ]


__all__ = [
    "EffectiveRoute",
    "includes_unflattened_router",
    "iter_effective_routes",
    "unflattened_router_prefixes",
]
