"""The supplier and the staff list: a row that is the same keeps its version, a
changed one gets the next. Written new, not run.

Stand-ins: the source records are written directly, and the jobs are started
here.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date

import pytest
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payables.models import SupplierShare, SupplierTerms
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee, StaffShare
from sqlalchemy import select, update

from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _supplier(db, tenant_id, party_id) -> uuid.UUID:  # type: ignore[no-untyped-def]
    row = SupplierTerms(id=uuid.uuid4(), tenant_id=tenant_id, supplier=party_id)
    db.add(row)
    db.flush()
    return row.id


def _employee(db, tenant_id, party_id) -> uuid.UUID:  # type: ignore[no-untyped-def]
    row = Employee(
        tenant_id=tenant_id,
        party_id=party_id,
        employee_code=f"KV-{uuid.uuid4().hex[:8]}".upper(),
        date_of_joining=date(2026, 1, 5),
        status=EmployeeStatus.ACTIVE,
    )
    db.add(row)
    db.flush()
    return row.id


@pytest.mark.parametrize(
    ("module", "job", "model", "party_type", "source"),
    [
        (
            "payables",
            "supplier_share",
            SupplierShare,
            PartyType.organization,
            _supplier,
        ),
        ("people", "staff_share", StaffShare, PartyType.person, _employee),
    ],
)
def test_the_list_writes_only_what_changed(  # type: ignore[no-untyped-def]
    cast: Cast, module, job, model, party_type, source
) -> None:
    with tenant_session(cast.engine, cast.organisation) as db:
        party = Party(
            tenant_id=cast.organisation,
            party_type=party_type,
            display_name="Made-up name",
        )
        db.add(party)
        db.flush()
        party_id = party.id
        record_id = source(db, cast.organisation, party_id)

    def told() -> tuple[str, int]:
        with tenant_session(cast.engine, cast.organisation) as db:
            row = db.execute(
                select(model.name, model.version).where(model.id == record_id)
            ).one()
        return row[0], row[1]

    cast.run_job(module, job)
    name, version = told()
    assert name == "Made-up name"
    cast.run_job(module, job)
    assert told() == (name, version)
    with tenant_session(cast.engine, cast.organisation) as db:
        db.execute(
            update(Party)
            .where(Party.id == party_id)
            .values(display_name="Another made-up name")
        )
    cast.run_job(module, job)
    assert told() == ("Another made-up name", version + 1)
