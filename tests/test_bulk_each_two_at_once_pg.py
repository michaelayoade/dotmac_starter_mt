"""``bulk="each"``: two people press at once on the same rows. Each row is done
once; the other sees it changed. PostgreSQL, two sessions, two threads."""

from __future__ import annotations

import os
import threading
import uuid
from contextlib import contextmanager
from dataclasses import replace

from dotmac_kernel import list_bulk as bulk
from dotmac_kernel.lists import ActionSpec, RecordChanged, VersionSpec, Worked
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.test_list_reader_isolation_pg import (  # noqa: F401
    KEY,
    SPEC,
    ProbeReader,
    _ctx,
    _t,
    probe,
)


class _Reader(ProbeReader):
    """The version follows the state, so a closed row is another row."""

    def records(self, ctx, ids):
        found = super().records(ctx, ids)
        return {
            key: {**row, "version": 1 if row["state"] == "open" else 2}
            for key, row in found.items()
        }


def test_two_people_at_once_do_each_row_once(probe, tenant_a) -> None:  # noqa: F811
    engine = create_engine(os.environ["TEST_DATABASE_URL"], future=True)
    make = sessionmaker(bind=engine, autoflush=False)

    @contextmanager
    def session():
        with make() as db:
            db.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant_a.id)},
            )
            yield db
            db.commit()

    ids = sorted(probe["a"])
    together = threading.Barrier(2)
    closed: list[str] = []
    reader = _Reader()

    def close(ctx, record_id, values, expected_version) -> None:
        if record_id == ids[0]:
            together.wait(timeout=30)  # both have passed the version check
        state = ctx.db.execute(
            text("SELECT state FROM list_probe WHERE id::text = :i FOR UPDATE"),
            {"i": record_id},
        ).scalar_one()
        if state != "open":
            raise RecordChanged("closed meanwhile")
        ctx.db.execute(
            text("UPDATE list_probe SET state = 'closed' WHERE id::text = :i"),
            {"i": record_id},
        )
        closed.append(record_id)

    def read(ctx, record_id):
        found = reader.records(ctx, [record_id]).get(record_id)
        return None if found is None else str(found["version"])

    spec = replace(
        SPEC,
        reader=reader,
        version=VersionSpec(of=lambda row: str(row["version"]), read=read),
        actions=(
            ActionSpec(
                "close",
                _t("probe.close", "Close"),
                "probe.close",
                close,
                confirm=_t("probe.close.c", "Closes"),
                bulk="each",
                works_out=lambda ctx, record_id, values: Worked(rows=(("Closes",),)),
            ),
        ),
    )
    presses = []
    for person in (uuid.UUID(int=1), uuid.UUID(int=2)):
        with session() as db:
            ctx = replace(_ctx(db, tenant_a), actor_id=str(person))
            token = bulk.preview_bulk(ctx, spec, "close", ids, key=KEY).token
        presses.append((ctx, token))
    results: list[bulk.BulkResult] = []

    def press(ctx, token) -> None:
        with make() as own:
            results.append(
                bulk.run_each(
                    replace(ctx, db=own), spec, token, key=KEY, session=session
                )
            )

    threads = [threading.Thread(target=press, args=one) for one in presses]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    engine.dispose()

    assert sorted(closed) == ids
    assert len(results) == 2
    for record_id in ids:
        said = sorted(
            o.outcome for r in results for o in r.outcomes if o.id == record_id
        )
        assert said == sorted([bulk.DONE, bulk.CHANGED])
