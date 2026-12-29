"""The statuses `test_every_kind` can't reach by pressing: an approval, a
payment or another module puts a record there.

Where a person presses the step every day the road there is the real one (hand
in, vote, pay). Where only a system or another module's long road sets the
status, it is arranged and the step alone is proven.

A recipe that presses with `_press_as` presses as a member of staff who holds a
starting role of the standard pack, not every right.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from dotmac_approvals import DecisionAction, get_run, registry
from dotmac_expenses import (
    PolicyContext,
    advance_approval,
    approval,
    cards,
    submit_claim_for_approval,
)
from dotmac_expenses.models import CardLine, CashAdvance, ExpenseClaim
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import Resource
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.money import Currency
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.role_pack import place, with_opened
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import (
    _answer_of,
    _version,
    answers,
    arranged,
    press,
    reach,
)
from dotmac_network_control import desired
from dotmac_network_control.models import DeviceAccess, DeviceChange
from dotmac_payroll import pay
from dotmac_payroll.records import Loan
from dotmac_people.models import Employee
from dotmac_people.records import RotaShift, RotaSwap
from dotmac_publishing import page, service
from dotmac_publishing.contracts import DeliveryOutcome, PublicationTimerTrigger
from dotmac_publishing.models import PublicationRelease
from dotmac_staff_workspace.packs import standard_pack

from tests.causes_network_control import sending_opened
from tests.causes_publishing import _channel_says
from tests.loan_structure import takes_instalments
from tests.test_expenses_approval_postgres import Organisation


def _kind(kind_code: str) -> Resource:
    item = samples.resource_of_kind(kind_code)
    assert item is not None, f"no kind {kind_code!r}"
    return item


def _hired(ctx: ListContext, role: str) -> ListContext:
    """Another member of staff, with what their starting role gives."""
    placed = place(standard_pack()).roles
    rights = with_opened(active_permissions(), placed["staff"] | placed[role])
    person = uuid.uuid4()
    return replace(
        ctx,
        actor=SimpleNamespace(id=person),
        actor_id=str(person),
        permissions=frozenset(rights),
    )


def _press_as(
    ctx: ListContext,
    role: str,
    kind_code: str,
    action_code: str,
    record_id: str,
    **given: str,
) -> None:
    """One press of the record's page by somebody of that role; ``given`` is
    what they answer where a made value won't do."""
    item, hired = _kind(kind_code), _hired(ctx, role)
    action = item.kind.declared.spec.action(action_code)
    made = {
        f.name: _answer_of(hired, item, action_code, f)
        for f in action.fields
        if f.required and f.name not in given
    }
    run_action(
        hired,
        item.kind.declared.spec,
        action_code,
        record_id,
        made | given,
        _version(hired, item, record_id),
        key=f"kit:{uuid.uuid4().hex}",
    )


def _decided(
    ctx: ListContext,
    org: Organisation,
    process: str,
    record_id: str,
    run_id: UUID | None,
    vote: DecisionAction,
) -> None:
    """The one approver answers; a process that asks nobody is done already."""
    assert run_id is not None, "nothing was handed in"
    run = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=run_id)
    if run.state.value in ("completed", "rejected"):
        return
    ballot = registry.Ballot(
        tenant_id=ctx.tenant_id,
        subject_id=record_id,
        shown=run.shown,
        actor_id=org.manager,
        vote=vote,
        reason=None if vote == DecisionAction.APPROVE else "Not this",
        on_behalf_of=None,
    )
    registry.decide(ctx.db, ballot=ballot, people=org, code=process)


def _claim(
    ctx: ListContext, record_id: str, vote: DecisionAction = DecisionAction.APPROVE
) -> UUID:
    """Hand the claim in and have it decided; returns its own person."""
    row = ctx.db.get(ExpenseClaim, UUID(record_id))
    assert row is not None
    org = Organisation(row.claimant_party_id, uuid.uuid4())
    submit_claim_for_approval(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        claim_id=row.id,
        context=PolicyContext(),
        actor_party_id=org.claimant,
        actor_reference="person:kit",
        submitted_at=datetime.now(UTC),
        people=org,
    )
    process = approval.CLAIM_PROCESS.code
    _decided(ctx, org, process, record_id, row.approval_run_id, vote)
    return org.claimant


