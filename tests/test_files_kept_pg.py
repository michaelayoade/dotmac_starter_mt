"""Who is told what holds a stored file, and what the health page counts of a
private record's file. Written new, not run.

Cases, not a walk: the grievance's file is attached by the files module's own
functions, and the rights of one reader are given exactly.

The Files list, a file's own page, an export and a reading of the data all ask
the one function behind "Belongs to". The column takes no filter and no sort,
so no search can reach a record through it.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_files import FilePolicy, attach_file, prepare_upload, stage_file
from dotmac_files.cleanup import installed_provider
from dotmac_files.lists import _FILE, FILE_KIND
from dotmac_files.models import TenantStoredFile
from dotmac_files.own import STAFF_FILES
from dotmac_kernel.app_health import read_sections
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import OWN, STAFF, DatasetQuery, Use, Viewer
from dotmac_kernel.doctype_resource import create_own, staff_files_open
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.testing.kind_conformance import World

from app.example.main import app
from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import HR
from tests.test_every_kind import database, world  # noqa: F401  (fixtures)

_LEAD = ("lead", "team_lead")
_BOSS = ("boss", "super_administrator")
_FILES_ONLY = frozenset({"files.files.read"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:  # noqa: F811
    made = Cast(world, database)
    yield made
    made.close()


def _pdf(number: int) -> bytes:
    return b"%%PDF-1.4\n%% made up %d\nstartxref\n0\n%%%%EOF\n" % number


def _project_files(cast: Cast, number: int) -> list[UUID]:
    held = Held()
    lead = cast.hired(*_LEAD)
    with cast.acting(*_LEAD) as ctx:
        make(
            ctx,
            held,
            f"case:{held.run}:project",
            "project",
            "project",
            given={
                "code": f"B{held.run[:6]}",
                "name": "Made-up survey",
                "owner_id": str(lead),
                "template_id": "",
                "project_type_id": "",
                "customer_id": "",
                "about_id": "",
            },
        )
    road, item = record_files_road(), kind("project")
    assert road is not None and road.add is not None
    record = UUID(held.ids["project"])
    files = []
    for one in range(number):
        with cast.acting(*_LEAD) as ctx:

            def open_(lock: bool, ctx: ListContext = ctx) -> None:
                staff_files_open(ctx, item, record, lock=lock)

            open_(False)
            files.append(road.add(ctx, item.code, record, [_pdf(one)], open_))
    return files


def _grievance_file(cast: Cast) -> UUID:
    """A file on a draft grievance: a private record."""
    held = Held()
    writer = cast.hired("writer", "staff")
    with cast.staff("hr", HR) as ctx:
        make(
            ctx,
            held,
            f"case:{held.run}:writer",
            "writer",
            "employee",
            given={"person": str(writer), "joined_on": ctx.now.date().isoformat()},
        )
    with cast.outside(OWN, writer) as ctx:
        case = create_own(
            ctx,
            kind("grievance"),
            {
                "matter": "Conduct of a colleague",
                "about_words": "",
                "happened": "Made up.",
            },
            f"case:{held.run}",
        )
    with cast.acting(*_BOSS) as ctx:
        scope = TenantScope(ctx.tenant_id)
        prepared = prepare_upload(
            installed_provider("local_disk"),
            scope=scope,
            policy=FilePolicy(
                max_bytes=4096,
                allowed_extensions=frozenset({".pdf"}),
                allowed_media_types=frozenset({"application/pdf"}),
                use_code=STAFF_FILES.use.code,
            ),
            original_filename="made-up.pdf",
            declared_media_type="application/pdf",
            chunks=(_pdf(99),),
        )
        stored = stage_file(ctx.db, prepared=prepared)
        attach_file(
            ctx.db,
            scope=scope,
            file_id=stored.id,
            record_type=kind("grievance").code,
            record_id=UUID(str(case)),
            now=datetime.now(UTC),
        )
        return stored.id


def _read(ctx: ListContext, file_id: UUID) -> list[dict[str, object]]:
    """The data as the list, an export or a reading of it gets it."""
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF, db=ctx.db)
    query = DatasetQuery(viewer, ("id", "belongs_to"), {}, None, 1, ids=(str(file_id),))
    return list(_FILE.reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows)


def _on_its_page(ctx: ListContext, file_id: UUID) -> dict[str, object] | None:
    return FILE_KIND.declared.spec.reader.records(ctx, [str(file_id)]).get(str(file_id))


def test_belongs_to_names_the_record_only_to_who_may_see_it(cast: Cast) -> None:
    (file_id,) = _project_files(cast, 1)
    with cast.acting(*_BOSS) as ctx:
        page = _on_its_page(ctx, file_id)
        assert page is not None and page["belongs_to"] == "Project: Made-up survey"
        assert [row["belongs_to"] for row in _read(ctx, file_id)] == [
            "Project: Made-up survey"
        ]
    with cast.staff("reads files only", _FILES_ONLY) as ctx:
        page = _on_its_page(ctx, file_id)
        assert page is not None and not page.get("belongs_to")
        assert [row.get("belongs_to") or "" for row in _read(ctx, file_id)] == [""]


def test_a_private_records_file_is_not_there_at_all(cast: Cast) -> None:
    file_id = _grievance_file(cast)
    with cast.staff("reads files only", _FILES_ONLY) as ctx:
        assert _on_its_page(ctx, file_id) is None
        assert _read(ctx, file_id) == []


def test_no_search_reaches_a_record_through_the_column() -> None:
    (column,) = [c for c in _FILE.columns if c.name == "belongs_to"]
    assert column.uses is not None
    assert not column.uses & (Use.FILTER | Use.SORT)


def test_the_health_page_only_counts_a_private_records_file(cast: Cast) -> None:
    files = _project_files(cast, 2)
    private = _grievance_file(cast)
    cast.run_job("files", "files.check_kept")
    disk = installed_provider("local_disk")
    with cast.acting(*_BOSS) as ctx:
        for file_id in (files[0], private):
            stored = ctx.db.get(TenantStoredFile, file_id)
            assert stored is not None
            key = stored.storage_key
            (disk._root / key).unlink()  # type: ignore[attr-defined]
    cast.run_job("files", "files.check_kept")

    (said,) = [
        line.value
        for item in read_sections(app, cast.organisation)
        if item.section.code == "files.storage"
        for line in item.lines
        if line.name == "Stored files"
    ]
    assert "files not found: 1, 1 more, of records not everybody sees" in said
