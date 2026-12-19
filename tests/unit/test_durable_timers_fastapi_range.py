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
from pathlib import Path

import fastapi
import pytest
import starlette
from fastapi import FastAPI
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
        ("GET", "/admin/jobs"),
        ("POST", "/admin/jobs/{module_code}/{job_code}/run"),
        ("POST", "/admin/jobs/{module_code}/{job_code}/pause"),
        ("POST", "/admin/jobs/{module_code}/{job_code}/resume"),
    }
    assert expected <= operations
    assert "JobRead" in schema["components"]["schemas"]
    assert "CommandResult" in schema["components"]["schemas"]
