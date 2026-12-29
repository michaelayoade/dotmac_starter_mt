"""The import pages through the real surface mounts, form tokens and row-level
security, with files on a local disk. Who is signed in comes from a
`PersonSource`, as in an app with its own sign-in. All data is made up."""

from __future__ import annotations

import hashlib
import html
import io
import re
import uuid
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import xlwt
from dotmac_files import LocalDiskStorageProvider
from dotmac_files.manifest import module as files_module
from dotmac_imports import ImportKind, isolated
from dotmac_imports.access import SEE_ALL_PERMISSION
from dotmac_imports.contracts import FieldSet, FieldSpec
from dotmac_imports.files import read_source, release_run_files
from dotmac_imports.host import ImportHost
from dotmac_imports.kinds import FileChoice
from dotmac_imports.manifest import module as imports_module
from dotmac_imports.settings import GOOD_ROWS_MAX_ROWS
from dotmac_imports.steps import do_next_step
from dotmac_kernel import audit_actions, contributions, permissions, setting_domains
from dotmac_kernel.contributions import (
    Contribution,
    ContributionError,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.middleware.csrf import CSRFMiddleware
from dotmac_kernel.models import Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_runtime import mount_web_surfaces
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebSurfaceRegistry,
)
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests.imports_kit import forget_file_settings
from tests.test_durable_timers_isolation import _make_tenant, _tenant_session
from tests.test_imports_engine_pg import REPO_ROOT, _scratch
from tests.unit.test_import_workbook import book, number, sheet
from tests.unit.test_import_workbook import text as cell

RIGHT = "widgets.records.import"
KIND = "widgets.receipts"
CSV = b"Ref,Amount\nA-1,10.00\nA-2,20.50\n"


class Source:
    cookie_names = frozenset({"app_session"})

    def __init__(self, tenant_id: uuid.UUID) -> None:
        self.tenant_id = tenant_id
        self.held = {"ada": {RIGHT}, "ben": {RIGHT}, "cy": set()}
        self.ids = {name: uuid.uuid4() for name in self.held}
        self.audiences: dict[str, str | None] = {}

    def person(self, name: str) -> SignedInPerson:
        return SignedInPerson(
            id=self.ids[name],
            tenant_id=self.tenant_id,
            display_name=f"{name.title()} Clerk",
            email=None,
            audience=self.audiences.get(name, "staff"),
            permissions=frozenset(self.held[name]),
            session_ref=f"session-{name}",
        )

    def identify(self, request, *, tenant, surface, audiences):
        name = request.cookies.get("app_session")
        return self.person(name) if name in self.held else None

    def sign_in_url(self, request, *, audiences):
        return "/login"

    #: The app's answer to who a person is now, for work done away from a request.
    def person_now(self, db, tenant_id, person_id, audience):
        for name, known in self.ids.items():
            if known == person_id and tenant_id == self.tenant_id:
                return self.person(name)
        return None


def upgrade(admin_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from alembic import command
    from alembic.config import Config

    packages = REPO_ROOT / "packages"
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations",
        " ".join(
            str(path)
            for path in (
                packages / "dotmac-kernel/src/dotmac_kernel/migrations/versions",
                REPO_ROOT / "alembic/versions",
                packages / "dotmac-imports/src/dotmac_imports/migrations/versions",
                packages / "dotmac-files/src/dotmac_files/migrations/versions",
            )
        ),
    )
    cfg.attributes["module_plane_selections"] = (
        ModulePlaneSelection(
            module="files", planes=(ModulePlane.TENANT, ModulePlane.PLATFORM)
        ),
    )
    monkeypatch.setenv("MIGRATION_DATABASE_URL", admin_url)
    command.upgrade(cfg, "heads")


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    with _scratch() as urls:
        patch = pytest.MonkeyPatch()
        upgrade(urls[0], patch)
        patch.undo()
        yield urls
    forget_file_settings()


def kind(**changes: Any) -> ImportKind:
    declared: dict[str, Any] = {
        "code": KIND,
        "name": "Receipts",
        "permission": RIGHT,
        "fields": FieldSet(
            (
                FieldSpec(
                    "reference",
                    label="Reference",
                    required=True,
                    keeps_text=True,
                    aliases=frozenset({"Ref"}),
                ),
                FieldSpec(
                    "amount",
                    label="Amount",
                    value_type="decimal",
                    decimals=2,
                    required=True,
                ),
            )
        ),
        "check": lambda context, record: (),
        "write": lambda context, record: {},
        "identity": lambda record: record.first.get("reference"),
        "exists": lambda context, record: False,
        "good_rows_permitted": True,
    }
    declared.update(changes)
    return ImportKind(**declared)


