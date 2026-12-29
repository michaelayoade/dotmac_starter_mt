"""A file from its bytes to their end: added by staff to a record, read back as
it went in, kept while the record uses it, moved to the recycle bin, brought
back, removed for good, and its bytes deleted by the files job.

Files are kept in a folder of the walk. The record's own page, which says who
may add to it, is stood in for. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from dotmac_files import cleanup, own
from dotmac_files.contracts import FileState
from dotmac_files.keeping import TIMES_LIST
from dotmac_files.lists import FILE_KIND
from dotmac_files.local_disk import LocalDiskStorageProvider
from dotmac_files.models import TenantStoredFile
from dotmac_files.store import DeclaredFileStore
from dotmac_files.uses import keeping_spec
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_records import remove_now, restore_entry
from dotmac_records.models import BinEntry
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast

PAPER = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\nstartxref\n0\n%%EOF\n"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _visible(write: bool) -> None:
    """The stand-in for the record's page: this person may see and add."""


@pytest.mark.journey("J62")
@pytest.mark.journey("E76")
def test_a_file_from_upload_to_removal(cast: Cast, tmp_path: Path) -> None:
    provider = LocalDiskStorageProvider(tmp_path)
    with planted(cleanup, "_PROVIDERS", {provider.code: provider}):
        _walk(cast, provider)


def _walk(cast: Cast, provider: LocalDiskStorageProvider) -> None:
    held = Held()
    record = uuid4()
    spec = FILE_KIND.declared.spec

    with cast.acting("clerk", "staff") as ctx:
        with pytest.raises(ConflictError):
            own.staff_add(ctx, "walk.record", record, (b"MZ\x90\x00",), _visible)
    with cast.acting("clerk", "staff") as ctx:
        file_id = own.staff_add(ctx, "walk.record", record, (PAPER,), _visible)
    with cast.acting("clerk", "staff") as ctx:
        scope = TenantScope(ctx.tenant_id)
        store = DeclaredFileStore(provider, own.STAFF_FILES.use.code)
        target = store.read_target(ctx.db, scope=scope, file_ref=file_id)
        assert store.read_checked(scope=scope, target=target).content == PAPER
        key = ctx.db.get(TenantStoredFile, file_id).storage_key
        assert not ctx.can("records.bin.restore"), "a clerk may restore from the bin"

    def remove(step: str) -> None:
        with cast.acting("administrator", "admin") as ctx:
            run_action(
                ctx,
                spec,
                "remove",
                str(file_id),
                {},
                spec.version.read(ctx, str(file_id)),
                key=f"walk:{held.run}:{step}",
            )

    def entry() -> UUID:
        with cast.acting("administrator", "admin") as ctx:
            return ctx.db.scalars(
                select(BinEntry.id)
                .where(BinEntry.tenant_id == ctx.tenant_id)
                .order_by(BinEntry.deleted_at.desc())
                .limit(1)
            ).one()

    with pytest.raises(ActionRefused):
        remove("in use")
    with cast.acting("clerk", "staff") as ctx:
        own.staff_remove(ctx, "walk.record", record, file_id, _visible)
    remove("first")
    with cast.acting("administrator", "admin") as ctx:
        restore_entry(
            ctx.db,
            tenant_id=ctx.tenant_id,
            entry_id=entry(),
            actor_id=UUID(ctx.actor_id),
        )
    remove("second")
    with cast.acting("administrator", "admin") as ctx:
        remove_now(
            ctx.db,
            tenant_id=ctx.tenant_id,
            entry_id=entry(),
            actor_id=UUID(ctx.actor_id),
        )
        upsert_by_key(
            ctx.db,
            SettingDomain("files"),
            f"{own.STAFF_FILES.use.code}.purge",
            "true",
            tenant_id=ctx.tenant_id,
        )
    assert provider.exists(key), "the bytes went before the job ran"
    cast.run_job("files", "file_cleanup")
    assert not provider.exists(key), "removed for good, and the bytes are kept"
    # an unused file is marked for deletion only once its kind has a time
    with cast.acting("clerk", "staff") as ctx:
        unused = own.staff_add(ctx, "walk.record", record, (PAPER,), _visible)
    with cast.acting("clerk", "staff") as ctx:
        own.staff_remove(ctx, "walk.record", record, unused, _visible)

    def marked(ctx: ListContext) -> int:
        return cleanup.request_unused_deletions(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            now=ctx.now + timedelta(days=70),
        )

    with cast.acting("administrator", "admin") as ctx:
        assert marked(ctx) == 0, "marked with no keeping time"
        set_time = TIMES_LIST.actions[0].command
        key = keeping_spec(own.STAFF_FILES.use).key
        set_time(ctx, key, {"months": 1, "why": "walk"})
        assert marked(ctx) == 1
        state = ctx.db.get(TenantStoredFile, unused).state
        assert state == FileState.DELETION_PENDING
