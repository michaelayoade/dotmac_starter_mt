"""Payees are imported by the page's own commands: a file is sent, its columns
matched, the trial looked at, the run applied, and then taken back once.

Stood in: the job runner (the queued work is carried out here by its own
handler) and the place the application keeps files (a folder of the test).
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import host, pages, tasks
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ImportMode
from dotmac_imports.kinds import get_kind
from dotmac_imports.layouts import ImportLayout
from dotmac_imports.models import ImportRun
from dotmac_imports.undo import UndoRefused
from dotmac_imports.values import Formats
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.person_now import person_now
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.journey import Held, kind
from tests.scenarios.people import Cast

#: Real grants, read from the database by the page and by the runner.
BOSS = ("first administrator", "staff")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J83")
@pytest.mark.journey("E81")
def test_a_file_is_matched_applied_and_taken_back(cast: Cast, tmp_path: Path) -> None:
    folder = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: folder):
        _walk(cast)


def _walk(cast: Cast) -> None:
    held = Held()
    item = kind("payee")
    declared = get_kind(item.code)
    me = cast.hired(*BOSS)
    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(cast.engine, cast.organisation)
    )

    def at(ctx):  # type: ignore[no-untyped-def]
        return pages.Person(
            ctx.db,
            host.the_host(),
            ImportCaller(ctx.tenant_id, me, partial(person_now, audience=STAFF)),
            "Made-up importer",
        )

    def worker(run_id: UUID) -> None:
        with job_run("imports.advance"):
            tasks.advance(
                sessions,
                tasks.RunArgs(run_id=run_id),
                SimpleNamespace(tenant_id=cast.organisation),
            )

    def count(*where: object) -> int:
        with cast.acting(*BOSS) as ctx:
            return ctx.db.scalar(
                select(func.count()).select_from(item.model).where(*where)
            )

    start = count()
    data = "\n".join(
        ["Who we pay", *(f"Made-up {n} {held.run[:8]}" for n in ("one", "two"))]
    )
    with cast.acting(*BOSS) as ctx:
        begun = pages.begin(
            at(ctx),
            kind_code=declared.code,
            upload=pages.Upload("payees.csv", data.encode() + b"\n"),
            mode=ImportMode.ALL_OR_NOTHING.value,
            sheet="",
            heading_row=1,
            formats=Formats("iso", "point"),
            choices={},
        )
    assert begun.match, "a column of another name was matched without a person"
    with cast.acting(*BOSS) as ctx:
        shown = pages.columns(at(ctx), begun.run_id)
        assert shown.headings == ("Who we pay",)
        trial = pages.match(
            at(ctx),
            begun.run_id,
            pairs={"Who we pay": "name"},
            apostrophe="",
            keep_as=f"Made-up {held.run[:8]}",
        ).run_id
    worker(trial)
    with cast.acting(*BOSS) as ctx:
        # the matching is kept as a layout for the next file
        kept = select(ImportLayout.name).where(ImportLayout.tenant_id == ctx.tenant_id)
        assert f"Made-up {held.run[:8]}" in ctx.db.scalars(kept).all()
        run = ctx.db.get(ImportRun, trial)
        assert run.status == "dry_run_ready" and run.ok_rows == 2, run.status
    assert count() == start, "the trial saved something"
    with cast.acting(*BOSS) as ctx:
        applied = pages.import_checked(at(ctx), trial)
    worker(applied)
    assert count() == start + 2

    with cast.acting(*BOSS) as ctx:
        seen = pages.undo_preview(at(ctx), applied)
        assert seen.takes == 2 and not seen.refused, seen
    with cast.acting(*BOSS) as ctx:
        pages.undo_run(at(ctx), applied, seen.takes, "Loaded twice")
    worker(applied)
    with cast.acting(*BOSS) as ctx:
        assert pages.undo_state(at(ctx), applied) == (
            True,
            "2 taken back, 0 left in place",
        )
    assert count(item.model.active.is_(False)) == 2, "they are still in use"
    with pytest.raises(UndoRefused) as refused, cast.acting(*BOSS) as ctx:
        pages.undo_preview(at(ctx), applied)
    assert str(refused.value) == "This import was already undone."
