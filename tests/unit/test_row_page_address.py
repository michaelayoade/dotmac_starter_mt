"""The page of a list's row is its own module's, whichever page asks for it.

A form under /admin/lists stands in the shared surface; the redirect after "New
user" looked for the user's page there and answered 500 after the save.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_staff_workspace.list_routes import row_page_path
from fastapi import FastAPI, Request


def _asked(surface: str, *names: tuple[str, str], facet: str = "staff_admin"):
    app = FastAPI()
    for name, path in names:
        app.add_api_route(path, lambda: None, name=name)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"host", b"made-up.example")],
        "scheme": "https",
        "query_string": b"",
        "app": app,
        "router": app.router,
    }
    request = Request(scope)
    request.state.surface_context = SimpleNamespace(
        facet=facet, owner=surface, surface=surface
    )
    return request


_USER = ("web:staff_admin:people:access:detail", "/access/{party_id}")
_OTHER = ("web:staff_admin:numbers:pages:detail", "/numbering/series")


@pytest.mark.parametrize("surface", ["people", "lists"])
def test_the_owner_s_page_is_found_from_any_surface(surface: str) -> None:
    request = _asked(surface, _USER, _OTHER)
    page = row_page_path(request, "people", "detail", "party_id", "7")
    assert page == "/access/7"


def test_a_page_that_takes_no_id_gets_it_in_the_query() -> None:
    request = _asked("lists", _USER, _OTHER)
    page = row_page_path(request, "numbers", "detail", "code", "a b")
    assert page == "/numbering/series?code=a+b"


@pytest.mark.parametrize(
    "names",
    [(_OTHER,), (_USER, ("web:staff_admin:people:more:detail", "/more/{party_id}"))],
    ids=["none", "two"],
)
def test_a_page_not_mounted_exactly_once_is_refused(names) -> None:
    with pytest.raises(LookupError):
        row_page_path(_asked("lists", *names), "people", "detail", "party_id", "7")


def test_a_router_without_surfaces_keeps_its_own_name() -> None:
    request = _asked("", ("detail", "/access/{party_id}"), facet="")
    assert row_page_path(request, "people", "detail", "party_id", "7") == "/access/7"