def _claim_approved(ctx: ListContext, record_id: str) -> None:
    _claim(ctx, record_id)


def _claim_rejected(ctx: ListContext, record_id: str) -> None:
    _claim(ctx, record_id, DecisionAction.REJECT)


def _claim_paid(ctx: ListContext, record_id: str) -> None:
    _claim(ctx, record_id)
    press(ctx, "expense_claim", "pay", record_id)


def _advance_approved(ctx: ListContext, record_id: str) -> None:
    row = ctx.db.get(CashAdvance, UUID(record_id))
    assert row is not None
    org = Organisation(row.person_party_id, uuid.uuid4())
    advance_approval.submit(
        ctx.db,
        tenant_id=ctx.tenant_id,
        advance_id=row.id,
        actor=org.claimant,
        people=org,
    )
    process = advance_approval.ADVANCE_PROCESS.code
    vote = DecisionAction.APPROVE
    _decided(ctx, org, process, record_id, row.approval_run_id, vote)


def _advance_paid(ctx: ListContext, record_id: str) -> None:
    _advance_approved(ctx, record_id)
    press(ctx, "cash_advance", "pay_out", record_id)


def _claim_with_advance(ctx: ListContext, record_id: str) -> None:
    """An approved claim whose person has money of theirs out."""
    person = _claim(ctx, record_id)
    given = {"person_party_id": str(person)}
    advance = samples.make_record(ctx, _kind("cash_advance"), given=given)
    _advance_paid(ctx, advance)


def _advance_used(ctx: ListContext, record_id: str) -> None:
    """A paid advance that an approved claim of the same person drew on."""
    _advance_paid(ctx, record_id)
    row = ctx.db.get(CashAdvance, UUID(record_id))
    assert row is not None
    given = {"claimant_party_id": str(row.person_party_id)}
    claim = samples.make_record(ctx, _kind("expense_claim"), given=given)
    _claim(ctx, claim)
    press(ctx, "expense_claim", "use_advance", claim)


def _loan_approved(ctx: ListContext, record_id: str) -> None:
    loan = ctx.db.get(Loan, UUID(record_id))
    assert loan is not None
    takes_instalments(
        ctx.db,
        tenant_id=ctx.tenant_id,
        person=loan.employee_ref,
        first=loan.first_day,
        currency=Currency(loan.currency_code, 2),
    )
    pay.approve_loan(
        ctx.db, tenant_id=ctx.tenant_id, actor=uuid.uuid4(), loan_id=UUID(record_id)
    )


def _loan_paid(ctx: ListContext, record_id: str) -> None:
    _loan_approved(ctx, record_id)
    press(ctx, "staff_loan", "pay_out", record_id)


def _taken_off(ctx: ListContext, record_id: str) -> None:
    """Its service ends: the network takes the device off it."""
    row = ctx.db.get(DeviceAccess, UUID(record_id))
    assert row is not None
    desired.release(
        ctx.db,
        None,
        tenant_id=ctx.tenant_id,
        device_ref=row.device_ref,
        holder="kit:service",
        now=ctx.now,
    )


def _received_back(ctx: ListContext, record_id: str) -> None:
    _taken_off(ctx, record_id)
    _press_as(ctx, "network_operator", "device_access", "received", record_id)


def _change_sent(ctx: ListContext, record_id: str) -> None:
    """Approved by a person; sending to its connection is opened as people do
    it; then the job hands it to the connector, whose answer is made here, as
    for the cause "sent"."""
    _press_as(ctx, "network_manager", "device_change", "approve", record_id)
    connector = SimpleNamespace(send=lambda *a, **k: "kit-op")
    change = ctx.db.get(DeviceChange, UUID(record_id))
    assert change is not None
    access = ctx.db.get(DeviceAccess, change.access_id)
    assert access is not None
    with sending_opened(ctx, access.connection):
        sent = desired.send(
            ctx.db, connector, tenant_id=ctx.tenant_id, change_id=change.id
        )
    assert sent, "the job did not send the approved change"


