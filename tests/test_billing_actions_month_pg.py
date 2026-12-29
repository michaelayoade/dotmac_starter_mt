"""Taking money off an invoice, the tax buttons and what a month still has
open. Made-up figures."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_billing import models, month, service
from dotmac_billing.commands import AllocationCommand
from dotmac_billing.money_buttons import (
    _off_asked,
    _off_works,
    _reverse_withheld,
    _reverse_works,
    _take_off,
    _withheld_standing,
    _withhold,
    _withhold_works,
)
from dotmac_kernel import commands as road
from dotmac_kernel.lists import ActionRefused

from tests import test_billing_isolation as billing
from tests import test_billing_withholding_frozen as frozen
from tests.billing_ask_fixtures import _ctx
from tests.money_flows_fixtures import BASE, new_scope, scratch_database, session
from tests.test_billing_command_repeats_pg import (
    NOW,
    _account,
    _allocated,
    _invoice,
    _paid_in,
    money,
)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


@pytest.fixture(autouse=True)
def everyone_may(monkeypatch):
    monkeypatch.setattr(road, "_permitted", lambda *args: True)


def _open_on(db, scope, invoice_id) -> Decimal:
    invoice = db.get(models.BillingDocument, invoice_id)
    return service._document_outstanding(db, scope=scope, document=invoice)


def test_part_of_a_payment_comes_off_an_invoice(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        payment, used = _allocated(db, scope)
        before = _open_on(db, scope, used.document_id)
        values = {"invoice": str(used.document_id), "off": "20.00"}
        shown = _off_works(_ctx(db, scope), str(payment.id), values)
        assert shown.totals[0][1] == Decimal("20")
        assert _open_on(db, scope, used.document_id) == before  # only shown
        _take_off(_ctx(db, scope), payment.id, values)
        assert _open_on(db, scope, used.document_id) == before + Decimal("20")
        rest = {"invoice": str(used.document_id), "off": ""}
        _, _, parts = _off_asked(_ctx(db, scope, "two"), payment.id, rest)
        assert sum(part for _, part in parts) == Decimal("30")


@pytest.mark.parametrize("off", ["0", "-1", "50.01"])
def test_no_more_comes_off_than_is_on_it(scratch, off) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        payment, used = _allocated(db, scope)
        with pytest.raises(ActionRefused):
            _off_asked(
                _ctx(db, scope),
                payment.id,
                {"invoice": str(used.document_id), "off": off},
            )


def test_withheld_tax_is_recorded_once_and_reversed(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        _, invoice_id, _ = frozen._invoice(db, scope, elected=True)
        before = _open_on(db, scope, invoice_id)
        _withhold(_ctx(db, scope), invoice_id, {})
        assert len(_withheld_standing(_ctx(db, scope), invoice_id)) == 1
        assert _open_on(db, scope, invoice_id) < before
        _reverse_withheld(_ctx(db, scope, "two"), invoice_id, {})
        assert _withheld_standing(_ctx(db, scope), invoice_id) == []
        assert _open_on(db, scope, invoice_id) == before
        with pytest.raises(ActionRefused):
            _reverse_works(_ctx(db, scope, "three"), str(invoice_id), {})
        # reversed by mistake: it can be recorded again, with the amounts shown
        shown = _withhold_works(_ctx(db, scope, "four"), str(invoice_id), {})
        assert shown.totals[0][1] > 0
        _withhold(_ctx(db, scope, "four"), invoice_id, {})
        assert len(_withheld_standing(_ctx(db, scope), invoice_id)) == 1
        assert _open_on(db, scope, invoice_id) == before - shown.totals[0][1]
        with pytest.raises(ActionRefused):
            _withhold_works(_ctx(db, scope, "five"), str(invoice_id), {})


def test_one_payment_used_twice_comes_off_newest_first(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        payment, used = _allocated(db, scope)
        service.allocate_settlement(
            db,
            scope=scope,
            command=AllocationCommand(
                payment.id,
                used.document_id,
                money("30.00"),
                NOW,
                str(uuid4()),
            ),
        )
        values = {"invoice": str(used.document_id), "off": "40.00"}
        _, _, parts = _off_asked(_ctx(db, scope), payment.id, values)
        assert [part for _, part in parts] == [Decimal("30"), Decimal("10")]
        before = _open_on(db, scope, used.document_id)
        _take_off(_ctx(db, scope), payment.id, values)
        assert _open_on(db, scope, used.document_id) == before + Decimal("40")


def _item(code):
    return next(p.target for p in month.MONTH_ITEMS if p.code == code)


def test_unused_money_beside_an_unpaid_invoice_is_named(scratch) -> None:
    scope = new_scope(scratch)
    today = datetime.now(UTC).date()
    with session(scratch, scope) as db:
        both, only_owes, only_paid = (_account(db, scope) for _ in range(3))
        _invoice(db, scope, both)
        _paid_in(db, scope, both)
        _invoice(db, scope, only_owes)
        _paid_in(db, scope, only_paid)
        found = _item("billing_unused_money").open_in(
            db, scope.tenant_id, today - timedelta(days=30), today
        )
        assert [(kind, UUID(rid)) for _, kind, rid in found] == [
            ("billing.billing_account", both.id)
        ]
        # a month that ended before any of it holds nothing open
        long_ago = BASE.date() - timedelta(days=400)
        item = _item("billing_unused_money")
        assert item.open_in(db, scope.tenant_id, long_ago, long_ago) == []


def test_a_draft_is_open_until_it_is_issued(scratch) -> None:
    scope = new_scope(scratch)
    today = datetime.now(UTC).date()
    with session(scratch, scope) as db:
        account = _account(db, scope)
        obligation = service.accept_rated_obligation(
            db,
            scope=scope,
            command=billing._obligation_command(
                account.id, scope=scope, source_fact_id=str(uuid4())
            ),
            accepted_source_kinds=frozenset({"recurring_charge_occurrence"}),
        )
        draft = service.create_draft_document(
            db, scope=scope, command=billing._draft_command(obligation.id)
        )
        item = _item("billing_drafts")
        found = item.open_in(db, scope.tenant_id, today, today)
        assert [rid for _, _, rid in found] == [str(draft.id)]
        before = today - timedelta(days=400)
        assert item.open_in(db, scope.tenant_id, before, before) == []
        service.issue_document(
            db,
            scope=scope,
            command=billing._issue_command(draft.id),
            numbering=billing.NUMBERING,
        )
        assert item.open_in(db, scope.tenant_id, today, today) == []
