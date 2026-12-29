"""J47: a contractor's own press, the advance, and finance's side of it. Written
from the rules; not run. The two applications as in the invoice cases.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.audit_record import as_signed_in
from dotmac_kernel.commands import DONE, REPEAT
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import INSTALLER
from dotmac_payables import contractor_portal, invoice_actions, invoice_offers
from dotmac_payables.invoice_records import (
    ContractorInvoice,
    InvoiceStatus,
    InvoiceWhat,
    OfferState,
)
from dotmac_payables.records import SupplierAdvance
from sqlalchemy import select, update

from tests.unit.test_contractor_invoices import (
    _approved_there,
    _arrives,
    _press,
    _said,
    _stood_in,  # noqa: F401
)
from tests.unit.test_contractor_received import (
    _World,
    world,  # noqa: F401
)
from tests.unit.test_payables_supplier_payments import TENANT
from tests.unit.test_visit_billing import DAY, VENDOR

ORDER = uuid.uuid4()
PERSON = uuid.uuid4()


@pytest.fixture
def orders(monkeypatch: pytest.MonkeyPatch) -> None:
    """Buying's part: one approved order of 1,000,000, 600,000 accepted."""
    facts = contractor_portal.OrderFacts(
        number="PO-1",
        supplier=VENDOR,
        currency="NGN",
        project=None,
        status="approved",
        ordered=Decimal(1_000_000),
        accepted=Decimal(600_000),
    )
    monkeypatch.setattr(
        contractor_portal,
        "_ORDERS",
        [
            contractor_portal.Orders(
                facts=lambda *a: facts,
                rows=lambda order: {},
                may_bill=lambda *a: True,
            )
        ],
    )
    monkeypatch.setattr(
        contractor_portal, "resolve_value", lambda db, domain, key, **more: 100
    )


def _on_order(world: _World, number: str, net: int, **more: Any) -> Any:  # noqa: F811
    values = {"purchase_order_id": ORDER, "net": net, **more}
    return _approved_there(world, number, **values)


def test_advances_of_one_order_stay_within_it(world, orders) -> None:  # noqa: F811
    _on_order(world, "A-1", 300_000, what=InvoiceWhat.ADVANCE)
    _on_order(world, "A-0", 900_000, what=InvoiceWhat.ADVANCE, answer="refused")
    second = _on_order(
        world,
        "A-2",
        800_000,
        what=InvoiceWhat.ADVANCE,
        status=InvoiceStatus.DRAFT,
    )
    why = contractor_portal.order_why(world.at_crm(), second, None, approving=False)
    assert why == "It is more than may be paid ahead on this order."
    second.net = Decimal(700_000)
    assert (
        contractor_portal.order_why(world.at_crm(), second, None, approving=False)
        is None
    )


def test_more_than_accepted_needs_a_reason_at_approval(
    world,  # noqa: F811
    orders,
) -> None:
    row = _on_order(world, "I-1", 1_000_000, status=InvoiceStatus.HANDED_IN)
    db = world.at_crm()
    assert contractor_portal.order_why(db, row, None, approving=False) is None
    why = contractor_portal.order_why(db, row, None, approving=True)
    assert why == "It is more than was accepted: say why."
    row.over_reason = "Seen on site"
    assert contractor_portal.order_why(db, row, None, approving=True) is None


def _made(world: _World, key: str = "k1") -> Any:  # noqa: F811
    ctx = SimpleNamespace(
        db=world.at_crm(),
        tenant_id=TENANT,
        audience=INSTALLER,
        actor_id=str(PERSON),
    )
    return contractor_portal.start(
        ctx,
        ORDER,
        InvoiceWhat.ADVANCE,
        SimpleNamespace(value=key),
        {
            "advance_number": "ADV-1",
            "asked_on": DAY.isoformat(),
            "advance_net": "300000.00",
            "advance_for": "Cable",
        },
    )


