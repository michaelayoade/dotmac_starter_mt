"""Starter's pages inside an app that still has pages of its own."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import sys
import threading
import time
import traceback
import warnings
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import anyio
import dotmac_ui
import httpx
import pytest
from dotmac_kernel import host_app, web_runtime
from dotmac_kernel.attach import attach_modules
from dotmac_kernel.capabilities import CapabilitySpec
from dotmac_kernel.config import settings, validate_attached_settings
from dotmac_kernel.deps import get_db, require_capability
from dotmac_kernel.exceptions import StartRefused
from dotmac_kernel.host_app import host_request
from dotmac_kernel.middleware import csrf
from dotmac_kernel.middleware import tenant as tenant_middleware
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.monitoring.logs import RedactingFormatter
from dotmac_kernel.monitoring.settings import MonitoringSettings
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.templating import render
from dotmac_kernel.tenancy import bind_single_tenant, clear_single_tenant_binding
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    TemplateRef,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_staff_workspace.app_page import (
    AppPage,
    SignInRenewal,
    app_template_dir,
    install_app_page,
    module_entries,
)
from dotmac_ui.navigation import NavEntry, Workspace, build_menu
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from tests.unit.test_attach_modules import (  # noqa: F401 - fixture and helpers
    PERSON,
    TENANT,
    Source,
    _no_database,
    host,
    spec,
)

PAGE = """{% extends surface.shell or "layouts/admin.html" %}
{% block admin_content %}<p>{{ word }}</p>
<form method="post"><input type="hidden" name="csrf_token" value="{{ csrf_token }}">
</form>{% endblock %}
{% block scripts %}<script src="/page.js"></script>{% endblock %}"""


def _pages(root, dependencies=()) -> ModuleManifest:
    (root / "page.html").write_text(PAGE)
    web = APIRouter(prefix="/probe")
    guard = require_web_permission("probe.read")

    @web.get("", name="index", dependencies=dependencies)
    def index(request: Request, p=Depends(guard)) -> HTMLResponse:
        return render(request, "probe/page.html", {"word": "<b>word</b>"})

    @web.post("", name="save")
    def save(p=Depends(guard)) -> HTMLResponse:
        return HTMLResponse("saved")

    @web.get("/broken", name="broken")
    def broken(p=Depends(guard)) -> HTMLResponse:
        raise LookupError("private detail")

    return ModuleManifest(
        code="probe",
        version="0.1.0",
        permissions=[PermissionSpec("probe.read")],
        web_surfaces=(
            WebSurfaceContribution(
                code="staff",
                facet="staff_admin",
                routers=(web,),
                pages=(WebPage("index", LocalizedText("probe.title", "A & B")),),
                navigation=(
                    WebNavItem(
                        code="probe.index",
                        region="primary",
                        label=None,
                        route_name="index",
                        required_any_permissions=("probe.read",),
                    ),
                ),
                templates=TemplatePackage(namespace="probe", root=root),
                supported_ui_contract_versions=frozenset({1}),
            ),
        ),
    )


def _host() -> FastAPI:
    app = host()

    @app.middleware("http")
    async def own_token(request: Request, call_next):
        request.state.csrf_token = "the-app-token"
        answer = await call_next(request)
        answer.headers["x-actor"] = getattr(request.state, "actor", "")
        return answer

    return app


def app_page(request: Request) -> AppPage:
    entries = [
        NavEntry("app", "Old <page>", "/old"),
        *module_entries(request),
    ]
    menu = build_menu(
        (Workspace("admin", "Administration", "administration"),),
        {entry.code: "admin" for entry in entries},
        entries,
        request.url.path,
    )
    return AppPage(menu, request.app.state.product, "/leave")


def attached(app: FastAPI, tmp_path, **overrides) -> FastAPI:
    values = spec(tmp_path, module=_pages(tmp_path))
    modules = attach_modules(
        app,
        replace(
            values,
            web_facets=tuple(
                replace(facet, shell=TemplateRef("app_shell.html"))  # nosec B604
                for facet in values.web_facets
            ),
            assembly_template_dir=None,
            packaged_template_dirs=(dotmac_ui.template_dir(), app_template_dir()),
            packaged_static_dirs=(dotmac_ui.static_dir(),),
            **overrides,
        ),
    )
    modules.dependency_overrides[get_db] = lambda: None
    app.state.product = "The App"
    install_app_page(app, app_page)
    return modules


def client_of(tmp_path, app=None, **kwargs) -> TestClient:
    app = app or _host()
    attached(app, tmp_path, **kwargs)
    client = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    client.cookies.set("app_session", "s")
    client.headers["accept"] = "text/html"
    return client


def test_starters_page_carries_the_apps_menu_and_starters_policy(tmp_path) -> None:
    client = client_of(tmp_path)
    answer = client.get("/modules/admin/probe")
    assert answer.status_code == 200, answer.text
    text = answer.text
    assert text.count("<html") == 1 and "<title>A &amp; B · The App</title>" in text
    assert 'href="/old"' in text and "Old &lt;page&gt;" in text
    assert 'href="/modules/admin/probe" aria-current="page"' in text
    assert 'href="/leave"' in text and 'role="search"' not in text
    assert "&lt;b&gt;word" in text and "<b>word" not in text
    # Nothing on the page needs more than Starter's own policy allows.
    policy = answer.headers["content-security-policy"]
    assert "script-src 'self';" in policy
    assert not re.search(r"<script(?![^>]*src=)|\son[a-z]+=|x-data|javascript:", text)
    token = client.cookies["modules_csrf_token"]
    assert f'value="{token}"' in text
    assert 'data-cookie="modules_csrf_token"' in text
    saved = client.post("/modules/admin/probe", data={"csrf_token": token})
    assert (saved.status_code, saved.text) == (200, "saved")
    refused = client.post("/modules/admin/probe", data={"csrf_token": "the-app-token"})
    assert refused.status_code == 403
    assert refused.headers["content-type"].startswith("text/html")


def test_an_app_says_where_an_open_page_renews_its_sign_in(tmp_path) -> None:
    app = _host()
    client = client_of(tmp_path, app)
    assert "sign-in-renewal.js" not in client.get("/modules/admin/probe").text
    renewal = SignInRenewal("/sign-in/renew", "app_token", int(time.time()) + 600)
    install_app_page(app, lambda request: replace(app_page(request), renewal=renewal))
    tag = re.search(
        r"<script[^>]*sign-in-renewal[^>]*>", client.get("/modules/admin/probe").text
    )
    assert tag and 'data-renew-url="/sign-in/renew"' in tag[0]
    assert 'data-renew-cookie="app_token"' in tag[0]
    left = re.search(r'data-seconds-left="(\d+)"', tag[0])
    assert left and 590 <= int(left[1]) <= 600
    assert SignInRenewal("/sign-in/renew", "app_token", 0).seconds_left == 0
    with pytest.raises(ValueError, match="local path"):
        SignInRenewal("https://elsewhere.example", "app_token", 0)


def test_an_unhandled_error_keeps_starters_policy(tmp_path) -> None:
    client = client_of(tmp_path)
    good = client.get("/modules/admin/probe").headers["content-security-policy"]
    answer = client.get("/modules/admin/probe/broken")
    assert answer.status_code == 500 and "private detail" not in answer.text
    assert answer.headers["content-type"].startswith("text/html")
    assert answer.headers.get_list("content-security-policy") == [good]


def _main(text: str) -> str:
    return text.split("<main", 1)[1].split("</main>", 1)[0]


def test_an_error_is_drawn_in_the_apps_own_frame(tmp_path) -> None:
    client = client_of(tmp_path)
    client.get("/modules/admin/probe")
    for answer, status, heading in (
        (client.get("/modules/admin/nothing"), 404, "Page not found"),
        (client.post("/modules/admin/probe", data={}), 403, "Session expired"),
    ):
        text = answer.text
        assert answer.status_code == status and text.count("<html") == 1
        assert f"<title>{heading} · The App</title>" in text
        assert 'href="/old"' in text and 'href="/leave"' in text
        # First in the page, and readable without a style or a script.
        main = _main(text)
        assert main.index(f">{heading}</h1>") < main.index("<p>")
        assert "<svg" not in main and "style=" not in main
        assert re.search(r"<button[^>]* hidden>Go back</button>", main)
        assert "/static/css/main.css" not in text
        assert not re.search(r"<script(?![^>]*src=)|x-data", text)
    # The old form is refused however often it is sent; a fresh page is not.
    assert "Go back, copy what you typed and load the page again." in main
    assert "CSRF" not in text


def test_an_error_without_a_menu_is_still_a_page(tmp_path) -> None:
    app = _host()
    client = client_of(tmp_path, app)
    broken = client.get("/modules/admin/probe/broken")
    assert broken.status_code == 500 and 'href="/old"' not in broken.text
    assert ">Server error</h1>" in broken.text and "<svg" not in broken.text
    assert "private detail" not in broken.text

    def no_menu(request: Request) -> AppPage:
        raise LookupError("private detail")

    scripted = client.get("/modules/admin/nothing", headers={"hx-request": "true"})
    assert scripted.status_code == 404 and 'href="/old"' not in scripted.text

    install_app_page(app, no_menu)
    missing = client.get("/modules/admin/nothing")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("text/html")
    assert ">Page not found</h1>" in missing.text
    assert "private detail" not in missing.text
    # Going back alone would be refused again: the page leads to the sign-in.
    late = client.post("/modules/admin/probe", data={})
    assert late.status_code == 403
    assert "Nothing was saved. Sign in, go back, copy what you typed" in late.text
    assert re.search(r'<a [^>]*target="_blank"[^>]*>Sign in</a>', late.text)


def test_a_menu_that_waits_holds_up_nobody(tmp_path) -> None:
    """As with a locked table: the menu's query does not come back."""
    app = _host()
    client_of(tmp_path, app)
    asked, go_on = threading.Event(), threading.Event()

    def slow(request: Request) -> AppPage:
        asked.set()
        go_on.wait(20)
        return app_page(request)

    install_app_page(app, slow, error_menu_seconds=1.0)

    async def visit() -> tuple[float, httpx.Response, float]:
        # An app may allow few threads; error pages must not take those.
        anyio.to_thread.current_default_thread_limiter().total_tokens = 2
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            cookies={"app_session": "s"},
            headers={"accept": "text/html"},
        ) as client:
            began = time.monotonic()
            refused, *more = (
                asyncio.create_task(client.get("/modules/admin/nothing"))
                for _ in range(4)
            )
            while not asked.is_set() and not refused.done():
                await asyncio.sleep(0.01)
            other = time.monotonic()
            await client.get("/modules/static/js/components.js")
            other = time.monotonic() - other
            answers = await asyncio.gather(refused, *more)
            return other, answers[0], time.monotonic() - began

    # Lets the test end where the page does hold everybody up.
    threading.Timer(4, go_on.set).start()
    other, refused, took = asyncio.run(visit())
    go_on.set()
    assert asked.is_set()
    assert other < 0.5, f"another visitor waited {other:.1f} s"
    # After its time the plain page serves.
    assert refused.status_code == 404 and took < 3
    assert ">Page not found</h1>" in refused.text and 'href="/old"' not in refused.text


