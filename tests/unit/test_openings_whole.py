"""An opening answers every question of its button (D-1954).

One case per kind that failed: the button's own ``now=`` is asked through the
kernel's opening rule, which refuses a question left out or one too many. The
list and the page of a kind ask every opening, so one that leaves a question
out fails them as soon as one record is there.
"""

from __future__ import annotations

import gc
import importlib
import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from dotmac_kernel import record_kind


def _ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.tenant_id = uuid.uuid4()
    ctx.actor_id = str(uuid.uuid4())
    ctx.db.get.return_value = None
    ctx.db.scalar.return_value = None
    return ctx


def _action(module: str, code: str) -> Any:
    """The button ``code`` as ``module`` declared it."""
    importlib.import_module(module)
    package = module.partition(".")[0]
    for item in gc.get_objects():
        if (
            isinstance(item, record_kind._Action)
            and item.said.code == code
            and item.said.run.__module__.partition(".")[0] == package
        ):
            return item.said
    raise AssertionError(f"{module} declares no {code}")


def _opened(said: Any, ctx: Any) -> dict[str, str]:
    """What the form opens with, by the kernel's own rule."""
    record = str(uuid.uuid4())
    return dict(record_kind._opening(said.now, said.ask, ctx, record, uuid.UUID))


@pytest.mark.parametrize("found", [False, True])
def test_a_ticket_opens_link_a_customer(
    monkeypatch: pytest.MonkeyPatch, found: bool
) -> None:
    from dotmac_ticketing.screens import commands

    said = _action("dotmac_ticketing.screens.tickets", "link_customer")
    ticket = SimpleNamespace(
        requester_email="a@example.com",
        contact_email=None,
        contact_phone=None,
        customer_id=None,
    )
    monkeypatch.setattr(commands, "_scope", lambda ctx: None)
    monkeypatch.setattr(
        commands.service, "get_ticket", lambda *a, **k: ticket if found else None
    )
    customer = str(uuid.uuid4())
    monkeypatch.setattr(
        commands, "find_customers", lambda *a: [SimpleNamespace(id=customer)]
    )
    assert _opened(said, _ctx()) == {"customer": customer if found else "", "why": ""}


@pytest.mark.parametrize("found", [False, True])
def test_a_conversation_opens_link_to_a_customer(
    monkeypatch: pytest.MonkeyPatch, found: bool
) -> None:
    from dotmac_inbox.screens import commands

    said = _action("dotmac_inbox.screens.conversations", "link_customer")
    customer = uuid.uuid4()
    port = MagicMock()
    port.of_contact.return_value = customer
    monkeypatch.setattr(commands.ports, "customer_port", lambda: port)
    monkeypatch.setattr(commands, "contact_form", lambda channel: "email")
    ctx = _ctx()
    if found:
        ctx.db.get.return_value = SimpleNamespace(
            tenant_id=ctx.tenant_id,
            channel="email",
            contact="a@example.com",
            customer_id=None,
        )
    assert _opened(said, ctx) == {
        "customer": str(customer) if found else "",
        "why": "",
        "add_address": "0",
    }


def test_a_billing_account_opens_its_two_buttons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_billing import money_buttons

    monkeypatch.setattr(money_buttons, "resolve", lambda *a, **k: True)
    account = SimpleNamespace(holder_name="Ada", holder_address=None)
    monkeypatch.setattr(money_buttons, "_row", lambda *a: account)
    assert _opened(money_buttons.GIVE_CUSTOMER, _ctx()) == {
        "customer": "",
        "sees_earlier": "1",
        "why": "",
    }
    # what is stored is in its box: an empty one would wipe it
    assert _opened(money_buttons.CORRECT_HOLDER, _ctx()) == {
        "new_name": "Ada",
        "new_address": "",
        "why": "",
    }


def test_a_service_covers_where_it_is_served_from_and_asks_it_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_services import pages

    said = _action("dotmac_services.pages", "move")
    assert said.now is None
    assert said.covers is not None
    assert [field.name for field in said.ask] == ["new_address", "served_site"]
    asked: list[dict[str, Any]] = []

    def get_service(*a: Any, **k: Any) -> SimpleNamespace:
        asked.append(k)
        return SimpleNamespace(served_from_ref="North")

    monkeypatch.setattr(pages, "get_service", get_service)
    assert said.covers(_ctx(), uuid.uuid4()) == {"served_from": "North"}
    assert asked == [{"lock": False}]


@pytest.mark.parametrize("waiting", [False, True])
def test_a_project_opens_billed_elsewhere(
    monkeypatch: pytest.MonkeyPatch, waiting: bool
) -> None:
    from dotmac_projects import time_billing

    last = SimpleNamespace(worked_on=date(2026, 3, 4))
    monkeypatch.setattr(
        time_billing, "_approved", lambda *a, **k: [last] if waiting else []
    )
    assert _opened(time_billing.CLOSE_TIME, _ctx()) == {
        "billed_as": "",
        "up_to": "2026-03-04" if waiting else "",
    }


def test_a_tax_return_opens_record_the_payment() -> None:
    said = _action("dotmac_tax.manifest", "record_payment")
    opened = _opened(said, _ctx())
    assert set(opened) == {field.name for field in said.ask}
    assert set(opened.values()) == {""}


def test_a_counted_day_opens_correct() -> None:
    said = _action("dotmac_usage.pages", "correct")
    assert _opened(said, _ctx()) == {"now_bytes": "", "bytes": "", "why": ""}


def test_a_usage_credit_opens_approve_and_refuse() -> None:
    module = "dotmac_usage_rating.pages"
    assert _opened(_action(module, "approve"), _ctx()) == {"seen": ""}
    assert _opened(_action(module, "refuse"), _ctx()) == {"seen": "", "why": ""}


def test_an_account_that_is_not_there_opens_the_offer_empty() -> None:
    said = _action("dotmac_banking.manifest", "offer_to_customers")
    assert _opened(said, _ctx()) == dict.fromkeys(
        ("name_read", "bank_read", "code_read", "why"), ""
    )


def test_a_tax_return_opens_empty_where_what_waits_cannot_be_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_kernel.exceptions import ConflictError
    from dotmac_tax import payments

    def refuses(*a: Any) -> None:
        raise ConflictError("Switch Payments on to pay.", code="blocked")

    said = _action("dotmac_tax.manifest", "record_payment")
    ctx = _ctx()
    ctx.db.get.return_value = SimpleNamespace(
        tenant_id=ctx.tenant_id, obligation_id=uuid.uuid4()
    )
    monkeypatch.setattr(payments, "_of_period", lambda *a: ([], []))
    monkeypatch.setattr(payments, "open_amount", lambda *a: 100)
    monkeypatch.setattr(payments, "waiting_tax", refuses)
    opened = _opened(said, ctx)
    assert opened == dict.fromkeys((field.name for field in said.ask), "")


def test_looking_at_a_contract_locks_nothing() -> None:
    from dotmac_commercial_agreements import contracts

    ctx = _ctx()
    ctx.db.scalar.return_value = SimpleNamespace()
    contracts._contract(ctx, uuid.uuid4(), lock=False)
    assert "FOR UPDATE" not in str(ctx.db.scalar.call_args.args[0])
    contracts._contract(ctx, uuid.uuid4())
    assert "FOR UPDATE" in str(ctx.db.scalar.call_args.args[0])
