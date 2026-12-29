"""A published line or invoice that is sent to another application: the one that
had it is told that record's id and nothing else (T1, T3).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import command_guard, commands
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import as_signed_in
from dotmac_kernel.commands import DONE, Key
from dotmac_kernel.record_actions import carry_out
from dotmac_payables import contractor_invoice, contractor_work
from dotmac_payables.invoice_records import ContractorInvoice, InvoiceStatus
from dotmac_payables.manifest import module
from dotmac_payables.models import (
    ContractorFormerRecipient,
    ContractorInvoiceShare,
    ContractorWorkShare,
)
from dotmac_payables.records import WorkState
from sqlalchemy import select

from tests.unit.test_contractor_invoices import (
    _approved_there,
    _ctx,
    _stood_in,  # noqa: F401
)
from tests.unit.test_contractor_received import (  # noqa: F401
    _says,
    _send,
    _sent,
    _World,
    world,
)
from tests.unit.test_payables_supplier_payments import TENANT


def _reads(db, declaration, application: str) -> tuple[list, list]:
    """``(the rows the application gets, the ids it is told it lost)``."""
    who = SimpleNamespace(application=application, tenant_id=TENANT)
    model = declaration.model
    rows = db.scalars(select(model.id).where(declaration.rows_for(db, who))).all()
    return rows, db.scalars(declaration.left_out(db, who)).all()


def _move(world: _World, application: str) -> None:  # noqa: F811
    row = _sent(world)
    row.application = application
    contractor_work._publish(world.crm, row)
    world.crm.flush()


def test_the_former_recipient_is_told_its_own_old_id_only(
    world,  # noqa: F811
) -> None:
    _send(world)
    line = _sent(world).id
    _move(world, "books")
    declared = contractor_work.DECLARATION

    assert _reads(world.crm, declared, "fin") == ([], [line])
    assert _reads(world.crm, declared, "books") == ([line], [])
    assert _reads(world.crm, declared, "shop") == ([], [])


def test_one_that_comes_back_is_not_left_out(world) -> None:  # noqa: F811
    _send(world)
    line = _sent(world).id
    _move(world, "books")
    _move(world, "fin")
    declared = contractor_work.DECLARATION

    assert _reads(world.crm, declared, "fin") == ([line], [])
    assert _reads(world.crm, declared, "books") == ([], [line])
    kept = world.crm.scalars(select(ContractorFormerRecipient.application)).all()
    assert sorted(kept) == ["books", "fin"]


def test_a_line_sent_again_to_the_same_one_keeps_nothing(
    world,  # noqa: F811
) -> None:
    _send(world)
    _move(world, "fin")

    assert world.crm.scalars(select(ContractorFormerRecipient)).all() == []


def test_the_former_recipients_answer_changes_nothing(world) -> None:  # noqa: F811
    _send(world)
    _move(world, "books")

    _says(world, "released", "")

    line = _sent(world)
    assert (line.state, line.answer) == (WorkState.APPROVED, None)
    shared = world.crm.get_one(ContractorWorkShare, line.id)
    assert shared.application == "books"


def test_an_invoice_sent_to_another_is_told_the_same_way(
    world,  # noqa: F811
) -> None:
    row = _approved_there(world)
    crm = world.at_crm()
    contractor_invoice.publish(crm, row)
    before = crm.get_one(ContractorInvoiceShare, row.id).application
    row.application = now = "books"
    contractor_invoice.publish(crm, row)
    declared = contractor_invoice.DECLARATION

    assert _reads(crm, declared, before) == ([], [row.id])
    assert _reads(crm, declared, now) == ([row.id], [])


# ---------------------------------------- with the kernel's guard on (D-1543)


@pytest.fixture
def guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("_money", "_writers"):
        monkeypatch.setattr(command_guard, name, {})
    command_guard.guard([module])


def _former(db) -> list[str]:
    return db.scalars(select(ContractorFormerRecipient.application)).all()


def _switched(world: _World, application: str) -> None:  # noqa: F811
    switch = contractor_work.switch(world.at_crm(), TENANT)
    assert switch is not None
    switch.application = application
    world.crm.flush()


def test_approved_again_for_another_application_by_the_press_itself(
    world,  # noqa: F811
    guarded,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _approved_there(world, answer="refused")
    crm = world.at_crm()
    contractor_invoice.publish(crm, row)
    AuditEvent.__table__.create(crm.connection())
    ctx = _ctx(world)
    ctx.db, ctx.audience = world.at_crm(), None
    as_signed_in(crm, SimpleNamespace(id=ctx.actor_id, audience=None))
    monkeypatch.setattr(commands, "_signed_in", lambda ctx, key: "user")
    monkeypatch.setattr(commands, "_permitted", lambda ctx, command, actor: True)

    carry_out(ctx, ContractorInvoice, "take_back", row.id, key=Key("form", "a"))
    _switched(world, "books")
    answer = carry_out(ctx, ContractorInvoice, "approve", row.id, key=Key("form", "b"))

    assert (answer.outcome, row.status) == (DONE, InvoiceStatus.APPROVED)
    assert _former(crm) == ["fin"]


def test_a_line_approved_inside_another_modules_press_keeps_the_former(
    world,  # noqa: F811
    guarded,
) -> None:
    visit = _send(world)
    line = _sent(world)
    line.state = WorkState.ENDED
    world.crm.flush()
    _switched(world, "books")
    other = SimpleNamespace(db_schema="mod_field", code="field_service")

    with command_guard._running_command(other, ()):
        contractor_work.approved(world.at_crm(), TENANT, visit)

    assert _sent(world).application == "books"
    assert _former(world.crm) == ["fin"]
