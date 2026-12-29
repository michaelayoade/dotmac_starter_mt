"""The last calls the type check could not follow, and three presses. Not run."""

from __future__ import annotations

import gc
import inspect
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_campaigns import service as campaigns
from dotmac_kernel import contributions, record_kind, source_applications
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.booking import OrderKeeper
from dotmac_kernel.database_errors import clean_database_error
from dotmac_kernel.messaging.worker import _takes_waiting
from dotmac_kernel.testing.audit_words import unnamed_audit_actions
from dotmac_money_flows import funded_charge
from dotmac_network_control import definitions as sending
from dotmac_network_control.manifest import module as network_control
from dotmac_portal import web as portal
from dotmac_sales import billed
from dotmac_sales import definitions as sales


def _press(code: str) -> Any:
    """The action as the sales order's page holds it."""
    return next(
        one
        for one in gc.get_objects()
        if type(one) is record_kind._Action
        and one.said.code == code
        and one.said.run.__module__ == sales.__name__
    )


@pytest.fixture
def _declared(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit writer is the real one; only who this application is, is said."""
    monkeypatch.setattr(source_applications, "_active_registry", None)
    monkeypatch.setattr(source_applications, "_host_application", "made_up")


@pytest.mark.parametrize(
    ("was", "now", "how"),
    [
        (Decimal("750.00"), Decimal("0.00"), ""),
        (Decimal("0.00"), Decimal("750.00"), "by phone"),
    ],
)
def test_agreeing_the_new_total_saves_through_the_action(
    monkeypatch: pytest.MonkeyPatch,
    _declared: None,
    was: Decimal,
    now: Decimal,
    how: str,
) -> None:
    """D-1869, pressed as the page presses it, against what Sales declares."""
    install_audit_actions(AuditActionRegistry.from_manifests([billed.module]))
    price = Decimal("10000.00")
    lines = [
        SimpleNamespace(id=uuid4(), amount=price + was, tax_amount=was)
        for _ in range(2)
    ]
    invoiced, open_line = lines
    order = SimpleNamespace(
        id=uuid4(),
        status="confirmed",
        currency="NGN",
        customer_ref=uuid4(),
        tax_total=was * 2,
        total=(price + was) * 2,
        tax_waits="raised",
    )
    monkeypatch.setattr(billed, "_chargeable", lambda *a: lines)
    monkeypatch.setattr(billed, "_charge_key", lambda line: str(line.id))
    monkeypatch.setattr(
        billed,
        "charge_state",
        lambda _db, _tenant, key: (
            SimpleNamespace(invoice_id=uuid4()) if key == str(invoiced.id) else None
        ),
    )
    monkeypatch.setattr(billed, "_tax_of", lambda *a: now)
    told: list[Any] = []
    monkeypatch.setattr(sales, "TOTAL_CHANGED", [lambda *a: told.append(a[-1])])
    monkeypatch.setattr(sales, "company_day", lambda *a: None)
    added: list[Any] = []
    db = SimpleNamespace(
        scalar=lambda _q: order, add=added.append, flush=lambda: None, info={}
    )
    who = uuid4()
    ctx: Any = SimpleNamespace(
        db=db, tenant_id=uuid4(), now=None, actor=SimpleNamespace(id=who)
    )

    _press("agree_tax").run(ctx, str(order.id), {"why": "rate", "agreed_how": how}, "")

    assert (invoiced.tax_amount, invoiced.amount) == (was, price + was)
    assert (open_line.tax_amount, open_line.amount) == (now, price + now)
    assert (order.tax_total, order.total) == (was + now, price * 2 + was + now)
    assert order.tax_waits is None and told == [order]
    (line,) = added
    assert line.action == "sales.order.agree_tax"
    assert (line.actor_type, line.actor_id) == ("user", str(who))
    assert line.entity_id == str(order.id)
    assert line.details["why"] == "rate"
    assert line.details.get("agreed_how", "") == how
    assert line.details["old"] == {
        "vat": str(was * 2),
        "total": str(price * 2 + was * 2),
    }
    assert line.details["new"] == {
        "vat": str(order.tax_total),
        "total": str(order.total),
    }
    assert "sales: sales.order.agree_tax" not in unnamed_audit_actions([billed.module])


def test_the_coverage_button_shows_only_where_coverage_holds() -> None:
    """D-1844."""
    applies = _press("deliver_anyway").said.spec["applies_to"]
    held = {"status": "confirmed", "to_pay": "A person: coverage not known"}
    assert applies(held)
    assert not applies({"status": "confirmed", "to_pay": ""})
    assert not applies({**held, "status": "waiting_payment"})


def test_the_reason_that_a_server_is_gone_is_kept(
    monkeypatch: pytest.MonkeyPatch, _declared: None
) -> None:
    install_audit_actions(AuditActionRegistry.from_manifests([network_control]))
    monkeypatch.setattr(sending.desired, "server_gone", lambda *a: 1)
    monkeypatch.setattr(sending, "_connection_of", lambda *a: "old")
    monkeypatch.setattr(sending, "carrier", lambda: None)
    added: list[Any] = []
    db = SimpleNamespace(add=added.append, flush=lambda: None, info={})
    who = str(uuid4())
    ctx: Any = SimpleNamespace(db=db, tenant_id=uuid4(), actor_id=who)

    sending._server_gone(ctx, uuid4(), {"why": "burnt"})

    (line,) = added
    assert line.action == "network_control.sending.server_gone"
    assert (line.actor_id, line.details["why"]) == (who, "burnt")
    assert not any(
        "server_gone" in one for one in unnamed_audit_actions([network_control])
    )


def test_a_refusal_says_a_status_set_in_the_same_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = SimpleNamespace(status="sending")
    monkeypatch.setattr(campaigns, "_campaign", lambda *a, **k: held)
    with pytest.raises(campaigns.RefusedTransition, match="is sending"):
        campaigns.schedule_dated(
            None,  # type: ignore[arg-type]
            tenant_id=uuid4(),
            campaign_id=uuid4(),
            recorded_at=None,  # type: ignore[arg-type]
        )


def test_data_whose_reader_can_not_say_gives_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = SimpleNamespace(code="made.up", reader=object())
    monkeypatch.setattr(contributions, "_datasets", (data,))
    ctx: Any = SimpleNamespace(
        actor=SimpleNamespace(id=uuid4()),
        can=lambda _r: True,
        db=None,
        audience="staff",
    )
    assert contributions.read_data(ctx, "made.up", ("code",)) == ()
    item: Any = SimpleNamespace(data=data)
    assert not portal._may_read(item, None)  # type: ignore[arg-type]
    data.reader = SimpleNamespace(may_read=lambda _viewer: True)
    assert portal._may_read(item, None)  # type: ignore[arg-type]


def test_without_the_bare_price_a_stopped_service_stays_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = uuid4()
    row = SimpleNamespace(billing_account_id=account, charge_ref="one")
    monkeypatch.setattr(funded_charge, "_service_rows", lambda *a: [row])
    ctx: Any = SimpleNamespace(
        db=None,
        scope=None,
        tenant_id=uuid4(),
        ports=SimpleNamespace(charges=object()),
    )
    assert funded_charge._bare_covered(ctx, "service", account, None) is False  # type: ignore[arg-type]


def test_the_keeper_of_kept_orders_takes_a_posting_day() -> None:
    assert "posting_day" in inspect.signature(OrderKeeper.book).parameters


def test_a_server_error_without_its_parts_is_cut_to_class_and_state() -> None:
    error = RuntimeError("Key (phone)=(12345) already exists")
    error.sqlstate = "23505"  # type: ignore[attr-defined]
    assert str(clean_database_error(error)) == "database error 23505"


def test_only_a_transport_that_takes_held_events_is_given_them() -> None:
    plain = SimpleNamespace(deliver=lambda event, tenant_db: None)
    holding = SimpleNamespace(deliver=lambda event, tenant_db, waiting=None: None)
    passing = SimpleNamespace(deliver=lambda event, tenant_db, **held: None)
    assert not _takes_waiting(plain)
    assert _takes_waiting(holding) and _takes_waiting(passing)
