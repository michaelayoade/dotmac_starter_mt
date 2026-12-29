"""The Ticket page on a database: statuses by actions, rights on the page, the
response clock's date, typed text shown as text."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_actions import carry_out
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.ports import install_ticketing_ports, ticketing_ports
from dotmac_ticketing.screens.tickets import CODE
from sqlalchemy.orm import Session

from tests.test_admin_portal_e2e import web_login
from tests.test_ticketing_screens_pg import (  # noqa: F401
    _client,
    _staff,
    _ticket_row,
    _ui,
    subjects,
)
from tests.test_ticketing_screens_support import FakeSubjects, seed_ticket

LIST = "/admin/ticketing/tickets"


def test_typed_text_is_shown_as_text(
    admin_session: Session,
    tenant_a,
    subjects: FakeSubjects,  # noqa: F811
) -> None:
    me = "safe@a.example.com"
    by = _staff(admin_session, tenant_a, me, "admin")
    t = seed_ticket(
        admin_session,
        tenant_a,
        by,
        "<script>alert(1)</script>",
        description="<img src=x onerror=alert(1)>",
    )
    c = _client(tenant_a)
    web_login(c, me)
    for path in (LIST, f"{LIST}/{t.id}"):
        page = c.get(path)
        assert page.status_code == 200, path
        assert "<script>alert(1)" not in page.text
        assert "<img src=x" not in page.text


def test_a_person_without_the_right_has_no_page(
    admin_session: Session,
    tenant_a,
    subjects: FakeSubjects,  # noqa: F811
) -> None:
    by = _staff(admin_session, tenant_a, "owner@a.example.com", "admin")
    t = seed_ticket(admin_session, tenant_a, by, "Kept")
    _staff(admin_session, tenant_a, "nobody@a.example.com", "viewer")
    c = _client(tenant_a)
    web_login(c, "nobody@a.example.com")
    for path in (LIST, f"{LIST}/{t.id}", f"/admin/lists/{CODE}/form/create"):
        assert c.get(path).status_code in (403, 404), path
    assert _ticket_row(admin_session, t.id)[0] == 1


def _as(db: Session, tenant, person, *rights: str) -> ListContext:
    return ListContext(
        db,
        tenant.id,
        db.get(Party, person),
        str(person),
        datetime.now(UTC),
        permissions=frozenset(rights),
        audience="staff",
    )


def test_a_status_moves_by_its_action_and_only_where_the_lifecycle_allows(
    admin_session: Session,
    tenant_a,
    subjects: FakeSubjects,  # noqa: F811
) -> None:
    by = _staff(admin_session, tenant_a, "moves@a.example.com", "agent")
    t = seed_ticket(admin_session, tenant_a, by, "Moving")
    admin_session.commit()
    ctx = _as(admin_session, tenant_a, by, "ticketing.read", "ticketing.work")
    carry_out(ctx, TenantTicket, "resolve", t.id, key=Key("form", "move-1"))
    carry_out(ctx, TenantTicket, "close", t.id, key=Key("form", "move-2"))
    admin_session.commit()
    assert _ticket_row(admin_session, t.id)[2] == "closed"
    with pytest.raises(ActionRefused):
        carry_out(ctx, TenantTicket, "resolve", t.id, key=Key("form", "move-3"))
    admin_session.rollback()
    # the right, however it is said
    with pytest.raises(ForbiddenError):
        carry_out(ctx, TenantTicket, "cancel", t.id, key=Key("form", "move-4"))
    admin_session.rollback()
    assert _ticket_row(admin_session, t.id)[2] == "closed"


def test_the_page_shows_the_response_clocks_date_and_keeps_none_of_its_own(
    admin_session: Session,
    tenant_a,
    subjects: FakeSubjects,  # noqa: F811
) -> None:
    me = "clock@a.example.com"
    by = _staff(admin_session, tenant_a, me, "admin")
    t = seed_ticket(admin_session, tenant_a, by, "Timed")
    admin_session.commit()

    class Clock:
        def can_hold(self, db, scope) -> bool:
            return True

        def due_of(self, db, scope, ticket_ids):
            return {t.id: datetime(2031, 3, 4, 12, 0, tzinfo=UTC)}

        def due_before(self, scope, moment):  # not asked by these pages
            raise NotImplementedError

        def move_due(self, *args) -> None:  # not asked by these pages
            raise NotImplementedError

    held = ticketing_ports()
    install_ticketing_ports(replace(held, due=Clock()))
    try:
        c = _client(tenant_a)
        web_login(c, me)
        page = c.get(f"{LIST}/{t.id}")
        assert page.status_code == 200
        assert "2031" in page.text
    finally:
        install_ticketing_ports(held)


def test_another_organisation_sees_no_ticket(
    admin_session: Session,
    tenant_a,
    tenant_b,
    subjects: FakeSubjects,  # noqa: F811
) -> None:
    by = _staff(admin_session, tenant_a, "mine@a.example.com", "admin")
    t = seed_ticket(admin_session, tenant_a, by, "Only ours")
    admin_session.commit()
    _staff(admin_session, tenant_b, "them@b.example.com", "admin")
    c = _client(tenant_b)
    web_login(c, "them@b.example.com")
    assert c.get(f"{LIST}/{t.id}").status_code == 404
    assert "Only ours" not in c.get(LIST).text
