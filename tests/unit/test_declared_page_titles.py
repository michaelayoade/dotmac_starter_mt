"""A declared page's title is written once, on its `WebPage`.

A handler that also passes `page_title` answers 500 in the composed app, and a
test that mounts the bare router does not see it. The rule itself, and what it
follows, stand in `scripts/page_titles.py`.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from dotmac_kernel.templating import titled
from dotmac_kernel.web_surfaces import ResolvedWebPage, SurfaceContext
from starlette.requests import Request

from scripts.page_titles import (
    Page,
    _registered,
    every_page,
    findings,
    titling_modules,
    unreached,
)

_MODULE = __name__


def _titled_here() -> dict[str, str]:
    return {"page_title": "Planted"}


def _through_a_helper() -> dict[str, str]:
    return _titled_here()


def _set_later() -> dict[str, str]:
    context: dict[str, str] = {}
    context["page_title"] = "Planted"
    return context


def _own_name_of_a_helper(_titled_here: str) -> str:
    return _titled_here


def _with_the_shared_one(request: Request) -> dict[str, str]:
    return titled(request, "Drawn after a press")


def _planted(handler: object, declared: bool = True) -> Page:
    assert callable(handler)
    return Page("planted", "s", "page", handler, declared)


@pytest.mark.parametrize("handler", [_through_a_helper, _set_later])
def test_the_rule_sees_a_title_beside_the_declared_one(handler: object) -> None:
    assert findings([_planted(handler)])
    # a press draws its page without a declared one
    assert not findings([_planted(handler, declared=False)])


@pytest.mark.parametrize("handler", [_own_name_of_a_helper, _with_the_shared_one])
def test_what_is_no_second_title_is_left_alone(handler: object) -> None:
    assert not findings([_planted(handler)])


def test_a_title_no_route_leads_to_is_said() -> None:
    assert f"{_MODULE}._set_later" in unreached([_planted(_titled_here)], [_MODULE])
    assert not unreached([_planted(_set_later), _planted(_through_a_helper)], [_MODULE])


@pytest.mark.parametrize(
    "page", [ResolvedWebPage(title="Declared"), None], ids=["declared", "press"]
)
def test_the_shared_title_steps_back_for_a_declared_one(
    page: ResolvedWebPage | None,
) -> None:
    """The one function draws a declared page and the answer to a press on it."""
    request = Request(
        {"type": "http", "method": "GET", "path": "/", "headers": [], "app": None}
    )
    request.state.surface_context = replace(SurfaceContext.empty(), page=page)
    given = titled(request, "Its record")
    assert given == ({} if page else {"page_title": "Its record"})


def test_no_declared_page_passes_a_second_title() -> None:
    pages = every_page()
    assert sum(page.declared for page in pages) > 1000, "too few pages were found"
    assert not findings(pages)
    assert not unreached(pages, titling_modules())
    assert {place[0] for place in _registered()} == {
        "dotmac_kernel.lists",
        "dotmac_kernel.page_types",
        "dotmac_kernel.records",
    }
