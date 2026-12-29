"""Two people end the last two contact rows of one person at the same moment:
the second waits for the first, then sees that nothing stands, and the access
ends (D-1590). Needs PostgreSQL, as every scenario does: two sessions.

No journey: the two saves are made at Party's and Customers' own functions, past
the pages, to hold the first unsaved. Written new, not run.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_customers import contacts
from dotmac_customers.contacts import add_contact
from dotmac_customers.models import PortalRole
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.manifest import _change_company_contact
from dotmac_procurement.models import VendorPerson
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.test_contractor_let_in import _BUYER, _vendors_person
from tests.scenarios.test_portal_rights_end import (
    _COMPANY_RIGHTS,
    _company,
    _person,
    _right,
    _theirs,
)

_End = Callable[[Session], None]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _theirs_ended(cast: Cast, contact: str) -> _End:
    def end(db: Session) -> None:
        ctx = SimpleNamespace(db=db, tenant_id=cast.organisation)
        _change_company_contact(ctx, UUID(contact), {"active": False})

    return end


def _at_once(cast: Cast, actor: UUID, first_end: _End, second_end: _End) -> None:
    """Send both from two sessions, the second while the first is unsaved."""
    first, second = Session(cast.engine), Session(cast.engine)
    failed: list[Exception] = []

    def signed_in(db: Session) -> None:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(cast.organisation)},
        )
        set_audit_actor(
            db, actor_type="user", actor_id=str(actor), tenant_id=cast.organisation
        )

    def send_second() -> None:
        try:
            signed_in(second)
            second_end(second)
            second.commit()
        except Exception as exc:  # the test reports it
            failed.append(exc)

    try:
        signed_in(first)
        first_end(first)
        worker = threading.Thread(target=send_second)
        worker.start()
        time.sleep(1.0)
        assert worker.is_alive(), "the second did not wait: the race is not real"
        first.commit()
        worker.join(timeout=20)
        assert not worker.is_alive()
    finally:
        first.close()
        second.close()
    assert not failed, failed


def test_a_vendors_place_ends_when_both_rows_end_at_once(cast: Cast) -> None:
    held = Held()
    row = _vendors_person(cast, held, "true")
    with cast.acting(*_BUYER) as ctx:
        place = ctx.db.get(VendorPerson, row)
        actor = ctx.actor.id
        second = make(
            ctx,
            held,
            f"walk:{held.run}:second",
            "second",
            "company_contact",
            given={
                "company_party_id": str(place.supplier_id),
                "existing_person": str(place.person_id),
            },
        )
    _at_once(
        cast,
        actor,
        _theirs_ended(cast, held.ids["contact"]),
        _theirs_ended(cast, second),
    )
    with cast.acting(*_BUYER) as ctx:
        assert ctx.db.get(VendorPerson, row).status == "ended", "nobody ended it"


def test_a_portal_right_ends_when_both_kinds_end_at_once(cast: Cast) -> None:
    held = Held()
    account, company = _company(cast, held, "once")
    person = _person(cast, held, "once")
    theirs = _theirs(cast, held, company, person, "theirs")
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        actor = ctx.actor.id
        own = add_contact(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=actor,
            account_id=account,
            person=person,
        ).id
    right = _right(cast, held, account, person)

    def end_own(db: Session) -> None:
        contacts.set_active(
            db,
            scope=TenantScope(cast.organisation),
            actor=actor,
            contact_id=own,
            active=False,
        )

    _at_once(cast, actor, _theirs_ended(cast, theirs), end_own)
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        assert str(ctx.db.get(PortalRole, right).status) == "ended", "nobody ended it"
