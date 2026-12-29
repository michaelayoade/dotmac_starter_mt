"""A stranger reads no refusal's reason on a page open before sign-in; somebody
else reads it as before. Written, not run."""

from __future__ import annotations

import pytest
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.open_pages import OpenPage, OpenPagesMiddleware
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import compile_path

_WHY = "Ada Obi already closed this opening."
_REFUSALS = {
    "conflict": (ConflictError(_WHY, code="wrong_state"), 409),
    "bad-request": (BadRequestError(_WHY), 400),
}


def _client() -> TestClient:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/open/{which}")
    @app.get("/signed-in/{which}")
    def refuse(which: str) -> None:
        raise _REFUSALS[which][0]

    page = OpenPage(
        "GET", "/open/{which}", "why", per_address=(50, 60), uncounted="allow"
    )
    table = [("GET", compile_path(page.path)[0], page)]
    app.add_middleware(OpenPagesMiddleware, table=table)
    return TestClient(app)


@pytest.mark.parametrize(
    ("which", "code"), [("conflict", "conflict"), ("bad-request", "bad_request")]
)
def test_an_open_page_says_no_reason(which: str, code: str) -> None:
    answer = _client().get(f"/open/{which}")
    assert answer.status_code == _REFUSALS[which][1]
    assert answer.json()["code"] == code
    assert answer.json()["message"] == "That could not be done."
    assert "Ada" not in answer.text


def test_elsewhere_the_reason_is_read() -> None:
    answer = _client().get("/signed-in/conflict")
    assert answer.status_code == 409
    assert (answer.json()["code"], answer.json()["message"]) == ("wrong_state", _WHY)
