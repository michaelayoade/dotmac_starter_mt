"""A held file is not deleted until the hold is released. Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from dotmac_files import PreparedFile, stage_file
from dotmac_files.contracts import FileHeld, InvalidFileState
from dotmac_files.holds import list_holds, place_hold, release_hold
from dotmac_files.service import download_target, request_deletion
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J62")
def test_a_held_file_stays(cast: Cast) -> None:
    held = Held()
    me = cast.person("clerk")
    file_id = uuid4()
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
        hold = place_hold(
            ctx.db,
            scope=scope,
            file_id=file_id,
            reason="A dispute",
            placed_by=me,
            now=ctx.now,
        )
    with cast.staff("clerk", frozenset()) as ctx, pytest.raises(FileHeld):
        request_deletion(
            ctx.db, scope=TenantScope(ctx.tenant_id), file_id=file_id, now=ctx.now
        )
    with cast.staff("clerk", frozenset()) as ctx:
        scope = TenantScope(ctx.tenant_id)
        download_target(ctx.db, scope=scope, file_id=file_id)
        release_hold(
            ctx.db, scope=scope, hold_id=hold.hold_id, released_by=me, now=ctx.now
        )
        assert not [
            h
            for h in list_holds(ctx.db, scope=scope, file_id=file_id)
            if h.released_at is None
        ]
        request_deletion(ctx.db, scope=scope, file_id=file_id, now=ctx.now)
    with cast.staff("clerk", frozenset()) as ctx, pytest.raises(InvalidFileState):
        download_target(ctx.db, scope=TenantScope(ctx.tenant_id), file_id=file_id)
