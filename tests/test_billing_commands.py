"""Billing's commands as declared: the manifest, the root and what each books.

Not run yet. Their behaviour against PostgreSQL is not covered here."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from dotmac_billing import models, money_commands, posting_store, service
from dotmac_billing.manifest import COMMANDS, module
from dotmac_billing.money_commands import BillingPorts, billing_commands, entry_of
from dotmac_kernel import display
from dotmac_kernel.booking import Entry, Line
from dotmac_kernel.commands import root_problems


def test_every_declared_command_is_built_and_no_other() -> None:
    assert set(billing_commands(BillingPorts())) == set(COMMANDS)


def test_whoever_writes_what_a_rooted_command_writes_names_the_same_root() -> None:
    assert root_problems(billing_commands(BillingPorts()).values()) == []


def test_reversing_a_refund_is_a_right_nobody_has() -> None:
    rights = {spec.code: spec.default_roles for spec in module.permissions}
    assert rights["billing.refund.reverse"] == ("billing.refund.reverse",)
    assert billing_commands(BillingPorts())["billing.refund.reverse"].person_only


def test_a_bounce_is_its_own_right_and_gives_nothing_back() -> None:
    rights = {spec.code: spec.default_roles for spec in module.permissions}
    assert rights["billing.payment.bounce"] == ("admin",)
    # nothing runs a plain give back for a person any more
    assert rights["billing.payment.give_back"] == ("billing.payment.give_back",)
    bounce = billing_commands(BillingPorts())["billing.payment.bounce"]
    assert bounce.permission == "billing.payment.bounce" and bounce.person_only


def test_the_account_is_the_first_lock() -> None:
    assert module.lock_order[0] == models.BillingAccount.__tablename__


def test_a_consequence_is_booked_by_role_and_keys() -> None:
    entry = entry_of(
        {
            "currency": "NGN",
            "minor_units": 2,
            "occurred_at": "2026-06-01T09:00:00+00:00",
            "lines": [
                {"role": "receivable", "keys": [], "amount": 10750},
                {"role": "revenue", "keys": [["revenue_class", "x"]], "amount": -10750},
            ],
        },
        date(2026, 6, 1),
    )
    assert entry is not None
    assert [(line.role, str(line.debit), str(line.credit)) for line in entry.lines] == [
        ("receivable", "107.50", "0.00"),
        ("revenue", "0.00", "107.50"),
    ]
    assert entry.lines[1].keys == (("revenue_class", "x"),)


def test_late_on_the_last_day_in_utc_is_the_companys_next_day(monkeypatch) -> None:
    lagos = SimpleNamespace(timezone=ZoneInfo("Africa/Lagos"))
    monkeypatch.setattr(display, "load_display", lambda db, tenant_id: lagos)
    at = datetime(2026, 6, 30, 23, 30, tzinfo=UTC)
    assert display.company_day(None, uuid4(), at) == date(2026, 7, 1)


def test_the_day_is_settled_with_the_command_and_kept(monkeypatch) -> None:
    monkeypatch.setattr(posting_store, "company_day", lambda *a: date(2026, 7, 1))
    at = datetime(2026, 6, 30, 23, 30, tzinfo=UTC)
    given = SimpleNamespace(info={service.DOCUMENT_DATE: date(2026, 6, 15)})
    none = SimpleNamespace(info={})
    assert posting_store.booking_day(given, uuid4(), at) == date(2026, 6, 15)
    assert posting_store.booking_day(none, uuid4(), at) == date(2026, 7, 1)


def test_an_order_sent_later_keeps_the_day_of_its_command() -> None:
    said = {"occurred_at": "2026-06-30T23:30:00+00:00"}
    kept = money_commands._kept_day(None, uuid4(), date(2026, 6, 30), said)
    assert kept == date(2026, 6, 30)


def test_a_foreign_receipt_says_each_invoice_it_pays_off() -> None:
    first, second = uuid4(), uuid4()
    entry = Entry(
        date(2026, 6, 1),
        "USD",
        (
            Line(role="cash", debit=Decimal(30)),
            Line(role="receivable", credit=Decimal(30)),
        ),
    )
    said = money_commands.split_settled(
        entry, {first: Decimal(10), second: Decimal(20)}
    )
    paid = {line.settles[2]: line.credit for line in said.lines if line.settles}
    assert paid == {first: Decimal(10), second: Decimal(20)}
    # parts that are not the whole line say nothing
    assert money_commands.split_settled(entry, {first: Decimal(10)}) == entry
