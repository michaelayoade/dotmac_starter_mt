"""A stored file that is gone or changed is noticed, said, and put back; a wrong
volume marks nothing. Written new, not run.

The accidents are played on the disk itself: a directory moved away, a file
removed, a file overwritten. The restored copy is made and named as whoever runs
the installation does it. Everything else is pressed as a person presses it.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_files import restored, web
from dotmac_files.cleanup import installed_provider
from dotmac_files.lists import FILE_KIND
from dotmac_files.models import TenantStoredFile
from dotmac_kernel.app_health import read_sections
from dotmac_kernel.doctype_resource import staff_files_open
from dotmac_kernel.list_action import run_action
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.health_routes import app_health_mark

from app.example.main import app
from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast

_LEAD = ("lead", "team_lead")
_ADMIN = ("administrator", "admin")
_STORAGE = "files.storage"
_NONE_THERE = "none of the files known to be there"


def _pdf(number: int) -> bytes:
    return b"%%PDF-1.4\n%% made up %d\nstartxref\n0\n%%%%EOF\n" % number


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _check(cast: Cast) -> None:
    cast.run_job("files", "files.check_kept")


def _row(cast: Cast, file_id: UUID) -> tuple[str, str, str]:
    """``(state, key on the disk, why it is lost)``."""
    with cast.acting(*_ADMIN) as ctx:
        stored = ctx.db.get(TenantStoredFile, file_id)
        assert stored is not None
        return stored.state, stored.storage_key, stored.lost_reason or ""


def _states(cast: Cast, files: list[UUID]) -> list[str]:
    return [_row(cast, one)[0] for one in files]


def _health(cast: Cast) -> str:
    return " | ".join(
        f"{line.name}: {line.value}"
        for item in read_sections(app, cast.organisation)
        if item.section.code == _STORAGE
        for line in item.lines
    )


def _press(cast: Cast, action: str, file_id: UUID, **values: str) -> None:
    """A button of the Files list, with the boxes its form draws."""
    spec = FILE_KIND.declared.spec
    with cast.acting(*_ADMIN) as ctx:
        version = spec.version
        seen = (
            None
            if version is None or version.read is None
            else version.read(ctx, str(file_id))
        )
        offered, needed = samples.list_action_boxes(
            ctx, spec.action(action), str(file_id)
        )
        samples.pressed(f"files.{action}", offered=offered, needed=needed, given=values)
        run_action(
            ctx,
            spec,
            action,
            str(file_id),
            values,
            seen,
            key=f"walk:{action}:{file_id}:{ctx.now.isoformat()}",
        )


def _storage_is_right(cast: Cast, ref: str) -> None:
    """The button of the health page."""
    with cast.acting(*_ADMIN) as ctx:
        app_health_mark(
            SimpleNamespace(app=app, url=SimpleNamespace(path="/app-health")),
            section=_STORAGE,
            ref=ref,
            db=ctx.db,
            platform_db=ctx.db,
            tenant=ctx.db.get(Tenant, ctx.tenant_id),
            party=ctx.db.get(Party, UUID(ctx.actor_id)),
        )


def _download(cast: Cast, record: UUID, file_id: UUID) -> tuple[int, bytes]:
    person = cast.hired(*_LEAD)
    with cast.acting(*_LEAD) as ctx:
        answer = web.files_download(
            kind("project").code,
            record,
            file_id,
            db=ctx.db,
            tenant=ctx.db.get(Tenant, ctx.tenant_id),
            party=ctx.db.get(Party, person),
        )
    return answer.status_code, bytes(getattr(answer, "body", b""))


def _project_with_files(cast: Cast, number: int) -> tuple[UUID, list[UUID]]:
    held = Held()
    lead = cast.hired(*_LEAD)
    with cast.acting(*_LEAD) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:project",
            "project",
            "project",
            given={
                "code": f"K{held.run[:6]}",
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

            def open_(lock: bool, ctx=ctx) -> None:
                staff_files_open(ctx, item, record, lock=lock)

            open_(False)
            files.append(road.add(ctx, item.code, record, [_pdf(one)], open_))
    return record, files


@pytest.mark.journey("E76")
def test_a_lost_file_is_noticed_and_put_back(
    cast: Cast, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(restored, "_COPIES", {})
    monkeypatch.setattr(restored, "_ABSENT", set())
    record, files = _project_with_files(cast, 3)
    one, two, three = files
    _check(cast)
    assert _states(cast, files) == ["available"] * 3

    # The files backup, kept before anything goes wrong.
    disk = installed_provider("local_disk")
    root = disk._root  # type: ignore[attr-defined]
    own = Path("tenants") / str(cast.organisation)
    shutil.copytree(root / own, tmp_path / "copy" / own)
    at = {file_id: root / _row(cast, file_id)[1] for file_id in files}

    # A wrong volume: nothing is marked, and the health page says what it saw.
    # beside it, on the same disk: a rename across disks is refused
    aside = root / f"aside-{cast.organisation}"
    (root / own).rename(aside)
    try:
        _check(cast)
        assert _states(cast, files) == ["available"] * 3
        assert _NONE_THERE in _health(cast)
    finally:
        aside.rename(root / own)
    _check(cast)
    assert _NONE_THERE not in _health(cast)

    # One file is lost.
    at[one].unlink()
    _check(cast)
    assert _states(cast, files) == ["missing", "available", "available"]
    assert "files not found: 1" in _health(cast)
    status, said = _download(cast, record, one)
    assert status == 409 and b"in the storage any more" in said
    _press(cast, "try_again", one)
    assert _row(cast, one)[0] == "missing"
    _press(cast, "lost", one, why_lost="The made-up disk failed")
    assert _row(cast, one)[2] == "The made-up disk failed"
    assert "files not found" not in _health(cast)

    # It turns up after all.
    at[one].write_bytes(_pdf(0))
    _press(cast, "try_again", one)
    assert _row(cast, one) == ("available", _row(cast, one)[1], "")

    # One is overwritten, and put back from the restored copy.
    at[two].write_bytes(b"x" * len(_pdf(1)))  # as long as what was kept
    _check(cast)
    assert _row(cast, two)[0] == "damaged"
    restored.name_restored_copy("local_disk", tmp_path / "copy", beside=root)
    assert "Restored copy of local_disk" in _health(cast)
    _press(cast, "put_back", two)
    assert _row(cast, two)[0] == "available"
    assert _download(cast, record, two)[0] == 200
    assert at[two].read_bytes() == _pdf(1)

    # All are lost for good: a person says the storage is the right one.
    for path in at.values():
        path.unlink()
    _check(cast)
    assert _states(cast, files) == ["available"] * 3
    _storage_is_right(cast, "local_disk")
    _check(cast)
    assert _states(cast, files) == ["missing"] * 3
    for file_id in (one, two, three):
        _press(cast, "put_back", file_id)
    assert _states(cast, files) == ["available"] * 3
    _check(cast)
    assert _NONE_THERE not in _health(cast)
