"""A ticket session that already holds the row is not fooled by a concurrent move.

``get_ticket`` re-reads with ``populate_existing`` and the update is a
compare-and-set on the version, so the second mover is refused. Needs
``TEST_DATABASE_URL`` (skipped without it).
"""

from __future__ import annotations

import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import actions
from dotmac_ticketing.contracts import StaleTicketVersion, TicketActor
from dotmac_ticketing.lifecycle import Status
from sqlalchemy.orm import Session

from tests.test_ticketing_screens_pg import _staff, _ui, subjects  # noqa: F401
from tests.test_ticketing_screens_support import seed_ticket


@pytest.fixture(autouse=True)
def _ticketing_audit_actions():
    """This test writes ticketing audit rows: declare them whatever earlier tests
    installed, and put the earlier registry back."""
    from dotmac_kernel import audit_actions as aa
    from dotmac_ticketing.manifest import module

    saved = aa._active_registry
    aa.install_audit_actions(aa.AuditActionRegistry.from_manifests([module]))
    yield
    aa._active_registry = saved


def test_a_ticket_already_loaded_does_not_hide_a_concurrent_move(
    admin_session: Session,
    tenant_a,
    subjects,  # noqa: F811
) -> None:
    by = _staff(
        admin_session,
        tenant_a,
        "cc-" + uuid.uuid4().hex[:6] + "@a.example.com",
        "admin",
    )
    ticket = seed_ticket(admin_session, tenant_a, by, "Contended")
    scope = TenantScope(tenant_a.id)
    other = Session(admin_session.get_bind())
    try:
        # this session holds the ticket at version 1
        loaded = admin_session.get(type(ticket), ticket.id)
        assert loaded.version == 1
        actions.move_ticket(
            other,
            scope=scope,
            actor=TicketActor.staff(by),
            holds=lambda c: True,
            ticket_id=ticket.id,
            expected_version=1,
            target=Status.RESOLVED,
        )
        other.commit()
        with pytest.raises(StaleTicketVersion):
            actions.move_ticket(
                admin_session,
                scope=scope,
                actor=TicketActor.staff(by),
                holds=lambda c: True,
                ticket_id=ticket.id,
                expected_version=1,
                target=Status.CLOSED,
            )
    finally:
        other.close()
