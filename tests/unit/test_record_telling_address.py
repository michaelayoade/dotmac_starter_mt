"""A changed address: nothing leaves unconfirmed, and confirming restarts only
what the change stopped."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import definitions, record_telling, telling_address
from dotmac_kernel.testing.stand_ins import stand_in

WHEN = datetime(2030, 1, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    ("row", "leaves"),
    [
        (None, False),  # no telling to answer for it
        ((None, None), True),  # the address never changed
        ((WHEN, None), False),  # waits for a confirmation
        ((None, WHEN + timedelta(hours=1)), False),  # written before it: failed
        ((None, WHEN - timedelta(hours=1)), True),  # written since
    ],
)
def test_only_a_confirmed_address_is_told(row, leaves) -> None:
    db = SimpleNamespace(execute=lambda _: SimpleNamespace(first=lambda: row))
    delivery = SimpleNamespace(tenant_id=uuid4(), id=uuid4(), created_at=WHEN)
    assert record_telling.may_leave(db, delivery) is leaves


@pytest.mark.parametrize(
    ("stopped_at", "starts"),
    [(WHEN, True), (WHEN - timedelta(days=1), False)],
)
def test_confirming_starts_only_what_the_change_stopped(
    monkeypatch, stopped_at, starts
) -> None:
    started = []
    monkeypatch.setattr(definitions, "_set_stopped", lambda *a: started.append(a))
    tenant = uuid4()
    row = SimpleNamespace(
        tenant_id=tenant, stopped_at=stopped_at, address_changed_at=WHEN
    )
    db = SimpleNamespace(
        get=lambda model, *_, **__: (
            row
            if model is definitions.TenantRecordSubscription
            else SimpleNamespace(display_name="Ada")
        ),
        flush=lambda: None,
    )
    ctx = SimpleNamespace(
        db=db, tenant_id=tenant, now=WHEN, actor=SimpleNamespace(id=uuid4())
    )
    monkeypatch.setattr(record_telling, "not_told_count", lambda *_: 3)
    definitions._confirm_address(ctx, uuid4(), {})
    assert bool(started) is starts
    assert (row.address_changed_at, row.confirmed_by_name) == (None, "Ada")


def test_no_value_that_could_be_a_key_is_shown() -> None:
    said = telling_address.shown(
        "https://old.example.test/hook/abc123def456?key=one&mode=a&gone=1",
        "https://new.example.test/hook/zzz999yyy888?key=two&mode=a&s3cr3tvalue",
    )
    assert said == (
        "https://new.example.test (changed)/hook/hidden (changed)"
        "?key=hidden (changed) & mode=hidden & part 3=hidden (changed)"
        " & gone (removed)"
    )


def test_whoever_keeps_connections_sees_what_waits_and_nobody_else() -> None:
    from dotmac_integration import telling_work
    from dotmac_kernel.waiting import MINE

    run = telling_work.UNCONFIRMED.rows
    assert run(None, MINE, lambda _: False, None) == []


def test_the_holders_are_found_by_the_roles_short_name(monkeypatch) -> None:
    asked: list[str] = []
    raised: list[dict] = []
    monkeypatch.setattr(
        telling_address, "roles_with", lambda db, tenant, right: ("keeper",)
    )
    monkeypatch.setattr(
        telling_address,
        "raise_notice",
        stand_in(telling_address.raise_notice, lambda *a, **k: raised.append(k)),
    )
    holder = uuid4()

    def scalars(statement):
        asked.append(str(statement))
        return SimpleNamespace(all=lambda: [holder])

    telling_address.tell_stopped(
        SimpleNamespace(scalars=scalars),
        uuid4(),
        SimpleNamespace(id=uuid4(), name="Accounts"),
        2,
        WHEN,
    )
    assert "roles.slug IN" in asked[0]
    assert raised[0]["audiences"] == {"staff": [holder]}


def test_an_address_sent_back_as_shown_holds_no_key() -> None:
    shown = telling_address.masked("https://a.example.test/in/9f8e7d?key=one")
    assert shown == "https://a.example.test/in/hidden?key=hidden"
