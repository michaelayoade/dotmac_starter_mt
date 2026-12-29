"""What an outsider can make the app read before anyone knows who they are."""

from __future__ import annotations

from dotmac_kernel.middleware.csrf import (
    MAX_FORM_FILES,
    CSRFMiddleware,
    require_csrf,
)
from fastapi import Depends, FastAPI, Form, Request
from fastapi.testclient import TestClient


def _client(**how: int | bool) -> TestClient:
    app = FastAPI()

    @app.post("/send", dependencies=[Depends(require_csrf)])
    async def send(request: Request) -> None:
        await request.form()

    app.add_middleware(CSRFMiddleware, secret="s" * 32, **how)
    return TestClient(app)


def test_a_form_past_the_limit_is_refused_while_it_is_read() -> None:
    answer = _client(enabled=False, max_form_bytes=1000).post(
        "/send", files={"f": b"x" * 2000}
    )
    assert answer.status_code == 413


def test_a_form_without_files_has_a_smaller_limit() -> None:
    client = _client(enabled=False, max_plain_form_bytes=1000)
    assert client.post("/send", data={"a": "x" * 2000}).status_code == 413
    assert client.post("/send", files={"f": b"x" * 2000}).status_code == 200


def test_the_number_of_files_is_limited() -> None:
    files = [(f"f{n}", ("a.pdf", b"x")) for n in range(MAX_FORM_FILES + 1)]
    assert _client().post("/send", files=files).status_code == 400


def test_a_body_that_is_no_form_is_limited_too() -> None:
    client = _client(enabled=False, max_body_bytes=1000)
    answer = client.post(
        "/send", content=b"x" * 2000, headers={"content-type": "application/json"}
    )
    assert answer.status_code == 413


def test_the_number_of_files_holds_where_the_page_takes_its_fields() -> None:
    app = FastAPI()

    @app.post("/send", dependencies=[Depends(require_csrf)])
    def send(name: str = Form("")) -> None:
        return None

    app.add_middleware(CSRFMiddleware, secret="s" * 32)
    files = [(f"f{n}", ("a.pdf", b"x")) for n in range(MAX_FORM_FILES + 1)]
    assert TestClient(app).post("/send", files=files).status_code == 400
