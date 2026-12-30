"""A file is stored, put on a record and kept while the record uses it;
released, it can be deleted.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from dotmac_files import PreparedFile, stage_file
from dotmac_files.contracts import FileInUse, InvalidFileState, StoredFileNotFound
from dotmac_files.links import attach_file, release_file_link
from dotmac_files.recycle import FILE_RECORD_TYPE
from dotmac_files.service import download_target, request_deletion
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_records import bin as recycle

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J62")
@pytest.mark.journey("E76")
def test_a_file_is_kept_while_used(cast: Cast) -> None:
    held = Held()
    me = cast.person("clerk")
    file_id, record = uuid4(), uuid4()
    with cast.staff("clerk", frozenset()) as ctx:
        scope = TenantScope(ctx.tenant_id)
        stage_file(
            ctx.db,
            prepared=PreparedFile(
                id=file_id,
                scope=scope,
                provider_code="walk",
                storage_key=f"walk/{held.run}",
                declared_media_type="application/pdf",
                detected_media_type="application/pdf",
                checksum_sha256="sha256:" + "0" * 64,
                uploaded_by=me,
                original_filename="paper.pdf",
                size_bytes=10,
            ),
        )
        attach_file(
            ctx.db,
            scope=scope,
            file_id=file_id,
            record_type="walk.record",
            record_id=record,
            now=ctx.now,
        )
        download_target(ctx.db, scope=scope, file_id=file_id)
    with cast.staff("clerk", frozenset()) as ctx, pytest.raises(FileInUse):
        request_deletion(
            ctx.db, scope=TenantScope(ctx.tenant_id), file_id=file_id, now=ctx.now
        )
    with cast.staff("clerk", frozenset()) as ctx:
        scope = TenantScope(ctx.tenant_id)
        release_file_link(
            ctx.db,
            scope=scope,
            file_id=file_id,
            record_type="walk.record",
            record_id=record,
        )
        request_deletion(ctx.db, scope=scope, file_id=file_id, now=ctx.now)
    with cast.staff("clerk", frozenset()) as ctx, pytest.raises(InvalidFileState):
        download_target(ctx.db, scope=TenantScope(ctx.tenant_id), file_id=file_id)

    # one deleted by mistake waits in the recycle bin and comes back
    other = uuid4()
    with cast.staff("clerk", frozenset()) as ctx:
        scope = TenantScope(ctx.tenant_id)
        stage_file(
            ctx.db,
            prepared=PreparedFile(
                id=other,
                scope=scope,
                provider_code="walk",
                storage_key=f"walk/{held.run}-other",
                declared_media_type="application/pdf",
                detected_media_type="application/pdf",
                checksum_sha256="sha256:" + "1" * 64,
                uploaded_by=me,
                original_filename="other.pdf",
                size_bytes=10,
            ),
        )
        gone = recycle.delete_record(
            ctx.db,
            tenant_id=ctx.tenant_id,
            code=FILE_RECORD_TYPE,
            record_id=other,
            actor_id=me,
            now=ctx.now,
        )
        assert not gone.removed, "a file was removed at once"
    with cast.staff("clerk", frozenset()) as ctx, pytest.raises(StoredFileNotFound):
        download_target(ctx.db, scope=TenantScope(ctx.tenant_id), file_id=other)
    with cast.staff("clerk", frozenset()) as ctx:
        recycle.restore_entry(
            ctx.db, tenant_id=ctx.tenant_id, entry_id=gone.entry_id, actor_id=me
        )
    with cast.staff("clerk", frozenset()) as ctx:
        download_target(ctx.db, scope=TenantScope(ctx.tenant_id), file_id=other)
