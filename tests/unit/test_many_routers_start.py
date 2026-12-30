"""An application of many routers starts and stops (run 52640373176), and a start
that fails says why in the log."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import uvicorn
from dotmac_kernel import FeatureManifest, ProductAssemblySpec, create_app
from dotmac_kernel._router_starts import start_side_by_side, starts_of
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.exceptions import StartRefused
from dotmac_kernel.monitoring import MonitoringSettings
from dotmac_kernel.monitoring.logs import install_logging, uninstall_logging
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from tests.unit.log_wait import written


def _started(app: FastAPI) -> Any:
    """Started and stopped, as a server does; what the start gave."""

    async def walk() -> Any:
        async with app.router.lifespan_context(app) as state:
            return state

    return asyncio.run(walk())


def test_more_routers_than_calls_may_go_deep() -> None:
    """FastAPI alone runs the app's own start below every router's: 200 routers,
    more than 200 calls deep."""
    deep: list[int] = []

    @asynccontextmanager
    async def own(_app: object) -> AsyncIterator[None]:
        frame, number = sys._getframe(), 0
        while frame.f_back is not None:
            frame, number = frame.f_back, number + 1
        deep.append(number)
        yield

    def of(number: int) -> FastAPI:
        app = FastAPI(lifespan=own)
        for _ in range(number):
            app.include_router(APIRouter())
        return app

    _started(of(200))
    for number in (200, sys.getrecursionlimit()):
        app = of(number)
        start_side_by_side(app)
        _started(app)
    before, *after = deep
    assert before > 200 > max(after) and len(set(after)) == 1, deep


def test_every_start_runs_in_its_order_and_stops_in_the_reverse() -> None:
    said: list[str] = []

    def working(name: str, **state: object) -> Any:
        @asynccontextmanager
        async def lifespan(_app: object) -> AsyncIterator[dict[str, object]]:
            said.append(f"{name} starts")
            yield {"who": name, **state}
            said.append(f"{name} stops")

        return lifespan

    def composed() -> FastAPI:
        app = FastAPI(lifespan=working("app"))
        inner = APIRouter(lifespan=working("inner", of="inner"))
        outer = APIRouter(lifespan=working("outer"))
        outer.include_router(inner)
        last = APIRouter()
        last.on_startup.append(lambda: said.append("last starts"))
        last.on_shutdown.append(lambda: said.append("last stops"))
        app.include_router(outer)
        app.include_router(last)
        return app

    def walked(app: FastAPI) -> tuple[list[str], dict[str, Any]]:
        said.clear()
        state = _started(app)
        return list(said), state

    before, after = composed(), composed()
    start_side_by_side(after)
    assert walked(after) == walked(before)
    assert said[:4] == ["app starts", "outer starts", "inner starts", "last starts"]
    assert walked(after)[1] == {"who": "app", "of": "inner"}


def test_a_start_that_fails_stops_what_had_started() -> None:
    said: list[str] = []

    @asynccontextmanager
    async def first(_app: object) -> AsyncIterator[None]:
        said.append("starts")
        try:
            yield
        finally:
            said.append("stops")

    @asynccontextmanager
    async def second(_app: object) -> AsyncIterator[None]:
        raise ValueError("no")
        yield

    app = FastAPI(lifespan=first)
    app.include_router(APIRouter(lifespan=second))
    start_side_by_side(app)
    with pytest.raises(ValueError, match="no"):
        _started(app)
    assert said == ["starts", "stops"]


def test_a_composed_application_leaves_no_start_inside_another() -> None:
    routers = tuple(APIRouter() for _ in range(3))
    app = create_app(
        ProductAssemblySpec(
            api_documentation=api_documentation_policy("development"),
            name="many",
            modules=[
                FeatureManifest(name=f"m{number}", routers=[router])
                for number, router in enumerate(routers)
            ],
        )
    )
    # another one around it would be found here as FastAPI's own
    assert len(starts_of(app.router.lifespan_context)) == 1
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize(
    "fault, words",
    [
        (ValueError("private-value"), False),
        (StartRefused("SOME_SETTING is not set"), True),
    ],
)
def test_the_servers_line_of_a_failed_start_says_type_and_place(
    capsys: pytest.CaptureFixture[str], fault: Exception, words: bool
) -> None:
    @asynccontextmanager
    async def refuses(_app: object) -> AsyncIterator[None]:
        raise fault
        yield

    uninstall_logging()
    install_logging(MonitoringSettings(service_name="svc"), "web")
    server = uvicorn.Server(
        uvicorn.Config(
            FastAPI(lifespan=refuses), host="127.0.0.1", port=0, log_config=None
        )
    )
    server.run()
    assert not server.started
    written()
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    (line,) = (one for one in lines if "exception" in one)
    assert line["logger"] == "uvicorn.error" and line["level"] == "ERROR"
    assert line["exception"].startswith(type(fault).__name__)
    assert "test_many_routers_start.py:" in line["exception"]
    assert (str(fault) in json.dumps(lines)) is words