def test_menus_that_wait_do_not_pile_up(tmp_path) -> None:
    app = _host()
    client = client_of(tmp_path, app)
    waiting, go_on = [], threading.Event()

    def slow(request: Request) -> AppPage:
        waiting.append(1)
        go_on.wait(20)
        return app_page(request)

    install_app_page(app, slow, error_menu_seconds=0.05)
    try:
        for _ in range(8):
            assert client.get("/modules/admin/nothing").status_code == 404
        assert len(waiting) == 4
    finally:
        go_on.set()
    install_app_page(app, app_page)
    for _ in range(100):
        if 'href="/old"' in client.get("/modules/admin/nothing").text:
            break
        time.sleep(0.02)
    else:
        pytest.fail("the menu did not come back")


def test_a_scripted_request_without_a_sign_in_is_refused_not_redirected(
    tmp_path,
) -> None:
    """A redirect would put the whole sign-in page inside the open one."""
    client = client_of(tmp_path)
    client.cookies.delete("app_session")
    whole = client.get("/modules/admin/probe")
    assert whole.status_code == 302 and "location" in whole.headers
    for method in ("GET", "POST"):
        for more in ({}, {"hx-boosted": "true"}):
            part = client.request(
                method, "/modules/admin/probe", headers={"hx-request": "true", **more}
            )
            assert part.status_code == 401, (method, more)
            assert part.headers["x-error-code"] == "signed_out"
            assert "location" not in part.headers


