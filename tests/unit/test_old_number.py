"""A journal and an order keep the number they had before (E81). Not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import hand_journals
from dotmac_accounting.contracts import JournalStatus
from dotmac_accounting.models import JournalEntry
from dotmac_imports import recognition
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.needs import file_fields, missing, must
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_procurement import old_orders
from dotmac_procurement.models import PurchaseOrder

from tests.unit.test_accounting_draft_void import NOW, TENANT, _setup
from tests.unit.test_accounting_maintenance import db as _db


@pytest.fixture
def db() -> Iterator:
    yield from _db.__wrapped__()


@pytest.fixture(autouse=True)
def series(monkeypatch) -> None:
    """The numbering module stands in: a new number each time."""
    monkeypatch.setattr(hand_journals, "give_one", lambda *_: f"JV-{uuid4().hex[:8]}")


def _make(db, old: str | None) -> JournalEntry:
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, now=NOW, actor_id=str(uuid4()))
    made = hand_journals.create_hand_journal(
        ctx,
        uuid4(),
        {
            "old_number": old,
            "description": "Made-up",
            "posting_date": date(2026, 8, 19),
        },
    )
    return db.get(JournalEntry, made)


def test_an_old_number_stands_once_until_its_journal_is_ended(db, monkeypatch):
    _setup(db)
    monkeypatch.setattr(
        hand_journals,
        "_functional_currency",
        stand_in(hand_journals._functional_currency, lambda *_: "NGN"),
    )
    first = _make(db, "OLD-1")
    with pytest.raises(Exception, match="old number"):
        _make(db, "OLD-1")
    first.status = JournalStatus.VOID
    db.flush()
    assert _make(db, "OLD-1").old_number == "OLD-1"


def test_a_journal_by_hand_needs_no_old_number(db, monkeypatch):
    _setup(db)
    monkeypatch.setattr(
        hand_journals,
        "_functional_currency",
        stand_in(hand_journals._functional_currency, lambda *_: "NGN"),
    )
    assert _make(db, None).old_number is None
    assert _make(db, "  ").old_number is None


def test_what_a_file_knows_a_record_by() -> None:
    journal = JournalEntry.__kind__
    order = PurchaseOrder.__kind__
    assert recognition.key_of(
        journal, JournalEntry.__table__, frozenset({"old_number"})
    ) == (("old_number", "old_number"),)
    assert [
        field
        for field, _ in recognition.key_of(
            order,
            PurchaseOrder.__table__,
            frozenset({"supplier_party_id", "old_number"}),
        )
    ] == ["supplier_party_id", "old_number"]


def test_a_file_must_give_what_the_kind_says_it_must() -> None:
    assert file_fields(JournalEntry.__kind__) == ("old_number",)
    assert file_fields(PurchaseOrder.__kind__) == ("old_number", "supplier_party_id")


@pytest.mark.parametrize("model", [JournalEntry, PurchaseOrder])
def test_one_made_by_hand_without_an_old_number_lacks_nothing(model) -> None:
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    given = {"old_number": "", "supplier_party_id": None}
    said = missing(ctx, model, None, given=given, standing=True)
    assert not {"old_number", "supplier_party_id"} & {
        name for one in said for name in one.names
    }


def test_a_kind_with_an_action_named_file_means_the_action() -> None:
    declared = SimpleNamespace(
        record_actions=[SimpleNamespace(code="file")],
        must=(must("reference", at="file"),),
    )
    assert file_fields(declared) == ()


@pytest.mark.parametrize("found", [None, uuid4()])
def test_an_order_refuses_an_old_number_its_supplier_has(found) -> None:
    db = SimpleNamespace(get=lambda *_: None, scalar=lambda *_: found)
    ctx = SimpleNamespace(db=db, tenant_id=uuid4())
    given = {"old_number": "PO-7", "supplier_party_id": uuid4()}
    if found is None:
        old_orders.check_old_number(ctx, uuid4(), given)
        return
    with pytest.raises(FieldErrors) as refused:
        old_orders.check_old_number(ctx, uuid4(), given)
    assert set(refused.value.errors) == {"old_number"}