@pytest.fixture
def world(database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request):
    admin_url, app_url = database
    tenant_id = _make_tenant(admin_url)
    source = Source(tenant_id)
    storage = LocalDiskStorageProvider(tmp_path)
    started: list[uuid.UUID] = []
    host = ImportHost(
        storage=storage,
        start=lambda db, tenant, run_id: started.append(run_id),
    )
    owner = ModuleManifest(
        code="widgets",
        version="0",
        core=False,
        dependencies=("imports", "files"),
        permissions=(
            PermissionSpec(RIGHT, "Import widgets", default_roles=("admin",)),
            PermissionSpec("widgets.price", "Set prices", default_roles=("admin",)),
        ),
        contributions=(
            Contribution("imports.kinds", kind(**getattr(request, "param", {}))),
            Contribution("imports.host", host),
        ),
    )
    manifests = (files_module, imports_module, owner)
    monkeypatch.setattr(
        audit_actions,
        "_active_registry",
        audit_actions.AuditActionRegistry.from_manifests(manifests),
    )
    monkeypatch.setattr(
        setting_domains,
        "_active_registry",
        setting_domains.SettingDomainRegistry.from_manifests(manifests),
    )
    before = (contributions._active, contributions._datasets)
    catalogue = permissions.active_permissions()
    install_contributions(ContributionRegistry(manifests))
    install_permissions(PermissionCatalogue.from_manifests(manifests))
    from dotmac_imports.web import template_dir

    from app.assembly import assembly

    compose_templates(
        assembly_dir=assembly.assembly_template_dir,
        packaged_dirs=assembly.packaged_template_dirs,
        namespaced_dirs={"imports": template_dir()},
    )
    with _tenant_session(app_url, tenant_id) as db:
        tenant = db.get(Tenant, tenant_id)
        db.expunge(tenant)
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(CSRFMiddleware, enabled=True, secret="pages-test-not-a-secret")
    app.state.person_source = source
    app.state.facet_audiences = {"staff_admin": ("staff",)}
    mount_web_surfaces(
        app,
        registry=WebSurfaceRegistry(
            manifests=(imports_module,),
            facets=(
                WebFacetMount(
                    code="staff_admin",
                    url_prefix="/admin",
                    shell=TemplateRef("layouts/admin.html"),
                    authentication_profile="staff_session",
                    navigation_regions=(NavigationRegion("primary"),),
                ),
            ),
            authentication_profiles=(
                AuthenticationProfileBinding(
                    code="staff_session",
                    provider=TENANT_COOKIE_AUTHENTICATION,
                    session=BrowserSessionPolicy(cookie_name="access_token"),
                ),
            ),
            browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
            ui_contract_version=1,
        ),
        enabled_modules=frozenset({"imports"}),
    )

    @app.middleware("http")
    async def _inject_tenant(request: Request, call_next):
        request.state.tenant = tenant
        return await call_next(request)

    def _session():
        with _tenant_session(app_url, tenant_id) as session:
            yield session
            session.commit()

    app.dependency_overrides[get_db] = _session

    def as_(name: str) -> TestClient:
        return TestClient(app, cookies={"app_session": name}, follow_redirects=False)

    def work() -> None:
        """What the application's worker does with what the pages queued."""
        from contextlib import contextmanager

        @contextmanager
        def transaction():
            with _tenant_session(app_url, tenant_id) as db, db.begin():
                yield db

        def open_file(tenant_of: uuid.UUID, file_id: uuid.UUID) -> bytes:
            with transaction() as db:
                return read_source(db, storage, tenant_id=tenant_of, file_id=file_id)

        while started:
            run_id = started.pop(0)
            while do_next_step(
                transaction,
                source.resolve,
                tenant_id=tenant_id,
                run_id=run_id,
                open_file=open_file,
            ):
                pass

    def rows(sql: str) -> list[Any]:
        with _tenant_session(app_url, tenant_id) as db:
            return list(db.execute(text(sql)).all())

    def upload(client: TestClient, data: bytes, name: str = "receipts.csv", **given):
        page = client.get("/admin/imports/new")
        fields = {
            "csrf_token": token(page.text),
            "kind": KIND,
            "mode": "all_or_nothing",
            "date_order": "dmy",
            "decimal_sign": "point",
            "heading_row": "1",
            **given,
        }
        return client.post(
            "/admin/imports/new", data=fields, files={"file": (name, data)}
        )

    try:
        yield SimpleNamespace(
            as_=as_,
            work=work,
            rows=rows,
            upload=upload,
            source=source,
            storage=storage,
            storage_dir=tmp_path,
            app_url=app_url,
            tenant_id=tenant_id,
        )
    finally:
        contributions._active, contributions._datasets = before
        install_permissions(catalogue)