class _AppFormatter(logging.Formatter):
    """An app's own format: message, extra field and the whole exception."""

    def format(self, record: logging.LogRecord) -> str:
        line = {"logger": record.name, "message": record.getMessage()}
        line["order"] = getattr(record, "order", None)
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line)


@pytest.fixture
def app_log(monkeypatch):
    class Own(logging.StreamHandler):
        """Not a kind Starter knows: its full set-up refuses it."""

    out = io.StringIO()
    handler = Own(out)
    handler.setFormatter(_AppFormatter())
    monkeypatch.setattr(logging.getLogger(), "handlers", [handler])
    return out


def _process_wide() -> tuple[object, ...]:
    root, access = logging.getLogger(), logging.getLogger("uvicorn.access")
    return (
        list(root.handlers),
        root.level,
        logging.Logger.addHandler,
        logging.lastResort,
        list(access.handlers),
        access.propagate,
        logging.getLogger("httpx").level,
        sys.excepthook,
        warnings.showwarning,
    )


def test_attaching_leaves_the_apps_own_log_set_up_alone(tmp_path, app_log) -> None:
    def say() -> None:
        try:
            raise ValueError("invoice 88 has no customer")
        except ValueError as error:
            log = logging.getLogger("app.billing")
            log.exception(f"failed: {error}", extra={"order": "A-7"})

    say()
    before, untouched = app_log.getvalue(), _process_wide()
    attached(_host(), tmp_path)
    app_log.truncate(0), app_log.seek(0)
    say()
    assert app_log.getvalue() == before
    assert "invoice 88 has no customer" in json.loads(before)["exception"]
    assert _process_wide() == untouched


