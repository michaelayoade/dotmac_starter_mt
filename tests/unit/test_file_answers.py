"""The shared half of an app's running test: files come through the export gate."""

from __future__ import annotations

import pytest
from dotmac_kernel.list_export import ExportResult
from dotmac_kernel.testing.file_answers import FileAnswers
from fastapi import FastAPI, Response
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient


def _made(body: bytes) -> ExportResult:
    return ExportResult(body=body, filename="a.csv", headers={}, row_count=1)


def _app(by_hand: bool = True) -> FastAPI:
    app = FastAPI()

    def csv(body: bytes) -> Response:
        return Response(body, media_type="text/csv")

    app.get("/gate")(lambda: csv(_made(b"a,b\n").body))
    if by_hand:
        app.get("/by-hand")(lambda: csv(b"c,d\n"))
    app.get("/stored/one")(lambda: csv(b"e,f\n"))
    app.get("/paper")(lambda: Response(b"%PDF", media_type="application/pdf"))
    app.get("/page")(lambda: {"a": 1})
    if by_hand:
        app.get("/marked")(
            lambda: Response(b"x", headers={"content-disposition": "attachment"})
        )
    return app


_DOCS = ("/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc")


def _asked(*paths: str, by_hand: bool = True) -> FileAnswers:
    with FileAnswers(_app(by_hand), other={"GET /stored/one"}) as answers:
        client = TestClient(answers)
        for path in paths:
            client.get(path)
    return answers


def test_gate_stored_pdf_and_pages_pass() -> None:
    paths = ("/gate", "/stored/one", "/paper", "/page", *_DOCS)
    answers = _asked(*paths, by_hand=False)
    answers.check(reached={"/gate"}, no_file={f"GET {path}" for path in _DOCS})


@pytest.mark.parametrize("path", ["/by-hand", "/marked"])
def test_a_file_the_gate_did_not_make_fails(path: str) -> None:
    with pytest.raises(AssertionError, match=path):
        _asked(path).check(reached=set())


def test_a_route_that_was_not_reached_fails() -> None:
    with pytest.raises(AssertionError, match="/gate"):
        _asked("/page").check(reached={"/gate"})


def test_the_gate_is_left_as_it_was() -> None:
    before = ExportResult.__init__
    _asked("/gate")
    assert ExportResult.__init__ is before


def _all_routes(answers: FileAnswers) -> set[str]:
    return {
        "GET /by-hand",
        "GET /marked",
        "GET /openapi.json",
        "GET /docs",
        "GET /docs/oauth2-redirect",
        "GET /redoc",
    }


def test_a_route_that_is_not_accounted_for_fails() -> None:
    answers = _asked("/gate", "/stored/one", "/paper", "/page")
    with pytest.raises(AssertionError, match="GET /by-hand"):
        answers.check(reached={"/gate"})


def test_a_refused_request_does_not_account_for_a_route() -> None:
    app = FastAPI()
    app.get("/n/{number}")(lambda number: number)
    app.post("/n")(lambda number: number)
    with FileAnswers(app) as answers:
        client = TestClient(answers)
        client.post("/n")
        for path in ("/n/1", *_DOCS):
            client.get(path)
    with pytest.raises(AssertionError, match="POST /n"):
        answers.check(reached=set(), no_file={"GET /n/{number}", *_all_routes(answers)})


def test_a_route_listed_as_no_file_that_answers_one_fails() -> None:
    answers = _asked("/gate")
    with pytest.raises(AssertionError, match="/gate"):
        answers.check(reached=set(), no_file={"GET /gate"})


def _bare() -> FastAPI:
    return FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def test_a_redirect_to_sign_in_is_no_answer() -> None:
    app = _bare()
    app.get("/report")(lambda: RedirectResponse("/sign-in"))
    with FileAnswers(app) as answers:
        TestClient(answers).get("/report", follow_redirects=False)
    with pytest.raises(AssertionError, match="GET /report"):
        answers.check(reached=set())


def test_a_route_said_to_give_no_file_is_still_asked() -> None:
    app = _bare()
    app.get("/report")(lambda: {})
    with FileAnswers(app) as answers:
        pass
    with pytest.raises(AssertionError, match="GET /report"):
        answers.check(reached=set(), no_file={"GET /report"})


@pytest.mark.parametrize("prefix", ["/", ""])
def test_everything_cannot_be_called_other(prefix: str) -> None:
    with pytest.raises(ValueError, match="other"):
        FileAnswers(_bare(), other={prefix})


def _admin() -> FastAPI:
    app = _bare()
    app.get("/admin")(lambda: RedirectResponse("/admin/dashboard"))
    app.get("/admin/dashboard")(lambda: {})
    app.get("/admin/reports/export.csv")(
        lambda: Response(b"by,hand\n", media_type="text/csv")
    )
    return app


_HOME = {"GET /admin": "/admin/dashboard"}


def _asked_admin(*paths: str, **kwargs) -> FileAnswers:
    with FileAnswers(_admin(), **kwargs) as answers:
        client = TestClient(answers)
        for path in paths:
            client.get(path)
    return answers


@pytest.mark.parametrize("asked", [True, False], ids=["asked", "not asked"])
def test_a_prefix_never_covers_a_route_that_answers_a_file(asked: bool) -> None:
    export = ("/admin/reports/export.csv",) if asked else ()
    with pytest.raises(AssertionError, match="/admin/reports/export.csv"):
        _asked_admin("/admin", *export, other={"GET /admin"}).check(
            reached=set(), redirects=_HOME
        )


def test_other_names_only_routes_the_app_has() -> None:
    with pytest.raises(ValueError, match="other"):
        FileAnswers(_admin(), other={"/admin"})


def test_a_stated_redirect_accounts_for_its_route() -> None:
    export = "GET /admin/reports/export.csv"
    answers = _asked_admin("/admin", "/admin/reports/export.csv", other={export})
    answers.check(reached=set(), redirects=_HOME)


@pytest.mark.parametrize(
    ("paths", "redirects"),
    [
        (("/admin",), {"GET /admin": "/sign-in"}),
        (("/admin/dashboard",), _HOME),
        (("/admin",), {}),
    ],
    ids=["another target", "not asked", "not stated"],
)
def test_a_redirect_is_asked_and_goes_where_it_is_said(paths, redirects) -> None:
    export = "GET /admin/reports/export.csv"
    answers = _asked_admin("/admin/reports/export.csv", *paths, other={export})
    with pytest.raises(AssertionError, match="GET /admin'"):
        answers.check(reached=set(), redirects=redirects)
