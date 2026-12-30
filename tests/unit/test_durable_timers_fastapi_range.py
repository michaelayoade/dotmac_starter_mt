"""``dotmac-durable-timers`` supports the same FastAPI range as the Kernel.

The static half runs everywhere. The framework half builds the module's JSON
and page routers on whichever FastAPI is installed and walks every dependency
and response model (OpenAPI generation analyses them all) without a database.
The ``console-document-policy`` CI job runs this file against exactly FastAPI
0.140.13 and Starlette 1.10.0 and sets the ``TIMERS_EXPECT_*`` variables, so the
run fails rather than passing on a different framework version.
"""

from __future__ import annotations

import os
import tomllib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import fastapi
import pytest
import starlette
from fastapi import FastAPI
from fastapi.testclient import TestClient
from packaging.specifiers import SpecifierSet

REPO_ROOT = Path(__file__).resolve().parents[2]


def _fastapi_range(package: str) -> str:
    data = tomllib.loads(
        (REPO_ROOT / "packages" / package / "pyproject.toml").read_text()
    )
    return data["tool"]["poetry"]["dependencies"]["fastapi"]


def test_declared_range_admits_the_newest_supported_fastapi() -> None:
    declared = _fastapi_range("dotmac-durable-timers")
    assert declared == _fastapi_range("dotmac-kernel")
    spec = SpecifierSet(declared)
    assert spec.contains("0.140.13")
    assert spec.contains("0.111.0")
    assert not spec.contains("0.141.0")


def test_the_job_runs_the_framework_it_claims_to() -> None:
    expected_fastapi = os.environ.get("TIMERS_EXPECT_FASTAPI")
    expected_starlette = os.environ.get("TIMERS_EXPECT_STARLETTE")
    if expected_fastapi is not None:
        assert fastapi.__version__ == expected_fastapi
    if expected_starlette is not None:
        assert starlette.__version__ == expected_starlette


@pytest.fixture
def app() -> FastAPI:
    from dotmac_durable_timers import router, web

    application = FastAPI()
    application.include_router(router.router, prefix="/api")
    application.include_router(web.router, prefix="/admin")
    return application


def test_json_and_page_routes_are_analysed_by_the_installed_framework(
    app: FastAPI,
) -> None:
    schema = app.openapi()
    operations = {
        (method.upper(), path)
        for path, item in schema["paths"].items()
        for method in item
    }
    expected = {
        ("GET", "/api/durable-timers/jobs"),
        ("GET", "/api/durable-timers/dead-letters"),
        ("POST", "/api/durable-timers/jobs/{module_code}/{job_code}/run"),
        ("POST", "/api/durable-timers/jobs/{module_code}/{job_code}/pause"),
        ("POST", "/api/durable-timers/jobs/{module_code}/{job_code}/resume"),
        ("PUT", "/api/durable-timers/jobs/{module_code}/{job_code}/schedule"),
        ("DELETE", "/api/durable-timers/jobs/{module_code}/{job_code}/schedule"),
        ("GET", "/admin/jobs"),
        ("POST", "/admin/jobs/{module_code}/{job_code}/run"),
        ("POST", "/admin/jobs/{module_code}/{job_code}/pause"),
        ("POST", "/admin/jobs/{module_code}/{job_code}/resume"),
    }
    assert expected <= operations
    assert "JobRead" in schema["components"]["schemas"]
    assert "CommandResult" in schema["components"]["schemas"]


def _view(**overrides: object) -> object:
    from dotmac_durable_timers import admin

    base: dict[str, object] = {
        "module_code": "m",
        "job_code": "j",
        "description": "",
        "cadence": "every 5 minutes",
        "paused": False,
        "paused_at": None,
        "paused_by": None,
        "generation": None,
        "next_due_at": None,
        "last_run_at": None,
        "last_outcome": None,
        "last_detail": None,
        "consecutive_failures": 0,
        "dead_lettered_at": None,
        "dead_letter_generation": None,
    }
    base.update(overrides)
    return admin.JobView(**base)


def test_json_responses_serialize_on_the_installed_framework(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request is actually sent and the response serialized, database-free."""
    from dotmac_durable_timers import admin, router, runtime
    from dotmac_kernel.deps import get_db, require_tenant

    tenant = SimpleNamespace(id=uuid.uuid4())
    actor = SimpleNamespace(id=uuid.uuid4())
    catalogue = SimpleNamespace(
        get=lambda module_code, job_code: SimpleNamespace(
            module_code=module_code, spec=SimpleNamespace(code=job_code)
        )
    )
    provided = {
        get_db: lambda: object(),
        require_tenant: lambda: tenant,
        runtime.request_catalogue: lambda: catalogue,
        runtime.utc_now: lambda: datetime(2030, 1, 1, tzinfo=UTC),
    }
    for route in router.router.routes:
        for dependency in route.dependant.dependencies:
            app.dependency_overrides[dependency.call] = provided.get(
                dependency.call, lambda: actor
            )

    stamp = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
    dead = _view(
        module_code="a",
        job_code="dead",
        description="d",
        paused=True,
        paused_at=stamp,
        paused_by="someone",
        generation=3,
        next_due_at=stamp,
        last_run_at=stamp,
        last_outcome="failed",
        last_detail="x",
        consecutive_failures=2,
        dead_lettered_at=stamp,
        dead_letter_generation=3,
    )
    bare = _view(module_code="b", job_code="bare")
    monkeypatch.setattr(admin, "list_jobs", lambda *a, **k: [dead, bare])
    monkeypatch.setattr(admin, "pause", lambda *a, **k: True)
    monkeypatch.setattr(router, "_audit", lambda *a, **k: None)

    client = TestClient(app)
    listed = client.get("/api/durable-timers/jobs")
    assert listed.status_code == 200
    rows = listed.json()
    assert len(rows) == 2
    fields = set(router.JobRead.model_fields)
    assert all(set(row) == fields for row in rows)
    assert datetime.fromisoformat(rows[0]["next_due_at"]) == stamp
    assert rows[1]["next_due_at"] is None and rows[1]["paused_by"] is None

    letters = client.get("/api/durable-timers/dead-letters")
    assert letters.status_code == 200
    assert [row["job_code"] for row in letters.json()] == ["dead"]

    paused = client.post("/api/durable-timers/jobs/a/dead/pause")
    assert paused.status_code == 200
    assert paused.json() == {"module_code": "a", "job_code": "dead", "changed": True}