def token(body: str) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', body).group(1)


def seen(response) -> str:
    assert response.status_code == 200, (response.status_code, response.text[:500])
    return html.unescape(response.text)


def post(client: TestClient, page: str, action: str, **data: str):
    return client.post(action, data={"csrf_token": token(page), **data})


def test_upload_check_import_and_the_list(world) -> None:
    ada = world.as_("ada")
    assert "No imports" in seen(ada.get("/admin/imports"))
    assert 'type="file"' in seen(ada.get("/admin/imports/new"))
    sent = world.upload(ada, CSV)
    assert sent.status_code == 303, sent.text
    run = sent.headers["location"]
    assert "Waiting" in seen(ada.get(run)) or "Checking" in seen(ada.get(run))
    world.work()
    page = seen(ada.get(run))
    assert "Ready" in page and "Import 2" in page
    done = post(ada, page, f"{run}/import")
    assert done.status_code == 303, done.text
    world.work()
    assert "Finished" in seen(ada.get(done.headers["location"]))
    listed = seen(ada.get("/admin/imports"))
    assert "receipts.csv" in listed and "Ada Clerk" in listed
    actions = [a for (a,) in world.rows("SELECT action FROM public.audit_events")]
    assert actions.count("imports.run.started") == 2


def test_a_form_without_its_token_is_refused(world) -> None:
    ada = world.as_("ada")
    answer = ada.post(
        "/admin/imports/new", data={"kind": KIND}, files={"file": ("a.csv", CSV)}
    )
    assert answer.status_code == 403
    assert world.rows("SELECT count(*) FROM mod_imports.import_runs")[0][0] == 0


def test_a_person_sees_only_what_they_may(world) -> None:
    ada, ben, cy = (world.as_(name) for name in ("ada", "ben", "cy"))
    run = world.upload(ada, CSV).headers["location"]
    world.work()
    assert cy.get("/admin/imports/new").status_code == 404
    assert cy.get(run).status_code == 404
    assert ben.get(run).status_code == 404  # another person's run
    assert ben.get(f"{run}/match").status_code == 404
    assert ben.get(f"{run}/rejected").status_code == 404
    assert "receipts.csv" not in seen(ben.get("/admin/imports"))
    assert cy.get(f"/admin/imports/template?kind={KIND}").status_code == 404
    mine = seen(ada.get(run))
    stolen = ben.get("/admin/imports/new")
    assert (
        ben.post(f"{run}/import", data={"csrf_token": token(stolen.text)}).status_code
        == 404
    )
    assert "Import 2" in mine


def test_columns_are_matched_once_and_remembered(world) -> None:
    ada = world.as_("ada")
    data = b"Invoice,Value\nB-1,5\n"
    sent = world.upload(ada, data)
    match = sent.headers["location"]
    assert match.endswith("/match")
    page = seen(ada.get(match))
    assert "B-1" in page and "Invoice" in page
    short = post(ada, page, match, **{"m-0-name": "Invoice", "m-0-choice": "reference"})
    assert short.status_code == 422 and "Match every required field" in short.text
    saved = post(
        ada,
        page,
        match,
        **{
            "m-0-name": "Invoice",
            "m-0-choice": "reference",
            "m-1-name": "Value",
            "m-1-choice": "amount",
        },
    )
    assert saved.status_code == 303, saved.text
    world.work()
    assert "Import 1" in seen(ada.get(saved.headers["location"]))
    again = world.upload(ada, b"Invoice,Value\nB-2,6\n")
    assert not again.headers["location"].endswith("/match")