def _dispatching(ctx: ListContext, record_id: str) -> None:
    """Its time has come: the job hands it to its channels."""
    row = ctx.db.get(PublicationRelease, UUID(record_id))
    assert row is not None
    generation = row.timer_generation or 1
    service.dispatch_due_publication(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        trigger=PublicationTimerTrigger(row.id, row.id, generation, row.requested_for),
        timers=page._ByRow(),
        recorded_at=max(datetime.now(UTC), row.requested_for),
    )


def _not_out(ctx: ListContext, record_id: str) -> None:
    """Handed over, and every channel answers that it failed."""
    _dispatching(ctx, record_id)
    row = ctx.db.get(PublicationRelease, UUID(record_id))
    assert row is not None
    for position in range(len(row.deliveries)):
        _channel_says(ctx, row, position, DeliveryOutcome.FAILED)


def _disputed(ctx: ListContext, record_id: str) -> None:
    _press_as(ctx, "head_of_finance", "card_line", "dispute", record_id)


def _matched_refund(ctx: ListContext, record_id: str) -> None:
    """The statement brings the money of this purchase back, and finance says
    what it is the refund of."""
    bought = ctx.db.get(CardLine, UUID(record_id))
    assert bought is not None
    said = f"{ctx.now.date().isoformat()},{bought.amount},in,kit-{uuid.uuid4().hex}"
    finance = _hired(ctx, "head_of_finance")
    (back,) = cards.import_statement(finance, bought.card_id, f"{said},Kit")
    _press_as(
        ctx,
        "head_of_finance",
        "card_line",
        "refund_of",
        str(back.id),
        purchase=record_id,
    )


def _lent(ctx: ListContext, record_id: str) -> None:
    """A payslip will take the loan back, and HR approves it."""
    loan = ctx.db.get(Loan, UUID(record_id))
    assert loan is not None
    takes_instalments(
        ctx.db,
        tenant_id=ctx.tenant_id,
        person=loan.employee_ref,
        first=loan.first_day,
        currency=Currency(loan.currency_code, 2),
    )
    _press_as(ctx, "hr_manager", "staff_loan", "approve", record_id)


def _paid_out(ctx: ListContext, record_id: str) -> None:
    _lent(ctx, record_id)
    _press_as(ctx, "head_of_finance", "staff_loan", "pay_out", record_id)


def _part_repaid(ctx: ListContext, record_id: str) -> None:
    _paid_out(ctx, record_id)
    _press_as(
        ctx,
        "head_of_finance",
        "staff_loan",
        "repay",
        record_id,
        repaid="0.5",
        repaid_interest="0",
        reference="KIT",
    )


def _written_off(ctx: ListContext, record_id: str) -> None:
    _paid_out(ctx, record_id)
    _press_as(ctx, "head_of_finance", "staff_loan", "write_off", record_id)


def _set(kind_code: str, status: str) -> Callable[[ListContext, str], None]:
    def make(ctx: ListContext, record_id: str) -> None:
        model = _kind(kind_code).model
        with arranged(model):
            row = ctx.db.get(model, UUID(record_id))
            setattr(row, model.__kind__.lifecycle.column, status)
            ctx.db.flush()

    return make


def _ahead(ctx: ListContext, shift_id: UUID) -> None:
    """The kit's made-up shift lies in the past; only one ahead is swapped."""
    with arranged(RotaShift):
        row = ctx.db.get(RotaShift, shift_id)
        if row is None:  # another organisation's: the press does the refusing
            return
        row.starts_at = datetime.now(UTC) + timedelta(days=2)
        row.ends_at = row.starts_at + timedelta(hours=8)
        ctx.db.flush()


def _swap_ahead(ctx: ListContext, record_id: str) -> None:
    swap = ctx.db.get(RotaSwap, UUID(record_id))
    assert swap is not None
    _ahead(ctx, swap.shift_id)


