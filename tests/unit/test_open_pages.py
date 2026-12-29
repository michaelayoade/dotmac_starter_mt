"""An open route is declared or the start refuses it. Written, not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.middleware import rate_limit
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.open_pages import (
    OpenPage,
    OpenPageError,
    OpenPagesMiddleware,
    check_open_pages,
    counts_sign_in,
)
from dotmac_kernel.platform_auth import require_platform_admin
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import compile_path


def _composed(*pages: OpenPage, guarded: bool = True):
    router = APIRouter(dependencies=[Depends(require_csrf)] if guarded else [])

    @router.post("/write/{code}")
    def write(code: str) -> None:
        return None

    app = FastAPI()
    app.include_router(router)
    manifest = SimpleNamespace(code="one", api_routers=(router,), open_pages=pages)
    return app, (manifest,)


def _page(**said) -> OpenPage:
    given = {
        "per_address": (5, 60),
        "max_bytes": 100,
        "form": "csrf",
    }
    return OpenPage("POST", "/write/{code}", "why", **{**given, **said})


def test_an_open_route_nobody_declared_stops_the_start() -> None:
    with pytest.raises(OpenPageError, match="undeclared"):
        check_open_pages(*_composed(), ())


def test_a_declared_form_without_its_token_stops_the_start() -> None:
    with pytest.raises(OpenPageError, match="no form token"):
        check_open_pages(*_composed(_page(), guarded=False), ())


def test_a_declared_route_is_applied() -> None:
    assert len(check_open_pages(*_composed(_page()), ())) == 1


def test_something_sent_names_its_size_and_protection() -> None:
    with pytest.raises(OpenPageError):
        _page(max_bytes=0)
    with pytest.raises(OpenPageError):
        _page(form="")


def test_what_an_uncounted_page_does_is_one_of_three_values() -> None:
    assert _page().uncounted == "refuse"
    assert _page(uncounted="allow").uncounted == "allow"
    with pytest.raises(OpenPageError):
        _page(uncounted="open")


@pytest.mark.parametrize(
    ("uncounted", "status"), [("refuse", 503), ("allow", 200), ("sign_in", 200)]
)
def test_when_the_shared_counter_cannot_count(
    monkeypatch: pytest.MonkeyPatch, uncounted: str, status: int
) -> None:
    def broken(*args: object, **kwargs: object) -> bool:
        raise RuntimeError("no counter")

    monkeypatch.setattr(rate_limit, "public_page_over_limit", broken)
    app = FastAPI()
    table = [("POST", compile_path("/write")[0], _page(uncounted=uncounted))]
    app.add_middleware(OpenPagesMiddleware, table=table)

    @app.post("/write")
    def write() -> None:
        return None

    assert TestClient(app).post("/write").status_code == status


def _module(router: APIRouter) -> tuple[FastAPI, tuple[SimpleNamespace, ...]]:
    app = FastAPI()
    app.include_router(router)
    manifest = SimpleNamespace(code="one", api_routers=(router,), open_pages=())
    return app, (manifest,)


def test_a_modules_websocket_stops_the_start() -> None:
    router = APIRouter()

    @router.websocket("/live")
    async def live(socket: WebSocket) -> None:
        await socket.close()

    with pytest.raises(OpenPageError, match="websocket"):
        check_open_pages(*_module(router), ())


def test_a_route_class_of_its_own_stops_the_start_even_when_guarded() -> None:
    class Own(APIRoute):
        pass

    router = APIRouter(route_class=Own, dependencies=[Depends(require_platform_admin)])

    @router.get("/own")
    def own() -> None:
        return None

    with pytest.raises(OpenPageError, match="route class"):
        check_open_pages(*_module(router), ())


def _web(*, entry: bool, counted: bool, signs_in: bool = True):
    """A web surface's form, as the registry says it."""
    router = APIRouter()

    def submit() -> None:
        return None

    router.post("/in", name="submit")(counts_sign_in(submit) if counted else submit)
    app = FastAPI()
    app.include_router(router)
    surface = SimpleNamespace(
        owner="one",
        built_in=False,
        contribution=SimpleNamespace(facet="staff", code="s", routers=(router,)),
    )
    facet = SimpleNamespace(
        code="staff",
        authentication_profile="session" if signs_in else None,
        login_route=None,
        logout_route=None,
    )
    registry = SimpleNamespace(
        surfaces=(surface,),
        facet=lambda code: facet,
        authentication_profile=lambda code: SimpleNamespace(provider=object()),
        is_entry_route=lambda **said: entry,
    )
    manifest = SimpleNamespace(code="one", api_routers=(), open_pages=())
    return app, (manifest,), registry


@pytest.mark.parametrize(("entry", "signs_in"), [(True, True), (False, False)])
def test_an_open_page_of_a_web_surface_is_declared(entry, signs_in) -> None:
    app, manifests, registry = _web(entry=entry, counted=False, signs_in=signs_in)
    with pytest.raises(OpenPageError, match="undeclared"):
        check_open_pages(app, manifests, (), registry=registry)


@pytest.mark.parametrize(("entry", "counted"), [(True, True), (False, False)])
def test_a_counted_sign_in_and_a_signed_in_page_need_no_declaration(
    entry, counted
) -> None:
    app, manifests, registry = _web(entry=entry, counted=counted)
    assert check_open_pages(app, manifests, (), registry=registry) == []


def test_an_applications_own_open_route_is_refused() -> None:
    """Written, not run: no module owns it, so nothing can declare it."""
    app = FastAPI()

    @app.post("/own")
    def own() -> None: ...

    with pytest.raises(OpenPageError, match="the application: POST /own"):
        check_open_pages(app, (), ())
    check_open_pages(app, (), (), unguarded=("POST /own",))
