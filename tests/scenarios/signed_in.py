"""A staff member's request for a page drawn from declarations (a dashboard):
the application and the signed-in person. What they may see is the product's
own answer, from the roles they hold. The template is not drawn (``not_drawn``):
what it is given comes back.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.testing.commands import planted
from dotmac_staff_workspace import dashboards
from starlette.requests import Request

from app.example.main import app


def not_drawn(
    request: Any,
    name: str,
    context: dict[str, Any] | None = None,
    status_code: int = 200,
    **_: Any,
) -> Any:
    """The one stand-in for drawing a page: what the page was given, and nothing
    else. It decides nothing, and a walk that uses it doesn't prove that a
    person sees anything."""
    return SimpleNamespace(
        headers={}, template=name, context=context, status_code=status_code
    )


@contextmanager
def signed_in(ctx: ListContext, path: str) -> Iterator[tuple[Request, Any, Any]]:
    """``(request, tenant, party)`` for a GET of ``path`` by ``ctx``'s person."""
    party = ctx.db.get(Party, ctx.actor.id)
    tenant = SimpleNamespace(id=ctx.tenant_id)
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "https",
            "server": ("walk.invalid", 443),
            "path": path,
            "root_path": "",
            "query_string": b"",
            "headers": [],
            "app": app,
            "router": app.router,
            "state": {"tenant": tenant},
        }
    )

    with planted(dashboards, "render", not_drawn):
        yield request, tenant, party
