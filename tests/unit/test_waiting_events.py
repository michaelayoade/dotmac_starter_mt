"""Events nobody listens to (D-1892, D-1893). Written with the code; not yet run."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_kernel import given_up, outbox_event_types
from dotmac_kernel.messaging import relay_process
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    unheard_event_types,
)
from dotmac_kernel.settings_resolver import upsert_by_key
from sqlalchemy import select

_POSTED = "billing.posting.made"
_CANCELLED = "sales.order.cancelled.v1"
_OFF = "stock.moved"
_APP = "work.done"
_CLAIMED = "work.claimed"


@pytest.fixture
def declared(monkeypatch) -> OutboxEventTypeRegistry:
    made = OutboxEventTypeRegistry(
        [
            ("billing", _POSTED),
            ("sales", _CANCELLED),
            ("stock", _OFF),
            ("work", _APP),
            ("work", _CLAIMED),
        ],
        claimed=(_CLAIMED,),
        claimed_prefixes=(("timers", "timers.fired."),),
    )
    monkeypatch.setattr(outbox_event_types, "_active_registry", made)
    return made


def test_what_is_unheard(declared) -> None:
    heard = {_CANCELLED, _OFF, _APP}

    assert unheard_event_types(heard) == {_POSTED}
    for stays in (_CLAIMED, "timers.fired.x", "nobody.declared", "settings.changed"):
        assert stays not in unheard_event_types(frozenset())


def test_without_a_word_list_nothing_is_unheard(monkeypatch) -> None:
    monkeypatch.setattr(outbox_event_types, "_active_registry", None)

    assert unheard_event_types(frozenset()) == frozenset()


def _close(db, tenant_row, monkeypatch) -> int:
    @contextmanager
    def session(_tenant_id):
        yield db

    monkeypatch.setattr(relay_process, "_tenant_ids", lambda _runtime: [tenant_row.id])
    return relay_process.close_unheard(
        SimpleNamespace(tenant_session=session),  # type: ignore[arg-type]
        SimpleNamespace(event_types=(_CANCELLED,)),  # type: ignore[arg-type]
        stop=threading.Event(),
        batch_size=1,
    )


def _wait(db, tenant_row, event_type: str, age: timedelta) -> OutboxEvent:
    row = OutboxEvent(
        tenant_id=tenant_row.id,
        event_type=event_type,
        payload={},
        status="pending",
        available_at=datetime.now(UTC) - age,
    )
    db.add(row)
    db.flush()
    return row


def test_only_what_nobody_will_take_and_has_waited_a_day_is_closed(
    db, tenant_row, declared, monkeypatch
) -> None:
    # the switched-off module and the application are among the installation's
    listeners = {
        _CANCELLED: (("money_flows", False, "money_flows.a"),),
        _OFF: (("switched_off", False, "switched_off.a"),),
        _APP: (("app", False, "app.a"),),
    }
    monkeypatch.setattr(given_up, "_LISTENERS", listeners)
    old = timedelta(days=2)
    closed = [_wait(db, tenant_row, _POSTED, old) for _ in range(2)]
    stays = [
        _wait(db, tenant_row, _POSTED, timedelta(hours=23)),
        *(
            _wait(db, tenant_row, kind, old)
            for kind in (
                _CANCELLED,
                _OFF,
                _APP,
                _CLAIMED,
                "timers.fired.x",
                "nobody.declared",
            )
        ),
    ]

    assert _close(db, tenant_row, monkeypatch) == 2
    db.expire_all()

    assert [(r.status, r.last_error) for r in closed] == [
        ("dead", "closed: nobody listens to this")
    ] * 2
    assert {r.status for r in stays} == {"pending"}
    # kept, and not among the given-up ones
    assert db.scalars(select(OutboxEvent).where(given_up.open_condition())).all() == []


def test_where_no_listener_is_known_nothing_is_closed(
    db, tenant_row, declared, monkeypatch
) -> None:
    monkeypatch.setattr(given_up, "_LISTENERS", {})
    row = _wait(db, tenant_row, _POSTED, timedelta(days=2))

    assert _close(db, tenant_row, monkeypatch) == 0
    assert row.status == "pending"


def test_the_wait_is_the_setting(db, tenant_row, declared, monkeypatch) -> None:
    listeners = {_CANCELLED: (("money_flows", False, "money_flows.a"),)}
    monkeypatch.setattr(given_up, "_LISTENERS", listeners)
    spec = given_up.UNHEARD_WAIT_DAYS
    assert (spec.default, spec.min_value) == (1, 1)
    upsert_by_key(db, spec.domain, spec.key, "3", tenant_id=None)
    row = _wait(db, tenant_row, _POSTED, timedelta(days=2))

    assert _close(db, tenant_row, monkeypatch) == 0
    assert row.status == "pending"