def test_starters_part_still_hides_what_the_app_would_print(tmp_path, app_log) -> None:
    client = client_of(tmp_path)
    # The error page was the answer: nothing is raised on for the server to print.
    client._transport.raise_server_exceptions = True
    assert (
        client.get("/modules/admin/probe/broken?token=in-the-link").status_code == 500
    )
    try:
        raise ValueError("password=hunter2")
    except ValueError as error:
        for name in ("dotmac_kernel.x", "dotmac_numbering", "dotmac.tasks"):
            logging.getLogger(name).exception(f"failed: {error}")
    said = app_log.getvalue()
    assert "LookupError" in said and said.count("ValueError\\") == 3
    for hidden in ("private detail", "hunter2", "in-the-link"):
        assert hidden not in said


def test_a_start_that_fails_in_starters_part_shows_no_detail(tmp_path, app_log) -> None:
    app = _host()
    modules = attached(app, tmp_path)

    @asynccontextmanager
    async def broken(_app):
        raise LookupError("password=hunter2")
        yield

    modules.router.lifespan_context = broken
    with pytest.raises(RuntimeError, match="did not start: LookupError") as raised:
        with TestClient(app):
            pass
    assert "hunter2" not in "".join(traceback.format_exception(raised.value))
    assert "hunter2" not in app_log.getvalue() and "LookupError" in app_log.getvalue()


