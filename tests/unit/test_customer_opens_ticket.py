"""A customer opens a ticket and reads their own words, never staff's."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from dotmac_ticketing.screens import commands
from dotmac_ticketing.screens.tickets import TICKETS


def _shown(audience: str):
    kind = TICKETS.model.__kind__
    return next(s for s in kind.shown if s.audience == audience)


def test_a_customer_gives_a_subject_their_words_and_a_priority() -> None:
    said = _shown(CUSTOMER)
    assert said.creates == (
        "title",
        "customer_text",
        "priority",
        "category_id",
        "service_id",
        "invoice_id",
    )
    assert said.account == "customer_id"


def test_the_staff_description_is_shown_to_nobody_outside() -> None:
    for audience in (CUSTOMER, RESELLER):
        assert "description" not in _shown(audience).fields
    assert "customer_text" not in _shown(RESELLER).fields
    assert not _shown(RESELLER).creates


@pytest.mark.parametrize("replayed", [False, True])
def test_the_same_form_sent_again_rewrites_nothing(monkeypatch, replayed) -> None:
    ticket = SimpleNamespace(id=uuid4())
    row = SimpleNamespace(customer_text="As first sent")
    monkeypatch.setattr(commands, "_guarded", lambda call: call())
    monkeypatch.setattr(commands, "_scope", lambda ctx: None)
    monkeypatch.setattr(
        commands.views,
        "open_with_subject",
        lambda *a, **k: SimpleNamespace(ticket=ticket, replayed=replayed),
    )
    db = SimpleNamespace(get=lambda *a: row, flush=nullcontext)
    ctx = SimpleNamespace(db=db, actor=SimpleNamespace(id=uuid4()), can=None)
    values = {"customer_id": uuid4(), "title": "No link", "customer_text": "Other"}
    assert commands.customer_opens(ctx, uuid4(), values) == ticket.id
    assert row.customer_text == ("As first sent" if replayed else "Other")


@pytest.mark.parametrize(("given", "sent"), [("", None), ("urgent", "urgent")])
def test_a_priority_left_empty_stays_empty(monkeypatch, given, sent) -> None:
    seen: list[object] = []
    monkeypatch.setattr(commands, "_guarded", lambda call: call())
    monkeypatch.setattr(commands, "_scope", lambda ctx: None)

    def opened(*args, command, **kwargs):
        seen.append(command.priority and command.priority.value)
        return SimpleNamespace(ticket=SimpleNamespace(id=uuid4()), replayed=True)

    monkeypatch.setattr(commands.views, "open_with_subject", opened)
    ctx = SimpleNamespace(db=None, actor=SimpleNamespace(id=uuid4()), can=None)
    values = {"customer_id": uuid4(), "title": "No link", "priority": given}
    commands.customer_opens(ctx, uuid4(), values)
    assert seen == [sent]


@pytest.mark.parametrize(
    ("required", "asked"), [("never", False), ("requesters", True), ("always", True)]
)
def test_a_category_is_asked_of_a_customer_only_where_required(
    monkeypatch, required, asked
) -> None:
    monkeypatch.setattr(commands, "_scope", lambda ctx: None)
    monkeypatch.setattr(
        commands,
        "read_settings",
        lambda *a, **k: SimpleNamespace(category_required=required),
    )
    assert commands.category_asked(SimpleNamespace(db=None)) is asked


def test_a_companys_contacts_with_requests_open_and_follow_tickets() -> None:
    assert _shown(CUSTOMER).needs == "requests"
    assert _shown(CUSTOMER).need_for("create") == "requests"
    assert _shown(RESELLER).needs == ""
