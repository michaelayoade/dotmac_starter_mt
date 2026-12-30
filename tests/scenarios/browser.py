"""A browser on the composed application and the walk's database: pages are
drawn by their own templates, a form carries the token its page gave, and
cookies are kept as a browser keeps them.

Only the database the application talks to is stood in: its runtime is bound to
the scenario database for the block, with the two logins of a running
installation: the app's role for the company's work, the platform's for its own.
"""

from __future__ import annotations

import html
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from dotmac_kernel import session_runtime
from dotmac_kernel.config import settings
from dotmac_kernel.models import Tenant
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.testing.commands import planted, tenant_session
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.example.main import app
from tests.scenarios.browser_forms import forms_of, pressed

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from tests.scenarios.people import Cast


def said(response: Any, words: str) -> bool:
    """Whether the page says this, as a person reads it."""
    return words in html.unescape(response.text)


def leads_to(page: Any, action: str) -> bool:
    """Whether a form of the page, with a live button, posts to ``action``."""
    return any(f.goes_to(action, str(page.url)) for f in forms_of(page.text))


def not_offered(page: Any, action: str, *, there: str) -> None:
    """No form of the page posts to ``action``, and the page was read: a form
    posts to ``there``, or the page says it. Without that a "not there" passes
    on any page."""
    assert leads_to(page, there) or said(page, there), f"not read: no {there}"
    assert not leads_to(page, action), f"still offered: {action}"


class Browser:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def open(self, path: str) -> Any:
        page = self.client.get(path)
        assert page.status_code == 200, (path, page.status_code)
        return page

    def send(
        self, page: Any, action: str, /, *, pressing: str = "", **fields: object
    ) -> Any:
        """Press the button of one form on the page that was drawn: what that
        form holds goes along, the walk's words over it. A form with several
        buttons is told which by the button's name and value, or by its words
        (``pressing``)."""
        target, data, files = pressed(
            page.text, str(page.url), action, fields, pressing
        )
        return self.client.post(target, data=data, files=files or None)


def runtime_of(engine: Engine) -> DatabaseRuntime:
    """``engine`` is the app's login; platform work logs in as ``platform_api``
    on the same database, as live. ``close_runtime`` gives its pool back."""
    platform = create_engine(engine.url.set(username="platform_api"))
    return DatabaseRuntime(engine=engine, platform_engine=platform)


@contextmanager
def database_of(runtime: DatabaseRuntime) -> Iterator[None]:
    """For the block, what asks for the process's own database (the sign-in
    pages, the look-up of a person's own code) is given the walk's. The one
    stand-in of this kind."""
    bound = session_runtime._Binding(runtime=runtime, required=False)
    with planted(session_runtime, "_binding", bound):
        yield


@contextmanager
def browsers(cast: Cast) -> Iterator[Any]:
    """Gives a function that opens one more browser, with no cookies yet."""
    with tenant_session(cast.engine, cast.organisation) as db:
        tenant = db.get(Tenant, cast.organisation)
        assert tenant is not None
        host = f"{tenant.slug}.{settings.platform_root_domain}"

    def another() -> Browser:
        return Browser(
            TestClient(app, base_url=f"https://{host}", follow_redirects=False)
        )

    with database_of(cast.runtime):
        yield another