def test_the_apps_own_addresses_are_never_the_modules(tmp_path) -> None:
    app = _host()
    modules = attached(app, tmp_path)
    modules.add_api_route("/things", lambda: None, name="list_things")
    app.add_api_route("/old/things", lambda: None, name="list_things")
    assert app.url_path_for("list_things") == "/old/things"
    page = app.url_path_for("web:staff_admin:probe:staff:index")
    assert page == "/modules/admin/probe"


def test_a_form_outlives_the_renewal_of_the_sign_in_cookie(tmp_path) -> None:
    class Sessions(Source):
        session: str | None = "first"

        def identify(self, request, *, tenant, surface, audiences):
            return self.session and replace(PERSON, session_ref=self.session)

    source = Sessions()
    client = client_of(tmp_path, person_source=source)
    client.get("/modules/admin/probe")
    token = client.cookies["modules_csrf_token"]
    path = "/modules/admin/probe"
    client.cookies.set("app_session", "renewed")
    assert client.post(path, data={"csrf_token": token}).status_code == 200
    client.get(path)
    assert client.cookies["modules_csrf_token"] == token
    # Nobody signed in for a moment: refused, and the way to the sign-in leaves
    # the open form's token alone.
    source.session = None
    assert client.post(path, data={"csrf_token": token}).status_code == 403
    away = client.get(path, follow_redirects=False)
    assert away.status_code == 302 and "modules_csrf_token" not in away.cookies
    source.session = "first"
    assert client.post(path, data={"csrf_token": token}).status_code == 200
    # Another sign-in, even with the same cookie value: the old form is refused.
    source.session = "second"
    assert client.post(path, data={"csrf_token": token}).status_code == 403
    client.get(path)
    fresh = client.cookies["modules_csrf_token"]
    assert fresh != token
    assert client.post(path, data={"csrf_token": fresh}).status_code == 200


def test_without_a_session_key_a_token_stays_tied_to_the_cookie(tmp_path) -> None:
    client = client_of(tmp_path)
    client.get("/modules/admin/probe")
    token = client.cookies["modules_csrf_token"]
    client.cookies.set("app_session", "renewed")
    answer = client.post("/modules/admin/probe", data={"csrf_token": token})
    assert answer.status_code == 403


def test_a_menu_link_and_the_sign_out_are_local_paths() -> None:
    menu = build_menu((), {}, [], "/")
    for path in ("javascript:alert(1)", "//elsewhere.example", "https://x.example"):
        with pytest.raises(ValueError, match="local path"):
            AppPage(menu, "The App", path)


def test_the_apps_menu_is_only_for_an_app_with_modules_attached() -> None:
    with pytest.raises(ValueError, match="attached modules"):
        install_app_page(host(), app_page)


def test_a_refused_start_says_why_and_no_other_error_does(monkeypatch) -> None:
    log = logging.getLogger("probe")
    formatter = RedactingFormatter(MonitoringSettings(service_name="probe"), "web")
    seen = []

    class Keep(logging.Handler):
        def emit(self, record):
            seen.append(formatter.format(record))

    handler = Keep()
    monkeypatch.setattr(log, "handlers", [handler])
    monkeypatch.setattr(log, "propagate", False)
    for error in (
        StartRefused("CSRF_SECRET is missing", "TENANCY must be single"),
        RuntimeError("CSRF_SECRET is missing"),
    ):
        try:
            raise error
        except RuntimeError:
            log.critical("The app did not start", exc_info=True)
    assert "CSRF_SECRET is missing; TENANCY must be single" in seen[0]
    assert "RuntimeError" in seen[1] and "missing" not in seen[1]


def test_what_the_source_sets_on_the_apps_request_reaches_the_app(tmp_path) -> None:
    class Names(Source):
        def identify(self, request, *, tenant, surface, audiences):
            host_request(request).state.actor = "ada"
            request.state.actor = "not this one"
            return PERSON

    answer = client_of(tmp_path, person_source=Names()).get("/modules/admin/probe")
    assert answer.headers["x-actor"] == "ada"


