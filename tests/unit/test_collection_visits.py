"""A visit to collect our equipment: drafted once, and again only after one
that was let go has waited the days set. Stand-ins only; no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_work_orders import records
from dotmac_work_orders.lifecycle import Status


def _db(*held: SimpleNamespace) -> SimpleNamespace:
    ids = {
        records._collection_id(TENANT, SERVICE, "TEST-1", n): row
        for n, row in enumerate(held)
    }
    added: list[object] = []
    return SimpleNamespace(
        get=lambda model, key: ids.get(key),
        add=added.append,
        flush=lambda: None,
        added=added,
    )


TENANT, SERVICE = uuid4(), uuid4()


def _visit(status: Status, days_ago: int) -> SimpleNamespace:
    return SimpleNamespace(
        status=status.value,
        canceled_at=datetime.now(UTC) - timedelta(days=days_ago),
        updated_at=datetime.now(UTC),
    )


@pytest.mark.parametrize(
    ("held", "again_days", "drafted"),
    [
        ((), 14, True),
        ((_visit(Status.DRAFT, 30),), 14, False),
        ((_visit(Status.CANCELED, 3),), 14, False),
        ((_visit(Status.CANCELED, 15),), 14, True),
        ((_visit(Status.CANCELED, 15),), 0, False),
    ],
)
def test_a_collection_is_drafted_once_and_again_after_the_days(
    monkeypatch: pytest.MonkeyPatch, held: tuple, again_days: int, drafted: bool
) -> None:
    monkeypatch.setattr(records, "starting", lambda *a: {})
    db = _db(*held)
    records.draft_collection(
        db,
        tenant_id=TENANT,
        service_id=SERVICE,
        device_ref="TEST-1",
        address="",
        again_days=again_days,
    )
    assert bool(db.added) is drafted


def test_a_later_visit_that_brought_it_back_counts() -> None:
    db = _db(_visit(Status.CANCELED, 30), _visit(Status.COMPLETED, 1))
    assert records.collection_done(
        db, tenant_id=TENANT, service_id=SERVICE, device_ref="TEST-1"
    )


def test_a_device_received_back_lets_go_the_draft_nobody_took_up() -> None:
    draft = SimpleNamespace(status=Status.DRAFT.value, title="Collect device te st-1")
    other = SimpleNamespace(status=Status.DRAFT.value, title="Collect device TEST-2")
    db = SimpleNamespace(
        scalars=lambda said: SimpleNamespace(all=lambda: [draft, other]),
        flush=lambda: None,
    )
    assert records.drop_collections(db, tenant_id=TENANT, device_ref="TEST-1") == 1
    assert draft.status == Status.CANCELED.value
