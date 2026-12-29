"""Start-up refusals that keep the commit-before-answer guarantee honest."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import dotmac_kernel.app_factory as factory
import fastapi
import pytest
from dotmac_kernel import create_app, deps
from dotmac_kernel import request_sessions as request_sessions_module
from dotmac_kernel.request_session_checks import (
    SaveTimingProbeError,
    check_fastapi_supported,
    check_route_sessions,
    run_save_timing_probe,
)
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from tests.compatibility.test_browser_document_policy import spec

NEW = fastapi.__version__.startswith("0.140")

# Every app built here installs its own catalogues.
pytestmark = pytest.mark.usefixtures("kept_catalogues")


@pytest.fixture
def started(monkeypatch):
    from dotmac_kernel.middleware.tenant import TenantResolverMiddleware

    monkeypatch.setattr(factory.settings, "environment", "dev")
    monkeypatch.setattr(factory.settings, "seed_on_startup", False)
    monkeypatch.setattr(factory.settings, "rate_limit_enabled", False)
    monkeypatch.setattr(factory, "_required_setting_errors", lambda: [])
    monkeypatch.setattr(factory, "_tenancy_errors", lambda: [])
    tenant = SimpleNamespace(id=uuid.uuid4(), slug="startup")
    monkeypatch.setattr(TenantResolverMiddleware, "_resolve", lambda self, host: tenant)
    monkeypatch.setattr(TenantResolverMiddleware, "_allow", lambda self, value: value)


@pytest.mark.parametrize(
    "version", ["0.118.0", "0.119.3", "0.120.4", "0.141.0", "1.0.0"]
)
def test_unsupported_fastapi_versions_are_refused(version):
    with pytest.raises(RuntimeError, match="FastAPI"):
        check_fastapi_supported(version)


@pytest.mark.parametrize(
    "version", ["0.111.0", "0.115.14", "0.117.1", "0.121.0", "0.140.13"]
)
def test_supported_fastapi_versions_pass(version):
    check_fastapi_supported(version)


def test_create_app_refuses_an_unsupported_version(started, monkeypatch):
    monkeypatch.setattr(fastapi, "__version__", "0.120.4")
    with pytest.raises(RuntimeError, match="0.120.4"):
        create_app(_app_spec())


def test_the_probe_passes_on_the_installed_fastapi():
    asyncio.run(run_save_timing_probe())


def test_the_probe_refuses_when_the_inner_stack_key_is_gone(monkeypatch):
    monkeypatch.setattr(request_sessions_module, "FUNCTION_STACK_KEY", "gone")
    if not NEW:
        # FastAPI 0.115 closes dependencies before the response is returned and
        # needs no inner stack: the order is kept without the key.
        asyncio.run(run_save_timing_probe())
        return
    with pytest.raises(SaveTimingProbeError):
        asyncio.run(run_save_timing_probe())


def test_the_probe_refuses_a_commit_that_comes_after_the_start(monkeypatch):
    """A fake adapter that commits late must be caught on either version."""
    import dotmac_kernel.request_session_checks as checks

    def late(connection, runtime, tenant_id):
        db = next(runtime.request_session(tenant_id))
        yield db  # never registers or commits early; commit comes at the very end
        db.commit()

    monkeypatch.setattr(checks, "serve_request_session", late)
    if not NEW:
        # On 0.115 even this adapter commits in time: dependencies close first.
        asyncio.run(run_save_timing_probe())
        return
    with pytest.raises(SaveTimingProbeError):
        asyncio.run(run_save_timing_probe())


def _plain_spec():
    from dotmac_kernel.api_documentation import api_documentation_policy
    from dotmac_kernel.assembly import ProductAssemblySpec

    return ProductAssemblySpec(
        name="startup-test", api_documentation=api_documentation_policy("development")
    )


def _app_spec():
    return spec() if NEW else _plain_spec()


def test_startup_runs_the_probe_and_a_normal_app_starts(started):
    with TestClient(create_app(_app_spec())) as client:
        assert client.get("/health").status_code == 200


def test_startup_refuses_to_run_when_the_probe_fails(started, monkeypatch):
    async def failing():
        raise SaveTimingProbeError("no")

    monkeypatch.setattr(factory, "run_save_timing_probe", failing)
    with pytest.raises(SaveTimingProbeError):
        with TestClient(create_app(_app_spec())):
            pass


def test_o8_a_function_scoped_kernel_session_is_refused_at_start(started):
    if not NEW:  # the argument does not exist before FastAPI 0.121
        with pytest.raises(TypeError):
            Depends(deps.get_db, scope="function")
        return
    with pytest.raises(RuntimeError, match="scope='function'"):
        create_app(spec(router_dependencies=(Depends(deps.get_db, scope="function"),)))


def test_an_app_adapter_without_the_helper_is_refused_on_new_fastapi(monkeypatch):
    runtime_holder = SimpleNamespace()

    def hand_written(request):
        yield from runtime_holder.runtime.request_session(None)

    def helped(request):
        yield from request_sessions_module.serve_request_session(
            request, runtime_holder.runtime, None
        )

    monkeypatch.setattr(fastapi, "__version__", "0.140.13")
    app = FastAPI()
    app.get("/bad")(lambda db=Depends(hand_written): {})
    with pytest.raises(RuntimeError, match="without serve_request_session"):
        check_route_sessions(app)
    good = FastAPI()
    good.get("/ok")(lambda db=Depends(helped): {})
    check_route_sessions(good)


def test_a_server_sent_events_route_taking_a_session_directly_is_refused():
    if not NEW:  # server-sent events exist from FastAPI 0.135
        assert not hasattr(fastapi, "sse")
        return
    from fastapi.sse import EventSourceResponse

    app = FastAPI()

    @app.get("/events", response_class=EventSourceResponse)
    async def events(db=Depends(deps.get_db)):
        yield {"x": 1}

    with pytest.raises(RuntimeError, match="server-sent-events"):
        check_route_sessions(app)

    guarded = FastAPI()

    def guard(db=Depends(deps.get_db)):
        return None

    @guarded.get(
        "/events", response_class=EventSourceResponse, dependencies=[Depends(guard)]
    )
    async def events_ok():
        yield {"x": 1}

    check_route_sessions(guarded)  # a guard using the session is fine
