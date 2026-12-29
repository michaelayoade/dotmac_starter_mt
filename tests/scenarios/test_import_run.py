"""Payees come in as an import run: the trial names the bad row and nothing is
saved, a good file is tried, promoted and applied as a whole. The file's bytes
are handed to the engine as the worker would. The one importing is the company's
administrator, who holds every right (no role of the pack imports payees), and
who they are is the product's own answer. Written new, not run.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from functools import partial
from uuid import uuid4

import pytest
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ColumnMapping, PromotionRefused, SourceDocument
from dotmac_imports.kinds import get_kind
from dotmac_imports.service import (
    create_dry_run,
    promote,
    run_atomic_apply,
    validate_next_chunk,
)
from dotmac_kernel.person_now import person_now
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.journey import Held, kind
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E81")
def test_a_file_is_tried_and_then_applied(cast: Cast) -> None:
    held = Held()
    item = kind("payee")
    declared = get_kind(item.code)
    heading = next(f.heading for f in declared.fields.fields if f.name == "name")
    importer = ("first administrator", "staff")
    me = cast.hired(*importer)
    caller = ImportCaller(cast.organisation, me, partial(person_now, audience=STAFF))

    def tx():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    def tried(names: list[str]):  # type: ignore[no-untyped-def]
        data = "\n".join([heading, *names]).encode() + b"\n"
        source = SourceDocument(
            file_id=uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
        )
        with cast.acting(*importer) as ctx:
            run = create_dry_run(
                ctx.db,
                caller,
                kind=declared.code,
                source=source,
                mapping=ColumnMapping((("name", heading),)),
            ).id
        while True:
            with cast.acting(*importer) as ctx:
                progress = validate_next_chunk(ctx.db, caller, run_id=run, data=data)
            if progress.is_complete:
                return run, source, data

    def count() -> int:
        with cast.acting(*importer) as ctx:
            return ctx.db.scalar(select(func.count()).select_from(item.model))

    start = count()
    bad, source, _ = tried([f"Made-up {held.run[:8]}", '""'])
    with (
        cast.acting(*importer) as ctx,
        pytest.raises(PromotionRefused, match="failed row"),
    ):
        promote(ctx.db, caller, run_id=bad, source=source)
    assert count() == start, "a refused file saved something"
    good, source, data = tried([f"Made-up {n} {held.run[:8]}" for n in ("one", "two")])
    with cast.acting(*importer) as ctx:
        apply = promote(ctx.db, caller, run_id=good, source=source).run.id
    assert count() == start, "promoting saved before the apply"
    run_atomic_apply(tx, caller, run_id=apply, data=data)
    assert count() == start + 2