def test_refused_rows_are_shown_and_taken_away_with_their_reason(world) -> None:
    ada = world.as_("ada")
    data = b"Ref,Amount\nC-1,1.00\nC-2,1.005\n"
    run = world.upload(ada, data, mode="good_rows").headers["location"]
    world.work()
    page = seen(ada.get(run))
    assert "Import 1, leave out 1" in page and "at most 2 decimals" in page
    taken = ada.get(f"{run}/rejected")
    assert taken.status_code == 200
    body = taken.content.decode("utf-8-sig")
    assert "C-2,1.005" in body and "C-1" not in body and "at most 2 decimals" in body
    assert [
        a
        for (a,) in world.rows(
            "SELECT action FROM public.audit_events WHERE action LIKE '%export%'"
        )
    ]


def test_the_rows_and_size_limits_are_said_before_a_file_is_kept(world) -> None:
    ada = world.as_("ada")
    many = b"Ref,Amount\n" + b"".join(b"D-%d,1\n" % n for n in range(301))
    answer = world.upload(ada, many)
    assert "301 rows; the limit is 300" in seen(answer)
    assert "Only the good rows takes this file" in answer.text
    assert world.rows("SELECT count(*) FROM mod_files.stored_files")[0][0] == 0


def test_hostile_and_unreadable_files_are_refused_at_the_form(world) -> None:
    ada = world.as_("ada")
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + "EncryptedPackage".encode("utf-16-le")
    assert "password" in seen(world.upload(ada, ole, "locked.xlsx"))
    formula = b"Ref,Amount\n=cmd|' /C calc'!A0,1\n"
    assert "formula" in seen(world.upload(ada, formula))
    assert world.rows("SELECT count(*) FROM mod_imports.import_runs")[0][0] == 0


def test_a_workbook_keeps_its_original_and_marks_a_number_code(world) -> None:
    ada = world.as_("ada")
    data = book(
        sheet(
            cell("Ref") + cell("Amount"),
            cell("007") + number("3"),
            number("7") + number("4"),
        )
    )
    sent = world.upload(ada, data, "r.xlsx", mode="good_rows")
    assert sent.status_code == 303, re.findall(r"field__error[^<]*>[^<]*", sent.text)
    run = sent.headers["location"]
    world.work()
    page = seen(ada.get(run))
    assert "Import 1, leave out 1" in page and "as a number" in page
    assert world.rows(
        "SELECT original_file_id IS NOT NULL FROM mod_imports.import_runs"
    )[0][0]


def test_templates_carry_the_fields_headings(world) -> None:
    ada = world.as_("ada")
    answer = ada.get(f"/admin/imports/template?kind={KIND}&format=csv")
    assert answer.content.decode().splitlines()[0] == "Reference,Amount"
    assert (
        ada.get(f"/admin/imports/template?kind={KIND}&format=xlsx").content[:2] == b"PK"
    )


def test_files_are_let_go_after_their_days_and_not_before(world) -> None:
    ada = world.as_("ada")
    run = world.upload(ada, CSV).headers["location"]

    def release(days: int) -> int:
        with _tenant_session(world.app_url, world.tenant_id) as db, db.begin():
            return release_run_files(
                db,
                world.storage,
                tenant_id=world.tenant_id,
                now=datetime.now(UTC) + timedelta(days=days),
            )

    assert release(6) == 0  # waiting: kept
    world.work()
    assert release(89) == 0
    assert release(91) == 1
    assert release(91) == 0
    states = [s for (s,) in world.rows("SELECT state FROM mod_files.stored_files")]
    assert states == ["deletion_pending"]
    page = seen(ada.get(run))
    assert "Change columns" not in page
    refused = post(ada, page, f"{run}/import")
    assert refused.status_code == 409 and "no longer kept" in refused.text


def test_an_application_without_a_host_does_not_start() -> None:
    before = (contributions._active, contributions._datasets)
    try:
        with pytest.raises(ContributionError, match="needs a host"):
            install_contributions(ContributionRegistry((files_module, imports_module)))
    finally:
        contributions._active, contributions._datasets = before


