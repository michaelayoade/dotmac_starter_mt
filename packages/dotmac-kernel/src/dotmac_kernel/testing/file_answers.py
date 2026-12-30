"""Every file a running app answers with came through the export gate.

Reading source cannot prove this, so an app proves it in its own tests::

    other = {"GET /documents/{number}", "GET /imports/template"}
    with FileAnswers(app, other=other) as answers:
        client = TestClient(answers)
        ...  # ask every route that answers with a file
    answers.check(
        reached={"/finance/invoices/export"},
        no_file={"GET /finance/invoices", "POST /finance/invoices"},
        redirects={"GET /finance": "/finance/invoices"},
    )

Every route is named as ``"METHOD /template"``, never by a prefix.

``other`` are the routes that answer with a stored file or a template; a PDF
passes by its media type. ``reached`` are the paths that answer with an export:
one that was not asked, or gave no file, fails. ``redirects`` are the routes
that only send on, each with the ``Location`` it answers.

The routes are read from the app. Each one must have answered 2xx, be named in
``redirects`` and have sent there, or be a route other than GET named in
``no_file``; so a new route fails the test until someone has said what it
answers with. A ``no_file`` GET route is asked all the same: the list says what
it answers, the request shows it. A redirect nobody stated (to sign-in, say) is
no answer. A static mount has no routes and is not covered.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from starlette.routing import compile_path

from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.list_export import ExportResult

__all__ = ["FileAnswer", "FileAnswers"]

#: Media types that are a file even when the answer is not marked as one.
_FILE_TYPES = (
    "text/csv",
    "text/tab-separated-values",
    "application/vnd.openxmlformats-officedocument",
    "application/vnd.ms-excel",
    "application/zip",
    "application/octet-stream",
)


@dataclass(frozen=True)
class FileAnswer:
    path: str
    media_type: str
    digest: str
    #: "METHOD /template" of the route that served it.
    route: str = ""


def _routes(routes: Any, prefix: str = "") -> list[tuple[str, str, Any]]:
    """(method, template, pattern) for every served route, mounts included."""
    found: list[tuple[str, str, Any]] = []
    for route in iter_effective_routes(routes or ()):
        path = prefix + (route.path or "")
        if route.routes is not None:
            found.extend(_routes(route.routes, path))
            continue
        for method in sorted(set(route.methods or ()) - {"HEAD", "OPTIONS"}):
            found.append((method, path, compile_path(path)[0]))
    return found


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class FileAnswers:
    """The app, with what it answers and what the gate made written down."""

    def __init__(self, app, *, other: Iterable[str] = ()) -> None:
        self._app = app
        self._other = tuple(other)
        self.made: set[str] = set()
        self.answers: list[FileAnswer] = []
        #: "METHOD /template" of every route that answered 2xx.
        self.asked: set[str] = set()
        self._routes = _routes(getattr(app, "routes", None))
        #: "METHOD /template" of a route to every Location it sent to.
        self.sent: dict[str, set[str]] = {}
        served = {f"{method} {template}" for method, template, _ in self._routes}
        if unknown := sorted(set(self._other) - served):
            raise ValueError(f"other names no route of the app: {unknown}")

    def __enter__(self) -> FileAnswers:
        made = self.made
        self._init = ExportResult.__init__
        original = self._init

        def noted(result, *args, **kwargs) -> None:
            original(result, *args, **kwargs)
            made.add(_digest(result.body))

        # On the class, so it holds for every name the gate was imported under.
        ExportResult.__init__ = noted  # type: ignore[method-assign, assignment]
        return self

    def __exit__(self, *_exc: object) -> None:
        ExportResult.__init__ = self._init  # type: ignore[method-assign]

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        headers: dict[str, str] = {}
        status = 0
        body = bytearray()

        async def noting(message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers.update(
                    (k.decode("latin-1").lower(), v.decode("latin-1"))
                    for k, v in message.get("headers", [])
                )
            elif message["type"] == "http.response.body":
                body.extend(message.get("body", b""))
                if not message.get("more_body"):
                    self._note(scope, status, headers, bytes(body))
            await send(message)

        await self._app(scope, receive, noting)

    def _route(self, method: str, path: str) -> str:
        method = "GET" if method == "HEAD" else method
        for wanted, template, pattern in self._routes:
            if wanted == method and pattern.match(path):
                return f"{wanted} {template}"
        return ""

    def _note(
        self, scope: Any, status: int, headers: dict[str, str], body: bytes
    ) -> None:
        path = scope["path"]
        route = self._route(scope["method"], path)
        if 200 <= status < 300 and route and scope["method"] != "HEAD":
            self.asked.add(route)
        if 300 <= status < 400 and route and scope["method"] != "HEAD":
            self.sent.setdefault(route, set()).add(headers.get("location", ""))
        media = headers.get("content-type", "").split(";")[0].strip().lower()
        attached = headers.get("content-disposition", "").lower()
        if 200 <= status < 300 and (
            attached.startswith("attachment") or media.startswith(_FILE_TYPES)
        ):
            self.answers.append(FileAnswer(path, media, _digest(body), route))

    def check(
        self,
        *,
        reached: Iterable[str],
        no_file: Iterable[str] = (),
        redirects: Mapping[str, str] | None = None,
    ) -> None:
        """Fail for a file the gate did not make, and for a route not accounted."""
        silent = set(no_file)
        outside = sorted(
            {
                a.path
                for a in self.answers
                if a.digest not in self.made
                and a.media_type != "application/pdf"
                and a.route not in self._other
            }
        )
        answered = {a.path for a in self.answers}
        missed = sorted(set(reached) - answered)
        stated = dict(redirects or {})
        sent = {route for route, to in stated.items() if self.sent.get(route) == {to}}
        elsewhere = sorted(set(stated) - sent)
        unasked = sorted(
            {f"{method} {template}" for method, template, _ in self._routes}
            - self.asked
            - sent
            - {route for route in silent if not route.startswith("GET ")}
        )
        untrue = sorted({a.route for a in self.answers} & silent)
        if not self._routes:
            raise AssertionError("no routes could be read from the app")
        if outside or missed or unasked or untrue or elsewhere:
            raise AssertionError(
                f"files not from the export gate: {outside}; "
                f"export routes that gave no file: {missed}; "
                f"routes not answered 2xx: {unasked}; "
                f"listed in no_file but answered a file: {untrue}; "
                f"redirects not answered as stated: {elsewhere}"
            )
