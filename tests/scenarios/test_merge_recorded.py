"""Two records of one person are put together with Customers loaded: what moves
is written the ordinary way, so the record of changes takes it and says so."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from dotmac_customers.contacts import add_contact
from dotmac_customers.contracts import CreateCustomerAccount
from dotmac_customers.models import CustomerContact
from dotmac_customers.service import create_account
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import CHANGED_ACTION
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewPerson, Reach, make_person, merge
from sqlalchemy import select

from tests.scenarios.people import Cast


@pytest.fixture(scope="module")
def cast(shared_world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(shared_world, database)
    try:
        yield made
    finally:
        made.close()


def test_a_merge_moves_a_contact_and_records_it(cast: Cast) -> None:
    run = uuid4().hex[:8]
    with cast.staff("setup", frozenset()) as ctx:
        scope = TenantScope(ctx.tenant_id)
        keep, drop = (
            make_person(
                ctx.db,
                scope=scope,
                can=lambda _right: True,
                actor=ctx.actor.id,
                person=NewPerson(
                    name,
                    run,
                    (Reach("email", f"{name}-{run}@example.com"),),
                    confirmed_new=True,
                ),
            )
            for name in ("kept", "dropped")
        )
        account = create_account(
            ctx.db,
            scope=scope,
            command=CreateCustomerAccount(f"M-{run}", f"Made-up company {run}"),
        )
        contact = add_contact(
            ctx.db,
            scope=scope,
            can=lambda _right: True,
            actor=ctx.actor.id,
            account_id=account.id,
            person=drop,
        ).id
    with cast.staff("setup", frozenset()) as ctx:
        merge(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=lambda _right: True,
            actor=ctx.actor.id,
            keep_id=keep,
            drop_id=drop,
            reason="One person kept twice",
        )
    with cast.staff("setup", frozenset()) as ctx:
        assert ctx.db.get(CustomerContact, contact).party_id == keep
        lines = ctx.db.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.entity_id == str(contact),
                AuditEvent.action == CHANGED_ACTION,
            )
        ).all()
        assert lines, "the move has no line in the record of changes"