def test_the_runner_task_carries_a_run_and_ends_it_when_it_gave_up(world) -> None:
    from contextlib import contextmanager

    from dotmac_imports.access import ImportCaller
    from dotmac_imports.service import assign_work
    from dotmac_imports.tasks import RunArgs, advance, stop
    from dotmac_kernel.jobs import RunFailed

    ada = world.as_("ada")
    first = uuid.UUID(world.upload(ada, CSV).headers["location"].rsplit("/", 1)[1])
    second = uuid.UUID(
        world.upload(ada, b"Ref,Amount\nE-1,1\n").headers["location"].rsplit("/", 1)[1]
    )

    @contextmanager
    def transaction():
        with _tenant_session(world.app_url, world.tenant_id) as db, db.begin():
            yield db

    sessions = SimpleNamespace(transaction=transaction)
    context = SimpleNamespace(tenant_id=world.tenant_id)
    advance(sessions, RunArgs(run_id=first), context)

    work = uuid.uuid4()
    caller = ImportCaller(
        world.tenant_id, world.source.ids["ada"], world.source.resolve
    )
    with transaction() as db:
        assert assign_work(db, caller, run_id=second, work_id=work)
    failed = {"args": {"run_id": str(second)}, "status": "failed"}
    for failed_work, expected in ((uuid.uuid4(), "pending"), (work, "failed")):
        with transaction() as db:
            stop(
                db,
                RunFailed(run_id=failed_work, error_type="X", started=True, **failed),
                context,
            )
        query = "SELECT id, status FROM mod_imports.import_runs"
        found = {run: status for run, status in world.rows(query)}  # noqa: C416
        assert found[second] == expected
    assert found[first] == "dry_run_ready"


def stored(world) -> list[Path]:
    return [path for path in world.storage._root.rglob("*") if path.is_file()]


def test_an_old_format_workbook_is_uploaded_and_checked(world) -> None:
    made = xlwt.Workbook()
    page = made.add_sheet("Sheet1")
    for r, line in enumerate((("Ref", "Amount"), ("A-1", 10), ("A-2", 20.5))):
        for c, value in enumerate(line):
            page.write(r, c, value)
    out = io.BytesIO()
    made.save(out)
    ada = world.as_("ada")
    sent = world.upload(ada, out.getvalue(), "old.xls")
    assert sent.status_code == 303, re.findall(r"field__error[^<]*>[^<]*", sent.text)
    world.work()
    assert "Import 2" in seen(ada.get(sent.headers["location"]))


def test_a_macro_workbook_is_read_and_its_macros_are_not_kept(world) -> None:
    ada = world.as_("ada")
    data = book(
        sheet(cell("Ref") + cell("Amount"), cell("A-1") + number("3")),
        extra={"xl/vbaProject.bin": "MADE-UP-MACRO"},
    )
    sent = world.upload(ada, data, "r.xlsm")
    assert sent.status_code == 303, re.findall(r"field__error[^<]*>[^<]*", sent.text)
    world.work()
    assert "Import 1" in seen(ada.get(sent.headers["location"]))
    kept = [p.read_bytes() for p in stored(world)]
    assert len(kept) == 2
    for content in kept:
        if content[:2] == b"PK":
            names = zipfile.ZipFile(io.BytesIO(content)).namelist()
            assert "xl/vbaProject.bin" not in names


def test_the_counts_are_drawn_as_record_facts(world) -> None:
    ada = world.as_("ada")
    run = world.upload(ada, CSV).headers["location"]
    world.work()
    page = seen(ada.get(run))
    assert "dmui-record-facts" in page and "<div><dt>" not in page


def test_a_mark_below_the_first_rows_is_still_asked_about(world) -> None:
    ada = world.as_("ada")
    lines = [f"A-{n},1\n".encode() for n in range(1, 7)]
    data = b"Ref,Amount\n" + b"".join(lines) + b"'+cmd,1\n"
    sent = world.upload(ada, data)
    assert sent.headers["location"].endswith("/match")
    assert "Exported from this system?" in seen(ada.get(sent.headers["location"]))


@pytest.mark.parametrize("separator", [b";", b"\t"])
def test_a_file_with_another_separator_loads(world, separator: bytes) -> None:
    ada = world.as_("ada")
    data = CSV.replace(b",", separator)
    run = world.upload(ada, data).headers["location"]
    world.work()
    page = seen(ada.get(run))
    assert "Import 2" in page, page[-800:]
    done = post(ada, page, f"{run}/import")
    world.work()
    assert "Finished" in seen(ada.get(done.headers["location"]))


