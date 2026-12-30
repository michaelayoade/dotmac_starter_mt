"""After the last working day a message goes only to a private address the
person confirmed themselves (D-885)."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import channels
from dotmac_template_studio import notice_service, notices


def _held(value: str, by_person: bool = True) -> channels.Held:
    return channels.Held(value, proved=True, by_person=by_person)


@pytest.fixture
def _firm(monkeypatch: pytest.MonkeyPatch) -> None:
    domains = frozenset({"firm.example"})
    monkeypatch.setattr(notices, "company_domains", lambda db, tenant: domains)
    monkeypatch.setattr(
        notices,
        "staff_address",
        lambda db, tenant, party, value: (
            value == "work@else.example" or value.endswith("@firm.example")
        ),
    )


def _goes(value: str, customer: bool, **held: bool) -> bool:
    channel = "email" if "@" in value else "sms"
    one = _held(value, **held)
    return notices._leavers(None, uuid4(), uuid4(), channel, one, customer)


@pytest.mark.usefixtures("_firm")
def test_about_their_work_only_their_own_private_address() -> None:
    assert _goes("me@home.example", False)
    assert not _goes("work@else.example", False)
    assert not _goes("x@firm.example", False)
    assert not _goes("me@home.example", False, by_person=False)


@pytest.mark.usefixtures("_firm")
def test_as_a_customer_the_ordinary_rule_but_never_the_staff_address() -> None:
    assert _goes("typed@home.example", True, by_person=False)
    assert _goes("0800", True, by_person=False)
    assert not _goes("work@else.example", True)
    assert not _goes("x@firm.example", True)


def test_the_message_says_there_is_no_private_address() -> None:
    assert "row.reason = NO_PRIVATE" in inspect.getsource(notice_service)


def test_the_kind_of_message_is_its_declaration() -> None:
    row = SimpleNamespace(for_customer=True)
    bill = SimpleNamespace(audiences=("customer",))
    work = SimpleNamespace(audiences=("employee",))
    assert notice_service._customer_kind(row, bill)
    assert not notice_service._customer_kind(row, work)
