"""Customers are loaded from a file by the import pages: a row without a last
name is named in the refused rows and nothing is saved; the good file makes a
person and a company, each with a number and a page of its own.

The one loading is the company's administrator, who holds every right: no role
of the pack loads customers. Stood in: the job runner (the queued work is
carried out here by its own handler) and the place the application keeps files
(a folder of the test). Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import host, pages, tasks
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ImportMode, PromotionRefused
from dotmac_imports.values import Formats
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.person_now import person_now
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, sees

BOSS = ("first administrator", "staff")
#: The file's headings are the words of the "New customer" form.
_HEADINGS = (
    "Person or company",
    "Category",
    "First name",
    "Last name",
    "Company name",
    "E-mail",
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E10", part=True)
def test_customers_are_loaded_from_a_file(cast: Cast, tmp_path: Path) -> None:
    folder = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: folder):
        _walk(cast)


def _file(*rows: tuple[str, ...]) -> bytes:
    return "\n".join(",".join(row) for row in (_HEADINGS, *rows)).encode() + b"\n"


def _walk(cast: Cast) -> None:
    held = Held()
    mark = held.run[:8]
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

    def accounts() -> list[UUID]:
        with cast.acting(*BOSS) as ctx:
            return list(
                ctx.db.scalars(
                    select(CustomerAccount.id).where(
                        CustomerAccount.tenant_id == ctx.tenant_id
                    )
                )
            )

    def tried(name: str, data: bytes) -> UUID:
        with cast.acting(*BOSS) as ctx:
            begun = pages.begin(
                at(ctx),
                kind_code="customers.account",
                upload=pages.Upload(name, data),
                mode=ImportMode.ALL_OR_NOTHING.value,
                sheet="",
                heading_row=1,
                formats=Formats("iso", "point"),
                # a file holds no customer number to know a row by
                choices={"every_row_new": "yes"},
            )
        assert not begun.match, "the form's own words were not matched"
        worker(begun.run_id)
        return begun.run_id

    person = (
        "Person",
        "residential",
        "Walk",
        f"Loaded {mark}",
        "",
        f"walk-person-{mark}@example.com",
    )
    company = (
        "Company",
        "business",
        "",
        "",
        f"Made-up Works {mark}",
        f"walk-works-{mark}@example.com",
    )
    nameless = (
        "Person",
        "residential",
        "Walk",
        "",
        "",
        f"walk-none-{mark}@example.com",
    )
    start = accounts()

    bad = tried("customers-bad.csv", _file(person, nameless))
    with cast.acting(*BOSS) as ctx:
        refused = pages.rejected_rows(at(ctx), bad).body.decode("utf-8-sig")
    assert "Give the name" in refused and f"walk-none-{mark}" in refused, refused
    assert f"walk-person-{mark}" not in refused, "the good row is refused too"
    with pytest.raises(PromotionRefused, match="failed row"), cast.acting(*BOSS) as ctx:
        pages.import_checked(at(ctx), bad)
    assert accounts() == start, "a refused file saved something"

    good = tried("customers.csv", _file(person, company))
    assert accounts() == start, "the trial saved something"
    with cast.acting(*BOSS) as ctx:
        applied = pages.import_checked(at(ctx), good)
    worker(applied)

    made = [one for one in accounts() if one not in start]
    assert len(made) == 2, made
    with cast.acting(*BOSS) as ctx:
        rows = [ctx.db.get(CustomerAccount, one) for one in made]
        assert len({row.account_number for row in rows}) == 2, rows
        for one in made:
            sees(ctx, "customer", one)