def release(world, days: int) -> int:
    with _tenant_session(world.app_url, world.tenant_id) as db, db.begin():
        return release_run_files(
            db,
            world.storage,
            tenant_id=world.tenant_id,
            now=datetime.now(UTC) + timedelta(days=days),
        )


def states(world) -> list[str]:
    return [s for (s,) in world.rows("SELECT state FROM mod_files.stored_files")]


ACCOUNT = FileChoice(
    "account",
    "Bank account",
    value_type="reference",
    required=True,
    options=lambda db, tenant: [("a1", "Main")],
)


@pytest.mark.parametrize("world", [{"choices": (ACCOUNT,)}], indirect=True)
def test_nothing_is_kept_of_an_upload_that_is_refused(world) -> None:
    ada = world.as_("ada")
    answer = world.upload(ada, CSV)
    assert answer.status_code != 303 and "Bank account is required" in answer.text
    assert states(world) == []
    kept = [p for p in Path(world.storage_dir).rglob("*") if p.is_file()]
    assert kept == []


def test_an_upload_nobody_matches_is_ended_and_let_go(world) -> None:
    ada = world.as_("ada")
    sent = world.upload(ada, b"One,Two\n1,2\n")
    assert sent.headers["location"].endswith("/match")
    assert release(world, 6) == 0
    assert release(world, 8) == 1
    assert states(world) == ["deletion_pending"]
    assert world.rows("SELECT status, error_code FROM mod_imports.import_runs") == [
        ("cancelled", "never_matched")
    ]


def test_a_check_no_worker_ever_began_is_ended(world) -> None:
    ada = world.as_("ada")
    world.upload(ada, CSV)  # queued, never worked
    assert release(world, 6) == 0
    assert release(world, 8) == 1
    assert world.rows("SELECT status, error_code FROM mod_imports.import_runs") == [
        ("cancelled", "never_started")
    ]


def test_both_files_of_a_workbook_are_let_go(world) -> None:
    ada = world.as_("ada")
    data = book(sheet(cell("Ref") + cell("Amount"), cell("A-9") + number("3")))
    world.upload(ada, data, "r.xlsx")
    world.work()
    with _tenant_session(world.app_url, world.tenant_id) as db, db.begin():
        db.execute(
            text(
                "UPDATE mod_imports.import_runs "
                "SET updated_at = now() - interval '100 days'"
            )
        )
    assert release(world, 0) == 2
    assert states(world) == ["deletion_pending"] * 2


def test_a_run_whose_file_is_not_ours_does_not_hold_up_the_rest(world) -> None:
    ada = world.as_("ada")
    world.upload(ada, CSV)
    world.work()
    with _tenant_session(world.app_url, world.tenant_id) as db, db.begin():
        db.execute(
            text("UPDATE mod_imports.import_runs SET source_file_id = :f"),
            {"f": uuid.uuid4()},
        )
    assert release(world, 91) == 0
    assert world.rows(
        "SELECT files_released_at IS NOT NULL FROM mod_imports.import_runs"
    ) == [(True,)]


def test_a_run_is_of_the_audience_that_sent_it(world) -> None:
    ada = world.as_("ada")
    run = world.upload(ada, CSV).headers["location"]
    world.work()
    assert world.rows("SELECT audience FROM mod_imports.import_runs") == [("staff",)]
    world.source.audiences["ada"] = "customer"
    for audience in ("customer", None):
        world.source.audiences["ada"] = audience
        assert ada.get(run).status_code != 200


SECRET_FIELDS = FieldSet(
    (
        FieldSpec("reference", label="Reference", required=True),
        FieldSpec("identity", label="Identity", private=True),
        FieldSpec(
            "amount",
            label="Amount",
            value_type="decimal",
            decimals=2,
            required=True,
        ),
    )
)


@pytest.mark.parametrize("world", [{"fields": SECRET_FIELDS}], indirect=True)
def test_private_columns_of_rejected_rows_go_only_to_the_sender(world) -> None:
    ada, ben = world.as_("ada"), world.as_("ben")
    data = b"Reference,Identity,Amount,Note\nC-1,N-77,1.005,hush\n"
    run = world.upload(ada, data, mode="good_rows").headers["location"]
    world.work()
    own = ada.get(f"{run}/rejected").content.decode("utf-8-sig")
    assert "N-77" in own and "hush" in own
    world.source.held["ben"].add(SEE_ALL_PERMISSION)
    other = ben.get(f"{run}/rejected").content.decode("utf-8-sig")
    assert "C-1" in other and "N-77" not in other and "hush" not in other
    said = world.rows(
        "SELECT details::text FROM public.audit_events "
        "WHERE action LIKE '%export%' ORDER BY occurred_at"
    )
    assert "identity" in said[0][0] and "c0" not in said[0][0]


