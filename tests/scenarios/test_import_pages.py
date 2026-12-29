"""Files come in by the upload page's own handlers: payees (and the run is then
taken back), stock items, projects, vehicles, assets, staff
and accounts.

The person is the super administrator, whose rights are read from the
database: loading a list is a right no other role of the pack starts with. The
worker is stood in for: the walk does the run's steps itself. Written new, not run.

Journals and orders have their own walk (test_old_records_loaded). Known stop:
D-1388, most loads are not taken back.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial

import pytest
from dotmac_imports import pages
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ImportMode
from dotmac_imports.files import read_source
from dotmac_imports.host import ImportHost, the_host
from dotmac_imports.kinds import get_kind
from dotmac_imports.steps import do_next_step
from dotmac_kernel.person_now import person_now
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast

#: The super administrator, who holds every right.
BOSS = ("first administrator", "staff")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _rows(run: str) -> dict[str, dict[str, str]]:
    """One made-up row for each load: by field name."""
    return {
        "payee": {"name": f"Payee {run}"},
        "account": {
            "code": f"8{run[:5]}",
            "name": f"Loaded account {run}",
            "category_id": f"9{run[:5]}",
            "kind": "POSTING",
            "normal_balance": "DEBIT",
        },
        "supplier": {
            "name": f"Supplier {run}",
            "email": f"supplier-{run}@example.com",
            "currency_code": "NGN",
            "payment_days": "30",
        },
        "item": {
            "sku": f"SKU-{run}",
            "name": f"Cable {run}",
            "base_uom": "m",
            "currency_code": "NGN",
        },
        "project": {"code": f"P-{run}", "name": f"Build {run}", "priority": "normal"},
        "vehicle": {
            "code": f"V-{run}",
            "make": "Made-up",
            "model": "Van",
            "year": "2024",
        },
        "asset": {"name": f"Ladder {run}", "kind": "tool"},
        "employee": {
            "first_name": "Made-up",
            "last_name": f"Loaded {run}",
            "staff_number": f"N-{run}",
            "joined_on": "2025-01-06",
        },
    }


@pytest.mark.journey("E81")
def test_files_are_uploaded_applied_and_one_taken_back(cast: Cast) -> None:
    held = Held()
    loads = _rows(held.run[:8])
    declared = {code: get_kind(kind(code).code) for code in loads}
    me = cast.hired(*BOSS)
    people = partial(person_now, audience=STAFF)
    caller = ImportCaller(cast.organisation, me, people)
    storage = the_host().storage
    host = ImportHost(storage=storage, start=lambda db, tenant_id, run_id: None)

    def tx():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    def open_file(tenant_id, file_id):  # type: ignore[no-untyped-def]
        with tx() as db:
            return read_source(db, storage, tenant_id=tenant_id, file_id=file_id)

    def work(run_id) -> None:  # type: ignore[no-untyped-def]
        while do_next_step(
            tx,
            people,
            tenant_id=cast.organisation,
            run_id=run_id,
            open_file=open_file,
        ):
            pass

    def count(code: str, *where: object) -> int:
        with cast.acting(*BOSS) as ctx:
            table = kind(code).model
            return ctx.db.scalar(select(func.count()).select_from(table).where(*where))

    def out_of_use() -> int:
        return count("payee", kind("payee").model.active.is_(False))

    # an account is filed under a class, named in the file by its code
    with cast.acting(*BOSS) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:class",
            "class",
            "account_category",
            given={
                "code": f"9{held.run[:5]}",
                "name": f"Loaded costs {held.run[:8]}",
                "account_class": "EXPENSE",
            },
        )

    applied = {}
    for code, row in loads.items():
        declared_as = declared[code]
        headings = {f.name: f.heading for f in declared_as.fields.fields}
        said = ",".join(headings[name] for name in row)
        data = f"{said}\n{','.join(row.values())}\n".encode()
        before = count(code)
        with cast.acting(*BOSS) as ctx:
            at = pages.Person(ctx.db, host, caller, "Made-up loader")
            begun = pages.begin(
                at,
                kind_code=declared_as.code,
                upload=pages.Upload(f"{code}.csv", data),
                mode=ImportMode.ALL_OR_NOTHING.value,
                sheet="",
                heading_row=1,
                formats=pages.default_formats(at),
                choices={},
            )
            assert not begun.match, f"{code}: the columns are not matched"
        work(begun.run_id)
        assert count(code) == before, f"{code}: the trial saved"
        with cast.acting(*BOSS) as ctx:
            at = pages.Person(ctx.db, host, caller, "Made-up loader")
            applied[code] = pages.import_checked(at, begun.run_id)
        work(applied[code])
        assert count(code) == before + 1, f"{code}: not loaded"

    # the payees are taken back: what was shown is what is done
    before = out_of_use()
    with cast.acting(*BOSS) as ctx:
        at = pages.Person(ctx.db, host, caller, "Made-up loader")
        seen = pages.undo_preview(at, applied["payee"])
        assert seen.takes == 1, seen.records
        pages.undo_run(at, applied["payee"], seen.takes, "Loaded twice")
    work(applied["payee"])
    with cast.acting(*BOSS) as ctx:
        at = pages.Person(ctx.db, host, caller, "Made-up loader")
        assert pages.undo_state(at, applied["payee"]) == (
            True,
            "1 taken back, 0 left in place",
        )
    assert out_of_use() == before + 1, "the payee is still in use"
