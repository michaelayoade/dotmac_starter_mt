"""A customers file carries the address (D-2395): the area is said by its name
on the company's lists, the rules are the screen's, and what the customers list
exports loads again. A name the lists don't have, or have twice, and half an
address refuse their row and save nothing. A file without address columns is
`test_customers_from_a_file`. Written new, not run.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_customers import points
from dotmac_customers.lists import CATALOGUE, LIST_SPEC
from dotmac_customers.models import CustomerAddress
from dotmac_customers.resource import ACCOUNT
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import host, pages, tasks
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ImportMode
from dotmac_imports.kinds import get_kind
from dotmac_imports.values import Formats
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.doctype_resource import send
from dotmac_kernel.list_export import write_csv
from dotmac_kernel.lists import FIELD_ERROR_WORDS, FieldErrors
from dotmac_kernel.person_now import person_now
from dotmac_kernel.places import Place
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, kind
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT

BOSS = ("first administrator", "staff")
_WHO = ("Person or company", "Category", "Company name", "E-mail")
_ADDRESS = ("address_use", "address_area", "address_street", "address_house_number")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E10", part=True)
def test_a_customers_file_carries_the_address(cast: Cast, tmp_path: Path) -> None:
    folder = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: folder):
        _walk(cast)


def _walk(cast: Cast) -> None:
    mark = Held().run[:8]
    me = cast.hired(*BOSS)
    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(cast.engine, cast.organisation)
    )
    ward, twice = f"Made-up Ward {mark}", f"Made-up Twice {mark}"

    with cast.acting(*BOSS) as ctx:

        def place(name: str, level: str, parent: str = "") -> str:
            given = {"name": name, "level": level}
            if parent:
                given["parent"] = parent
            key = f"place:{mark}:{level}:{name}"
            return str(send(ctx, kind("place"), "create", None, given, None, key=key))

        country = place(f"Made-up Land {mark}", "country")
        state = place(f"Made-up State {mark}", "state", country)
        government = place(twice, "local_government", state)
        place(twice, "area", government)
        area = UUID(place(ward, "area", government))
        retired = f"Made-up Old {mark}"
        ctx.db.get(Place, UUID(place(retired, "area", government))).active = False  # type: ignore[union-attr]
        use = sorted(points.by_code(points.ADDRESS_USES_POINT))[0]
        label = points.by_code(points.ADDRESS_USES_POINT)[use].label  # type: ignore[attr-defined]
        use_word = str(getattr(label, "default", label))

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

    def headings() -> tuple[str, ...]:
        said = {f.name: f.heading for f in get_kind("customers.account").fields.fields}
        return (*_WHO, *(said[name] for name in _ADDRESS))

    def tried(name: str, *rows: tuple[str, ...]) -> UUID:
        out = io.StringIO()
        written = csv.writer(out, lineterminator="\n")
        written.writerows([headings(), *rows])
        with cast.acting(*BOSS) as ctx:
            begun = pages.begin(
                at(ctx),
                kind_code="customers.account",
                upload=pages.Upload(name, out.getvalue().encode()),
                mode=ImportMode.ALL_OR_NOTHING.value,
                sheet="",
                heading_row=1,
                formats=Formats("iso", "point"),
                choices={"every_row_new": "yes"},
            )
        assert not begun.match, "the kind's own headings were not matched"
        worker(begun.run_id)
        return begun.run_id

    def company(key: str, *address: str) -> tuple[str, ...]:
        return (
            "Company",
            "business",
            f"Made-up Works {key} {mark}",
            f"walk-{key}-{mark}@example.com",
            *address,
        )

    def addresses() -> list[tuple[str, UUID, str, str | None]]:
        with cast.acting(*BOSS) as ctx:
            return [
                (one.use_code, one.area_id, one.street, one.house_number)
                for one in ctx.db.scalars(
                    select(CustomerAddress)
                    .where(CustomerAddress.tenant_id == ctx.tenant_id)
                    .order_by(CustomerAddress.created_at)
                )
            ]

    def loaded(name: str, row: tuple[str, ...]) -> None:
        good = tried(name, row)
        with cast.acting(*BOSS) as ctx:
            applied = pages.import_checked(at(ctx), good)
        worker(applied)

    start = addresses()

    bad = tried(
        "bad.csv",
        company("unknown", use_word, f"Nowhere {mark}", "Made-up Road", "1"),
        company("twice", use_word, twice, "Made-up Road", "1"),
        company("half", use_word, "", "Made-up Road", "1"),
        company("retired", use_word, retired, "Made-up Road", "1"),
    )
    with cast.acting(*BOSS) as ctx:
        body = pages.rejected_rows(at(ctx), bad).body.decode("utf-8-sig")
    why = {
        row["E-mail"].split("-")[1]: row["Reason"]
        for row in csv.DictReader(io.StringIO(body))
    }
    assert "No area or local government" in why["unknown"], why
    assert "More than one place" in why["twice"], why
    assert "An address has a use, an area and a street" in why["half"], why
    assert "No area or local government" in why["retired"], why
    assert addresses() == start, "a refused file saved something"

    # the area by its name, typed as a person would
    loaded("good.csv", company("first", use_word, ward.upper(), "Made-up Road", "7"))
    first = (use, area, "Made-up Road", "7")
    assert addresses() == [*start, first]

    # what the list exports for this customer is taken in again as it stands
    columns = [c for c in CATALOGUE.columns if c.key in _ADDRESS]
    with cast.acting(*BOSS) as ctx:
        account = ctx.db.scalars(
            select(CustomerAddress.account_id).where(
                CustomerAddress.tenant_id == ctx.tenant_id,
                CustomerAddress.area_id == area,
            )
        ).one()
        row = LIST_SPEC.reader.records(ctx, [str(account)])[str(account)]
    out = write_csv(
        [c.label.default for c in columns], [c.key for c in columns], [row]
    ).decode()
    exported = next(csv.DictReader(io.StringIO(out)))
    assert list(exported) == list(headings()[len(_WHO) :])
    loaded("again.csv", company("again", *exported.values()))
    assert addresses() == [*start, first, first]

    # a customer already known is not given a second address by a file
    known = tried("known.csv", company("first", use_word, ward, "Other Road", "9"))
    with cast.acting(*BOSS) as ctx:
        body = pages.rejected_rows(at(ctx), known).body.decode("utf-8-sig")
    assert "This customer already exists" in body, body
    assert addresses() == [*start, first, first]

    # a replaced area is exported under the name an address can be entered in
    with cast.acting(*BOSS) as ctx:
        later = f"Made-up New {mark}"
        given = {"name": later, "level": "area", "parent": str(government)}
        new = send(ctx, kind("place"), "create", None, given, None, key=f"later:{mark}")
        old = ctx.db.get(Place, area)
        old.replaced_by, old.active = UUID(str(new)), False  # type: ignore[union-attr]
        ctx.db.flush()
        row = LIST_SPEC.reader.records(ctx, [str(account)])[str(account)]
    assert row["address_area"] == later


def test_an_area_is_taken_only_from_who_may_read_places(cast: Cast) -> None:
    mark = Held().run[:8]
    cast.hired(*BOSS)
    ward = f"Made-up Ward {mark}"
    with cast.acting(*BOSS) as ctx:
        parent = ""
        for level in ("country", "state", "local_government", "area"):
            name = ward if level == "area" else f"Made-up {level} {mark}"
            given = {"name": name, "level": level}
            if parent:
                given["parent"] = parent
            key = f"place:{mark}:{level}"
            parent = str(send(ctx, kind("place"), "create", None, given, None, key=key))
        area = parent

    def company(key: str, **address: str) -> dict[str, str]:
        return {
            "kind": "company",
            "customer_category": "business",
            "name": f"Made-up Works {key} {mark}",
            "email": f"walk-{key}-{mark}@example.com",
            **address,
        }

    use = sorted(points.by_code(points.ADDRESS_USES_POINT))[0]
    with cast.staff("desk", FRONT - {Place.__kind__.read}) as ctx:
        for key, said in (("name", ward), ("id", area), ("none", "Nowhere")):
            given = company(
                key, address_use=use, address_area=said, address_street="Made-up Road"
            )
            with pytest.raises(FieldErrors) as refused:
                send(ctx, ACCOUNT, "create", None, given, None, key=f"{mark}:{key}")
            word = refused.value.errors["address_area"].word
            assert word is FIELD_ERROR_WORDS["not_found"], key
        assert send(
            ctx, ACCOUNT, "create", None, company("plain"), None, key=f"{mark}:plain"
        )