def test_only_the_sender_sees_the_cells_of_the_file(world) -> None:
    ada, ben = world.as_("ada"), world.as_("ben")
    match = world.upload(ada, b"One,Two\nhush,2\n").headers["location"]
    world.source.held["ben"].add(SEE_ALL_PERMISSION)
    answer = ben.get(match)
    assert answer.status_code != 200 and "hush" not in answer.text


PRICED = FieldSet(
    (
        FieldSpec("reference", label="Reference", required=True),
        FieldSpec("amount", label="Amount", write_permission="widgets.price"),
    )
)


@pytest.mark.parametrize("world", [{"fields": PRICED}], indirect=True)
def test_a_fields_right_is_asked_at_matching(world) -> None:
    ada = world.as_("ada")
    sent = world.upload(ada, b"Ref,Value\nF-1,5\n")
    match = sent.headers["location"]
    assert match.endswith("/match"), sent.text
    refused = post(
        ada,
        seen(ada.get(match)),
        match,
        **{
            "m-0-name": "Ref",
            "m-0-choice": "reference",
            "m-1-name": "Value",
            "m-1-choice": "amount",
        },
    )
    assert refused.status_code != 303
    assert "amount" not in str(
        world.rows("SELECT column_mapping FROM mod_imports.import_runs")
    )


def test_a_file_a_waiting_run_still_needs_is_kept(world) -> None:
    ada = world.as_("ada")
    world.upload(ada, CSV)
    world.work()
    world.upload(ada, b"Ref,Amount\nZ-1,1\n")  # waiting, never worked
    with _tenant_session(world.app_url, world.tenant_id) as db, db.begin():
        db.execute(
            text(
                "UPDATE mod_imports.import_runs SET source_file_id = "
                "(SELECT source_file_id FROM mod_imports.import_runs "
                "WHERE status = 'dry_run_ready') WHERE status = 'pending'"
            )
        )
    assert release(world, 6) == 0


def test_what_was_sent_has_its_checksum_kept(world) -> None:
    ada = world.as_("ada")
    data = book(
        sheet(cell("Ref") + cell("Amount"), cell("A-1") + number("1")),
        extra={"xl/vbaProject.bin": "macro"},
    )
    world.upload(ada, data, "r.xlsm")
    ((sent, kept),) = world.rows(
        "SELECT sent_checksum_sha256, original_checksum_sha256 "
        "FROM mod_imports.import_runs"
    )
    assert sent == hashlib.sha256(data).hexdigest() and kept != sent


UNHELD = FieldSet(
    (
        FieldSpec("reference", label="Reference", aliases=frozenset({"Ref"})),
        FieldSpec("amount", label="Amount", write_permission="widgets.price"),
    )
)


@pytest.mark.parametrize("world", [{"fields": UNHELD}], indirect=True)
def test_the_right_of_a_field_is_asked_before_a_file_is_kept(world) -> None:
    answer = world.upload(world.as_("ada"), CSV)
    assert answer.status_code != 303
    assert [p for p in Path(world.storage_dir).rglob("*") if p.is_file()] == []


def test_the_reader_is_given_the_row_limit(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[int] = []
    convert = isolated.convert

    def noted(data: bytes, **options: Any) -> Any:
        given.append(options["max_rows"])
        return convert(data, **options)

    monkeypatch.setattr(isolated, "convert", noted)
    ada = world.as_("ada")
    data = book(sheet(cell("One") + cell("Two"), cell("A-1") + number("1")))
    match = world.upload(ada, data, "r.xlsx").headers["location"]
    post(
        ada,
        seen(ada.get(match)),
        match,
        **{
            "m-0-name": "One",
            "m-0-choice": "reference",
            "m-1-name": "Two",
            "m-1-choice": "amount",
        },
    )
    assert len(given) == 2 and len(set(given)) == 1 and given[0] <= 50_000
    assert given[0] == GOOD_ROWS_MAX_ROWS.default