def test_the_press_makes_one_draft_for_the_orders_contractor(
    world,  # noqa: F811
    orders,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        contractor_portal,
        "may_hand_in",
        stand_in(contractor_portal.may_hand_in, lambda *a: True),
    )
    assert (_made(world).outcome, _made(world).outcome) == (DONE, REPEAT)
    row = world.crm.scalars(select(ContractorInvoice)).one()
    assert (row.supplier, row.what, row.status) == (
        VENDOR,
        InvoiceWhat.ADVANCE,
        InvoiceStatus.DRAFT,
    )
    assert row.from_portal and row.contractor_sees
    with pytest.raises(ConflictError, match="is here already"):
        _made(world, "k2")


def test_switched_off_the_press_is_not_there(
    world,  # noqa: F811
    orders,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        contractor_portal, "resolve_value", lambda db, domain, key, **more: False
    )
    with pytest.raises(ActionRefused):
        _made(world)
    assert world.crm.scalars(select(ContractorInvoice)).all() == []


@pytest.mark.parametrize(
    ("audience", "status", "from_portal"),
    [
        (INSTALLER, InvoiceStatus.HANDED_IN, True),
        (INSTALLER, InvoiceStatus.DRAFT, False),
        (None, InvoiceStatus.DRAFT, True),
    ],
)
def test_who_may_change_what_a_contractor_wrote(
    world,  # noqa: F811
    monkeypatch,
    audience: str | None,
    status: InvoiceStatus,
    from_portal: bool,
) -> None:
    """Theirs while a draft they made; staff send theirs back and type nothing."""
    monkeypatch.setattr(
        contractor_portal,
        "may_hand_in",
        stand_in(contractor_portal.may_hand_in, lambda *a: True),
    )
    row = _approved_there(
        world, status=status, from_portal=from_portal, application=None
    )
    db = world.at_crm()
    as_signed_in(db, SimpleNamespace(id=PERSON, audience=audience))
    row.net = Decimal(999)
    with pytest.raises(ConflictError):
        db.flush()
    db.rollback()


