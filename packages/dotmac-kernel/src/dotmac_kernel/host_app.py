"""What an app that attached Starter's modules needs from the attached part: its
own view of a request, and the module pages a person may open for its own menu.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Final

from fastapi import FastAPI, Request
from sqlalchemy.orm import Session

from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.web_surfaces import ResolvedWebNavItem

logger = logging.getLogger(__name__)

#: Request-scope key under which the app's own scope is kept.
HOST_SCOPE_KEY: Final[str] = "dotmac_host_scope"
#: `app.state` attribute of the host app holding the attached part.
MODULES_ATTR: Final[str] = "dotmac_modules"


def host_request(request: Request) -> Request:
    """The app's own view of this request, or the request itself when nothing
    was attached. What a `PersonSource` sets on its `state` is seen by the app's
    middleware."""
    scope = request.scope.get(HOST_SCOPE_KEY)
    return request if scope is None else Request(scope, request.receive)


def module_links(request: Request) -> tuple[ResolvedWebNavItem, ...]:
    """The menu entries of the attached modules the signed-in person may open,
    for the app's OWN pages. `request` is the app's request.

    Person, rights and capabilities are read now, from the `PersonSource` and the
    database the pages themselves use, so the menu offers what the page would
    allow. Empty when nothing is attached or nobody is signed in, and when the
    source fails: the app's page is drawn, without these entries."""
    from dotmac_kernel.web_runtime import _resolved_navigation

    modules: FastAPI | None = getattr(request.app.state, MODULES_ATTR, None)
    if modules is None:
        return ()
    accepted = modules.state.facet_audiences
    inner = Request(
        {
            **request.scope,
            "app": modules,
            "state": dict(request.scope.get("state") or {}),
            HOST_SCOPE_KEY: request.scope,
        }
    )
    try:
        person = modules.state.person_source.identify(
            inner,
            tenant=getattr(request.state, "tenant", None),
            surface="web",
            audiences=frozenset().union(*accepted.values()),
        )
    except Exception as exc:
        # Class name only: the text can carry a token or a row.
        logger.error("no module links: %s", type(exc).__name__)
        return ()
    if not isinstance(person, SignedInPerson):
        return ()
    registry = modules.state.web_surface_registry
    facets = [f for f in registry.facets if person.audience in accepted.get(f.code, ())]
    scope = {**inner.scope, "state": {"tenant": SimpleNamespace(id=person.tenant_id)}}

    def links(db: Session | None) -> tuple[ResolvedWebNavItem, ...]:
        return tuple(
            item
            for facet in facets
            for item in _resolved_navigation(
                Request(scope), registry=registry, facet=facet, party=person, db=db
            )
        )

    codes = {facet.code for facet in facets}
    if not any(
        item.required_capabilities or item.shown_when is not None
        for surface in registry.surfaces
        if surface.contribution.facet in codes
        for item in surface.navigation
    ):
        return links(None)
    runtime = resolve_database_runtime()
    with runtime.session_factory() as db, runtime.tenant_scope(db, person.tenant_id):
        return links(db)


__all__ = ["HOST_SCOPE_KEY", "MODULES_ATTR", "host_request", "module_links"]