class _Whoever(Source):
    """Answers with whatever the test says, as a database read just now would."""

    answer: object = PERSON

    def identify(self, request, *, tenant, surface, audiences):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_the_apps_own_pages_get_the_links_a_person_may_open(tmp_path) -> None:
    """From the source the pages ask, at that moment: nothing the app holds."""
    app = _host()

    @app.get("/links")
    def links(request: Request):
        return [entry.href for entry in module_entries(request)]

    source = _Whoever()
    client = client_of(tmp_path, app, person_source=source)
    href = "/modules/admin/probe"
    for answer, expected in (
        (PERSON, [href]),
        (replace(PERSON, permissions=frozenset()), []),
        (replace(PERSON, audience="customer"), []),
        (None, []),
        (RuntimeError("source down"), []),
        (PERSON, [href]),
    ):
        source.answer = answer
        assert client.get("/links").json() == expected


def test_an_entry_that_needs_a_capability_is_read_from_the_database(
    tmp_path, monkeypatch
) -> None:
    app = _host()

    @app.get("/links")
    def links(request: Request):
        return [entry.href for entry in module_entries(request)]

    needs = require_capability("c")
    module = replace(
        _pages(tmp_path, dependencies=[Depends(needs)]),
        capabilities=[CapabilitySpec("c", "Probe")],
    )
    monkeypatch.setattr(f"{__name__}._pages", lambda _root: module)
    session, scopes, entitled = object(), [], {"c"}

    @contextmanager
    def factory():
        yield session

    @contextmanager
    def tenant_scope(db, tenant_id):
        scopes.append((db, tenant_id))
        yield db

    runtime = SimpleNamespace(session_factory=factory, tenant_scope=tenant_scope)
    client = client_of(tmp_path, app)
    monkeypatch.setattr(host_app, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(
        web_runtime,
        "is_entitled",
        lambda db, *, tenant_id, capability_code: SimpleNamespace(
            allowed=db is session and capability_code in entitled
        ),
    )
    assert client.get("/links").json() == ["/modules/admin/probe"]
    assert scopes == [(session, PERSON.tenant_id)]
    entitled.clear()
    assert client.get("/links").json() == []


def test_a_form_left_open_is_refused_under_another_sign_in(tmp_path) -> None:
    """Two tabs, one browser: the page's script sends the present token, the form
    still holds the token of the person who opened it."""
    source = _Whoever()
    source.answer = replace(PERSON, session_ref="first")
    client = client_of(tmp_path, person_source=source)
    path = "/modules/admin/probe"
    client.get(path)
    mine = client.cookies["modules_csrf_token"]
    source.answer = replace(PERSON, id=uuid4(), session_ref="second")
    client.get(path)
    present = client.cookies["modules_csrf_token"]
    assert present != mine

    def send(own):
        return client.post(
            path, data={"csrf_token": own}, headers={"X-CSRF-Token": present}
        )

    refused = send(mine)
    assert refused.status_code == 403
    assert refused.headers["x-error-code"] == "csrf_failed"
    assert send(present).status_code == 200


def test_a_form_saved_after_signing_out_says_so_to_its_script(tmp_path) -> None:
    source = _Whoever()
    source.answer = replace(PERSON, session_ref="first")
    client = client_of(tmp_path, person_source=source)
    path = "/modules/admin/probe"
    client.get(path)
    form = {"csrf_token": client.cookies["modules_csrf_token"]}

    def send(**headers):
        answer = client.post(path, data=form, headers=headers)
        return answer.status_code, answer.headers["x-error-code"]

    source.answer = None
    assert send(**{"hx-request": "true"}) == (401, "signed_out")
    assert send() == (403, "csrf_failed")  # the page that keeps what was typed
    source.answer = replace(PERSON, id=uuid4(), session_ref="second")
    assert send(**{"hx-request": "true"}) == (403, "csrf_failed")
    source.answer = RuntimeError("source down")  # not known is not signed out
    assert send(**{"hx-request": "true"}) == (403, "csrf_failed")


def test_a_form_older_than_its_token_is_accepted_under_the_same_sign_in(
    tmp_path, monkeypatch
) -> None:
    source = _Whoever()
    source.answer = replace(PERSON, session_ref="one")
    client = client_of(tmp_path, person_source=source)
    path = "/modules/admin/probe"
    client.get(path)
    old = client.cookies["modules_csrf_token"]
    now = time.time()
    monkeypatch.setattr(csrf.time, "time", lambda: now + 3 * 3600)
    client.get(path)
    present = client.cookies["modules_csrf_token"]
    assert present != old
    alone = client.post(path, data={"csrf_token": old})
    assert alone.status_code == 403  # never a proof by itself
    answer = client.post(
        path, data={"csrf_token": old}, headers={"X-CSRF-Token": present}
    )
    assert answer.status_code == 200


def test_browser_protection_cannot_be_switched_off(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "security_headers_enabled", False)
    with pytest.raises(StartRefused, match="SECURITY_HEADERS_ENABLED"):
        attached(_host(), tmp_path)


def test_routes_the_app_adds_while_it_starts_are_checked_too(tmp_path) -> None:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.add_api_route("/modules/late", lambda: 1)
        yield

    app = FastAPI(lifespan=lifespan)
    attach_modules(app, spec(tmp_path))
    with pytest.raises(RuntimeError, match="after attaching"):
        with TestClient(app):
            pass


def test_the_one_organisation_is_used_whatever_the_host_name(monkeypatch) -> None:
    asked: list[str] = []

    class _Result:
        def first(self):
            return TENANT

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def scalars(self, statement):
            asked.append(str(statement))
            return _Result()

    monkeypatch.undo()  # the module fixture replaces the lookup itself
    monkeypatch.setattr(tenant_middleware, "resolver_session", _Session)
    bind_single_tenant("one", uuid4())
    try:
        attached = tenant_middleware.TenantResolverMiddleware(host(), attached=True)
        assert attached._resolve("anything.example") is TENANT
        assert "tenant_domains" not in asked[0] and "is_active" in asked[0]
        whole = tenant_middleware.TenantResolverMiddleware(host())
        whole._resolve("anything.example")
        assert "tenant_domains" in asked[1]
    finally:
        clear_single_tenant_binding()


def test_attached_production_asks_only_for_what_it_uses() -> None:
    bare = settings.model_copy(
        update={
            "environment": "production",
            "database_url": "postgresql://x",
            "platform_database_url": "",
            "jwt_secret": "dev-insecure-change-me",
            "session_hash_secret": "dev-insecure-change-me",
            "csrf_secret": "dev-insecure-change-me",
            "trusted_hosts": "",
            "platform_root_domain": "localhost",
            "tenancy": "single",
        }
    )
    names = " ".join(validate_attached_settings(bare))
    for used in ("CSRF_SECRET", "TRUSTED_HOSTS", "JWT_SECRET must", "SESSION_HASH"):
        assert used in names
    for unused in ("PLATFORM_DATABASE_URL", "ROOT_DOMAIN"):
        assert unused not in names
    many = bare.model_copy(update={"tenancy": "multi"})
    assert "PLATFORM_ROOT_DOMAIN" in " ".join(validate_attached_settings(many))


def test_a_missing_app_key_refuses_the_start_with_its_reason(monkeypatch) -> None:
    from contextlib import nullcontext

    from dotmac_kernel import app_factory, app_keys, session_runtime

    def refuse(role, db):
        raise app_keys.AppKeyError("no app key exists")

    runtime = SimpleNamespace(platform_session=lambda: nullcontext())
    monkeypatch.setattr(session_runtime, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(app_keys, "start_check", refuse)
    with pytest.raises(StartRefused, match="no app key exists"):
        app_factory._check_app_keys()