def test_an_advance_is_made_of_an_advance_and_never_billed(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    offer = _arrives(world, [], what="advance", net="300000.00")
    with refused_saying("make an advance of it"):
        _press(world, invoice_offers.draft_bill, offer, account=str(uuid.uuid4()))
    accounts = {
        "paid_from": str(uuid.uuid4()),
        "advance_account": str(uuid.uuid4()),
    }
    _press(world, invoice_offers.make_advance, offer, **accounts)
    advance = world.fin.scalars(select(SupplierAdvance)).one()
    assert (offer.standing, advance.paid, advance.before_tax) == (
        OfferState.ADVANCE,
        Decimal(300000),
        Decimal(300000),
    )
    assert _said(world).state == "made"

    def is_(status: str, **more: Any) -> None:
        world.fin.execute(
            update(SupplierAdvance)
            .where(SupplierAdvance.id == advance.id)
            .values(status=status, **more)
        )
        world.fin.expire_all()
        invoice_offers.answer(world.fin, TENANT)

    is_("paid", withheld=Decimal(15000), paid_on=date(2026, 12, 1))
    said = _said(world)
    assert (said.state, said.paid, said.withheld) == (
        "paid",
        Decimal(285000),
        Decimal(15000),
    )
    with refused_saying("Cancel or reverse advance"):
        _press(world, invoice_offers.undo, offer)
    is_("reversed")
    assert _said(world).state == "waiting"
    _press(world, invoice_offers.undo, offer)
    assert offer.standing == OfferState.WAITING


def test_an_invoice_is_not_made_an_advance(world) -> None:  # noqa: F811
    offer = _arrives(world, [])
    with refused_saying("put it on a bill"):
        _press(
            world,
            invoice_offers.make_advance,
            offer,
            paid_from=str(uuid.uuid4()),
            advance_account=str(uuid.uuid4()),
        )


def _step_row(world: _World, person: Any, **more: Any) -> Any:  # noqa: F811
    row = _on_order(world, "H-1", 100, **more)
    db = world.at_crm()
    as_signed_in(db, person)
    return row


def test_a_draft_they_have_not_handed_in_is_not_approved(
    world,  # noqa: F811
    orders,
) -> None:
    row = _on_order(world, "H-0", 100, status=InvoiceStatus.DRAFT, from_portal=True)
    assert invoice_actions._approvable(SimpleNamespace(actor_id=None), row) == (
        "The contractor hasn't handed it in yet."
    )


def test_the_contractor_reads_why_it_cannot_be_handed_in(
    world,  # noqa: F811
    orders,
    monkeypatch,
) -> None:
    """The button is there; the press says why. Staff are told who presses."""
    monkeypatch.setattr(
        contractor_portal,
        "may_hand_in",
        stand_in(contractor_portal.may_hand_in, lambda *a: True),
    )
    theirs = SimpleNamespace(id=PERSON, audience=INSTALLER)
    row = _step_row(
        world,
        theirs,
        net=2_000_000,
        what=InvoiceWhat.ADVANCE,
        status=InvoiceStatus.DRAFT,
        from_portal=True,
        application=None,
    )
    assert invoice_actions._handable(None, row) is None
    with refused_saying("paid ahead"):
        invoice_actions._hand_in(None, row, None, None)
    as_signed_in(world.at_crm(), SimpleNamespace(id=PERSON, audience=None))
    assert invoice_actions._handable(None, row) == "Only the contractor does this."


def test_a_file_they_add_is_marked_for_their_firm(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    """Added: marked for the contractor's portal. Taken back: nothing is marked."""
    monkeypatch.setattr(
        contractor_portal,
        "may_hand_in",
        stand_in(contractor_portal.may_hand_in, lambda *a: True),
    )
    marked: list[Any] = []
    road = SimpleNamespace(mark=lambda ctx, *said: marked.append(said))
    monkeypatch.setattr(contractor_portal, "record_files_road", lambda: road)
    row = _approved_there(
        world, status=InvoiceStatus.DRAFT, from_portal=True, application=None
    )
    ctx = SimpleNamespace(db=world.at_crm(), tenant_id=TENANT, actor_id=str(PERSON))
    file_id = uuid.uuid4()
    contractor_portal.their_file(ctx, row.id, file_id, True)
    contractor_portal.their_file(ctx, row.id, file_id, False)
    assert marked == [
        ("payables.contractor_invoice", row.id, file_id, frozenset({INSTALLER}))
    ]


def test_what_was_invoiced_leaves_less_to_pay_ahead(
    world,  # noqa: F811
    orders,
) -> None:
    """A1. An advance given back counts what finance says stayed out."""
    _on_order(world, "I-9", 900_000)
    asked = _on_order(
        world,
        "A-9",
        1_000_000,
        what=InvoiceWhat.ADVANCE,
        status=InvoiceStatus.DRAFT,
    )
    why = contractor_portal.order_why(world.at_crm(), asked, None, approving=False)
    assert why == "It is more than may be paid ahead on this order."
    asked.net = Decimal(100_000)
    assert (
        contractor_portal.order_why(world.at_crm(), asked, None, approving=False)
        is None
    )
    # 800,000 paid ahead and given back: nothing of it counts
    _on_order(
        world,
        "A-10",
        800_000,
        what=InvoiceWhat.ADVANCE,
        answer="paid",
        paid=0,
        withheld=0,
    )
    second = _on_order(
        world,
        "A-11",
        1_000_000,
        what=InvoiceWhat.ADVANCE,
        status=InvoiceStatus.DRAFT,
    )
    assert contractor_portal._others(
        world.at_crm(), second, InvoiceWhat.ADVANCE
    ) == Decimal(0)
