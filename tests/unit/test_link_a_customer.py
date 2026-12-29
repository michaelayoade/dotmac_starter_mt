"""Say whose a ticket is: with a reason, and the earlier customer sees no more."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing.invoice_page import INVOICE  # noqa: F401  (declares the kind)
from dotmac_kernel.doctype import field_of
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.notice_road import Withdrawn
from dotmac_ticketing import actions
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.screens import commands, ports
from dotmac_ticketing.screens.notices import NEEDS_YOU, OPENED, SOLVED
from dotmac_ticketing.screens.tickets import TICKETS


def _link(monkeypatch, ticket, *, wrote=False, **said):
    seen: dict[str, object] = {}
    monkeypatch.setattr(actions.service, "get_ticket", lambda *a, **k: ticket)
    monkeypatch.setattr(actions, "_not_merged", lambda t: t)
    monkeypatch.setattr(
        actions.conversation, "written_by_requester", lambda *a, **k: wrote
    )
    monkeypatch.setattr(actions.conversation, "keep_from_requester", lambda *a, **k: 2)
    monkeypatch.setattr(
        actions,
        "record_part",
        lambda *a, **k: seen.update(k) or SimpleNamespace(version=2),
    )
    monkeypatch.setattr(
        actions.confirmation,
        "withdraw_confirmation",
        lambda *a, **k: seen.update(withdrawn=True),
    )
    actions.link_customer(
        None,
        scope=None,
        actor=SimpleNamespace(kind="staff"),
        holds=lambda _right: True,
        ticket_id=uuid4(),
        expected_version=1,
        ports=object(),
        **{"customer_id": uuid4(), "reason": "Wrong one", **said},
    )
    return seen


def _ticket(customer):
    return SimpleNamespace(
        customer_id=customer,
        requester_kind="customer" if customer else None,
        requested_by_id=customer,
        service_id=uuid4(),
    )


def test_replacing_a_customer_ends_what_the_earlier_one_could_see(
    monkeypatch,
) -> None:
    new = uuid4()
    seen = _link(monkeypatch, _ticket(uuid4()), customer_id=new, clear=["service_id"])
    assert seen["values"] == {
        "customer_id": new,
        "requested_by_id": new,
        "requester_kind": "customer",
        "service_id": None,
    }
    assert ("comments_made_internal", None, 2) in seen["lines"]
    assert seen["reason"] == "Wrong one" and seen["withdrawn"]


def test_linking_the_first_customer_hides_nothing(monkeypatch) -> None:
    seen = _link(monkeypatch, _ticket(None))
    assert [line[0] for line in seen["lines"]] == ["customer_id"]
    assert "withdrawn" not in seen


def test_without_a_reason_or_where_they_wrote_nothing_moves(monkeypatch) -> None:
    with pytest.raises(BadRequestError):
        _link(monkeypatch, _ticket(uuid4()), reason="  ")
    with pytest.raises(ConflictError):
        _link(monkeypatch, _ticket(uuid4()), wrote=True)


def test_a_ticket_names_invoices_only() -> None:
    assert dict(field_of(TenantTicket.__table__.c.invoice_id).only) == {
        "document_kind": "invoice"
    }
    assert "link_customer" in {a.code for a in TICKETS.kind.declared.spec.actions}


def test_what_was_queued_for_the_earlier_customer_is_taken_back(monkeypatch) -> None:
    asked: list[object] = []
    monkeypatch.setattr(
        commands,
        "withdraw_notices",
        lambda db, tenant, codes, prefix: (
            asked.append(prefix) or Withdrawn(2, ("Your ticket is opened (email)",))
        ),
    )
    db = SimpleNamespace(execute=lambda *_: SimpleNamespace(all=lambda: []))
    ticket = uuid4()
    lines = commands._take_back(SimpleNamespace(db=db, tenant_id=uuid4()), ticket)
    assert asked == [f"ticket:{ticket}:"]
    assert lines == [
        ("messages_withdrawn", None, 2),
        ("messages_already_sent", None, "Your ticket is opened (email)"),
    ]


def test_the_codes_taken_back_are_the_ones_a_customer_is_sent() -> None:
    assert set(ports.customer_messages()) == {
        notice.code for notice in (OPENED, NEEDS_YOU, SOLVED)
    }
