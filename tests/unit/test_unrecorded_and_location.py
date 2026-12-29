"""A page that may ask for the location, and fields the history does not hold."""

from dotmac_kernel.doctype import EVERYONE_WITH_THE_RIGHT, kind, none
from dotmac_kernel.middleware.security_headers import (
    SecurityHeadersMiddleware,
    allow_own_location,
)
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.testclient import TestClient


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/here")
    def here(request: Request) -> HTMLResponse:
        allow_own_location(request)
        return HTMLResponse("here")

    @app.get("/data")
    def data(request: Request) -> JSONResponse:
        allow_own_location(request)
        return JSONResponse({})

    @app.get("/other")
    def other() -> HTMLResponse:
        return HTMLResponse("other")

    return TestClient(app)


def _policy(path: str) -> str:
    return _client().get(path).headers["permissions-policy"]


def test_only_the_page_that_asks_may_use_the_location() -> None:
    assert "geolocation=(self)" in _policy("/here")
    assert "camera=()" in _policy("/here")
    assert "geolocation=()" in _policy("/other")
    assert "geolocation=()" in _policy("/data")
    assert "geolocation=()" in _policy("/missing")


def test_a_kind_keeps_the_columns_the_history_does_not_hold() -> None:
    declared = kind(
        "made_up_thing",
        "Thing",
        read="made_up.thing.read",
        change="made_up.thing.change",
        lifecycle=none("none"),
        sees=EVERYONE_WITH_THE_RIGHT,
        unrecorded=("name", "born_on"),
    )
    assert declared.unrecorded == ("name", "born_on")
