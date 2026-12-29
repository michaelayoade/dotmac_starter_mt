"""A save the database ended for another's sake says "try again" (D-1058).
The database errors are made up; no real deadlock is provoked."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.errors import register_error_handlers
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError


@pytest.mark.parametrize(
    ("sqlstate", "status", "code"),
    [
        ("40P01", 409, "busy"),
        ("55P03", 409, "busy"),
        ("08006", 500, "internal_error"),
        (None, 500, "internal_error"),
    ],
)
def test_the_answer_to_a_database_error(
    sqlstate: str | None, status: int, code: str
) -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/save")
    def save() -> None:
        raise OperationalError("x", {}, SimpleNamespace(sqlstate=sqlstate))

    answer = TestClient(app, raise_server_exceptions=False).post("/save")

    assert (answer.status_code, answer.json()["code"]) == (status, code)