def _colleague(ctx: ListContext, record_id: str) -> dict[str, str]:
    """Another person on the staff to swap with, named by their e-mail."""
    _ahead(ctx, UUID(record_id))
    email = f"{uuid.uuid4().hex}@example.com"
    party = Party(
        tenant_id=ctx.tenant_id,
        party_type="person",
        display_name="Kit Colleague",
        email=email,
    )
    ctx.db.add(party)
    ctx.db.flush()
    ctx.db.add(
        Employee(
            tenant_id=ctx.tenant_id,
            party_id=party.id,
            employee_code=email[:12],
            date_of_joining=datetime.now(UTC).date(),
            status="ACTIVE",
        )
    )
    ctx.db.flush()
    return {"colleague": email}


def _store_request(status: str) -> Callable[[ListContext, str], None]:
    """A request as it stands after being sent: a job (a project is nobody's
    own, any id serves here) and who is asked."""

    def make(ctx: ListContext, record_id: str) -> None:
        model = _kind("store_request").model
        with arranged(model):
            row = ctx.db.get(model, UUID(record_id))
            row.project_id = uuid.uuid4()
            row.application = "made_up_erp"
            row.status = status
            ctx.db.flush()

    return make


def register() -> None:
    for kind, action, make in (
        # pressed every day: the real road
        ("expense_claim", "pay", _claim_approved),
        ("expense_claim", "book", _claim_approved),
        ("expense_claim", "withdraw_approval", _claim_approved),
        ("expense_claim", "reopen", _claim_rejected),
        ("expense_claim", "take_back_payment", _claim_paid),
        ("expense_claim", "use_advance", _claim_with_advance),
        ("cash_advance", "pay_out", _advance_approved),
        ("cash_advance", "repaid", _advance_paid),
        ("cash_advance", "take_back_payment", _advance_paid),
        ("cash_advance", "take_back_use", _advance_used),
        ("staff_loan", "pay_out", _loan_approved),
        ("staff_loan", "write_off", _loan_paid),
        # set by another road: arranged
        ("purchase_order", "close", _set("purchase_order", "received")),
        ("quote_request", "approve", _set("quote_request", "evaluated")),
        ("quote_request", "send_back", _set("quote_request", "evaluated")),
        ("quote_invitation", "start_quote", _set("quote_invitation", "asked")),
        ("change_request", "make_visit", _set("change_request", "APPROVED")),
        ("change_request", "installed_on", _set("change_request", "APPROVED")),
        ("device_access", "received", _set("device_access", "off_service")),
        ("device_access", "cleared", _set("device_access", "to_look_at")),
        ("store_request", "approve", _store_request("waiting")),
        ("store_request", "send_back", _store_request("waiting")),
        ("store_request", "ask_withdraw", _store_request("sent")),
        ("store_request", "finish", _store_request("sent")),
        ("store_request", "refuse", _store_request("sent")),
        ("store_request", "reopen", _store_request("finished")),
        ("store_request", "withdrawn_there", _store_request("withdrawing")),
        ("store_request", "goes_on", _store_request("withdrawing")),
        # a job's step: the road to where it starts
        ("device_access", "handed_back", _taken_off),
        ("device_access", "taken_back", _taken_off),
        ("device_access", "reset_confirmed", _received_back),
        ("device_access", "needs_a_look", _received_back),
        ("device_change", "done", _change_sent),
        ("device_change", "refused", _change_sent),
        ("device_change", "answer_lost", _change_sent),
        ("publication_release", "went_out", _dispatching),
        ("publication_release", "partly", _dispatching),
        ("publication_release", "not_out", _dispatching),
        ("publication_release", "cancelled_there", _dispatching),
        ("publication_release", "was_published", _dispatching),
        ("publication_release", "was_not", _dispatching),
        ("publication_release", "retry", _not_out),
        ("card_line", "dispute_over", _disputed),
        ("card_line", "not_a_refund", _matched_refund),
        ("staff_loan", "withdraw_approval", _lent),
        ("staff_loan", "take_back_pay_out", _paid_out),
        ("staff_loan", "take_back_repayment", _part_repaid),
        ("staff_loan", "take_back_write_off", _written_off),
    ):
        reach(kind, action, make)
    answers("rota_shift", "ask_swap", _colleague)
    reach("rota_swap", "approve", _swap_ahead)


__all__ = ["register"]
