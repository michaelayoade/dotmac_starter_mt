"""Company contacts and identity rows are read through the records one sees
(D-1397): who keeps suppliers sees a supplier's contact and never a
customer's; the Auditor, who reads both records, keeps both. Written new, not
run."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from dotmac_customers.commands import OpenCompanyAccount, open_customer
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewCompany, NewPerson, make_company, make_person
from dotmac_party.models import CompanyContact, PartyIdentity
from dotmac_payables.records import SupplierTerms

from tests.scenarios.people import Cast, seen


@pytest.fixture(scope="module")
def cast(shared_world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(shared_world, database)
    yield made
    made.close()


@pytest.fixture(scope="module")
def rows(cast: Cast) -> dict[str, UUID]:
    """A supplier and a customer company, each with a contact and identity
    details, set up by somebody else."""
    ids: dict[str, UUID] = {}
    with cast.staff("second setting up", frozenset()) as ctx:
        scope = TenantScope(ctx.tenant_id)
        supplier = make_company(
            ctx.db,
            scope=scope,
            can=lambda _right: True,
            actor=ctx.actor.id,
            company=NewCompany(
                f"Made-up supplier {uuid4().hex[:8]}", confirmed_new=True
            ),
        )
        ctx.db.add(
            SupplierTerms(id=uuid4(), tenant_id=ctx.tenant_id, supplier=supplier)
        )
        customer = open_customer(
            ctx.db,
            scope=scope,
            actor_party_id=ctx.actor.id,
            command=OpenCompanyAccount(
                f"Made-up buyer {uuid4().hex[:8]}", confirmed_new=True
            ),
        ).account.party_id
        for name, company in (("supplier", supplier), ("customer", customer)):
            person = make_person(
                ctx.db,
                scope=scope,
                can=lambda _right: True,
                actor=ctx.actor.id,
                person=NewPerson("Made-up", uuid4().hex[:8], confirmed_new=True),
            )
            contact = CompanyContact(
                tenant_id=ctx.tenant_id,
                company_party_id=company,
                person_party_id=person,
            )
            identity = PartyIdentity(tenant_id=ctx.tenant_id, party_id=company)
            ctx.db.add_all((contact, identity))
            ctx.db.flush()
            ids[f"{name}_contact"] = contact.id
            ids[f"{name}_identity"] = identity.id
    return ids


def _found(ctx: ListContext, rows: dict[str, UUID], code: str, what: str) -> set[str]:
    return {
        name
        for name in ("supplier", "customer")
        if seen(ctx, code, rows[f"{name}_{what}"])
    }


def test_the_payables_clerk_sees_no_customers_contact(
    cast: Cast, rows: dict[str, UUID]
) -> None:
    with cast.acting("clerk", "payables_clerk") as ctx:
        assert _found(ctx, rows, "company_contact", "contact") == {"supplier"}


def test_the_auditor_keeps_what_their_records_show(
    cast: Cast, rows: dict[str, UUID]
) -> None:
    with cast.acting("auditor", "auditor") as ctx:
        assert _found(ctx, rows, "company_contact", "contact") == {
            "supplier",
            "customer",
        }


def test_identity_rows_follow_the_records_seen(
    cast: Cast, rows: dict[str, UUID]
) -> None:
    rights = frozenset({"party.identity.read", "payables.supplier.read"})
    with cast.staff("second reader", rights) as ctx:
        assert _found(ctx, rows, "party_identity", "identity") == {"supplier"}
