"""Requests and orders: who may move them, and what each step insists on.
Written from the definitions and rules; not run."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.commands import Locked
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_actions import Act
from dotmac_procurement import commitments, documents
from dotmac_procurement.contracts import (
    BudgetAuthorizationFact,
    PurchaseOrderStatus,
)
from dotmac_procurement.models import (
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
    SourcingEvent,
)

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)

_STEPS = {
    PurchaseRequisition: (
        "procurement.purchase_request",
        {
            "submit": (("draft",), "submitted"),
            "authorize_budget": (("submitted",), "budget_verified"),
            "approve": (("submitted", "budget_verified"), "approved"),
            "send_back": (("submitted", "budget_verified"), "draft"),
            "reject": (("submitted", "budget_verified"), "rejected"),
            "cancel": (
                ("draft", "submitted", "budget_verified", "approved", "sourced"),
                "cancelled",
            ),
            "source": (("approved",), "sourced"),
            "reopen": (("sourced",), "approved"),
        },
    ),
    PurchaseOrder: (
        "procurement.purchase_order",
        {
            "submit": (("draft",), "pending_approval"),
            "approve": (("pending_approval",), "approved"),
            "send_back": (("pending_approval",), "draft"),
            "cancel": (("draft", "pending_approval", "approved"), "cancelled"),
            "close": (("received",), "closed"),
        },
    ),
}


@pytest.mark.parametrize("model", _STEPS, ids=lambda m: m.__name__)
def test_each_step_has_its_own_right_and_states(model: type) -> None:
    prefix, expected = _STEPS[model]
    actions = {
        a.code: a
        for a in kind_of(model.__table__).lifecycle.actions  # type: ignore[attr-defined, union-attr]
    }
    assert {c: (a.from_states, a.to) for c, a in actions.items()} == expected
    assert {c: a.right for c, a in actions.items()} == {
        c: f"{prefix}.{c}" for c in expected
    }


def _locked(**rows: list[object]) -> Locked:
    models = {
        "orders": PurchaseOrder,
        "lines": PurchaseOrderLine,
        "asked": PurchaseRequisitionLine,
        "events": SourcingEvent,
    }
    return Locked(
        rows={models[name]: found for name, found in rows.items()},
        actor_id="person",
        tenant_id=uuid4(),
    )


def _line(ordered: str, received: str = "0") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        quantity_ordered=Decimal(ordered),
        quantity_received=Decimal(received),
    )


def test_nothing_above_the_order_comes_in_unless_the_setting_was_read() -> None:
    first, second = _line("2"), _line("1")
    locked = _locked(lines=[first, second])
    wanted = {first.id: Decimal(1), second.id: Decimal(2)}
    assert commitments.why_not_in(locked, wanted)
    # asking changes nothing
    assert first.quantity_received == second.quantity_received == 0


def test_the_allowed_percentage_is_the_most_that_comes_in() -> None:
    line = _line("100")
    locked = _locked(lines=[line])
    with commitments._held(commitments._allowance, Decimal(5)):
        assert commitments.why_not_in(locked, {line.id: Decimal(105)}) is None
        assert commitments.why_not_in(locked, {line.id: Decimal(106)})


def test_no_more_goes_back_than_came_in_and_a_closed_order_stays() -> None:
    line = _line("10", "4")
    order = SimpleNamespace(status=PurchaseOrderStatus.PARTIALLY_RECEIVED)
    locked = _locked(orders=[order], lines=[line])
    assert commitments.why_not_out(locked, {line.id: Decimal(4)}) is None
    assert commitments.why_not_out(locked, {line.id: Decimal(5)})
    order.status = PurchaseOrderStatus.CLOSED
    assert commitments.why_not_out(locked, {line.id: Decimal(1)})


@pytest.mark.parametrize(
    "received,status",
    [
        (("0", "0"), PurchaseOrderStatus.APPROVED),
        (("2", "0"), PurchaseOrderStatus.PARTIALLY_RECEIVED),
        (("2", "1"), PurchaseOrderStatus.RECEIVED),
    ],
)
def test_the_order_s_status_follows_its_lines(
    received: tuple[str, str], status: PurchaseOrderStatus
) -> None:
    lines = [_line("2", received[0]), _line("1", received[1])]
    assert commitments.received_status(lines) == status


def _request(content: str | None = "a" * 64) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        content_sha256=content,
        total_estimated_amount=Decimal("1000"),
        currency_code="NGN",
    )


def _fact(
    request: SimpleNamespace, content: str, amount: str
) -> BudgetAuthorizationFact:
    return BudgetAuthorizationFact(
        authorization_ref="budget:1",
        subject_id=request.id,
        content_sha256=content,
        authorized_amount=Money.of(amount, currency("NGN")),
        authorized_at=NOW,
    )


def test_budget_is_authorised_only_with_a_fact_for_this_content_and_amount() -> None:
    request = _request()
    locked = _locked()
    assert commitments._budget_judge(locked, request)  # no fact at all
    for content, amount, refused in (
        ("a" * 64, "1000", False),
        ("b" * 64, "1000", True),
        ("a" * 64, "999", True),
    ):
        fact = _fact(request, content, amount)
        with commitments._held(commitments._budget, fact):
            assert bool(commitments._budget_judge(locked, request)) is refused


@pytest.mark.parametrize(
    "events,orders,refused",
    [
        (["published"], [], True),
        ([], ["draft"], True),
        ([], ["pending_approval"], True),
        ([], ["approved"], True),
        ([], ["received", "partially_received"], True),
        # all received or closed: what was left off can be ended
        ([], ["received"], False),
        ([], ["closed", "cancelled"], False),
        (["cancelled"], ["cancelled"], False),
    ],
)
def test_a_request_in_use_is_not_cancelled(
    events: list[str], orders: list[str], refused: bool
) -> None:
    locked = _locked(
        events=[SimpleNamespace(status=s) for s in events],
        orders=[SimpleNamespace(status=s) for s in orders],
    )
    assert bool(commitments._request_in_use(locked, _request())) is refused


def test_only_its_own_sourcing_event_moves_a_request() -> None:
    request = _request()
    event = SimpleNamespace(id=uuid4(), source_requisition_id=request.id)
    locked = _locked(events=[event])
    assert commitments._from_sourcing(locked, request)
    with commitments._held(commitments._event, uuid4()):
        assert commitments._from_sourcing(locked, request)
    with commitments._held(commitments._event, event.id):
        assert commitments._from_sourcing(locked, request) is None


def test_sending_back_asks_budget_and_approval_again() -> None:
    request = _request()
    request.approval_decision_ref = "run:1"
    request.budget_authorization_ref = "budget:1"
    request.budget_authorized_at = NOW
    added = commitments._send_request_back(
        _locked(), request, Act(request.id, "wrong quantity"), NOW
    )
    assert request.approval_decision_ref is None
    assert request.budget_authorization_ref is None
    assert request.budget_authorized_at is None
    assert "wrong quantity" in added[0].details_json


def test_evidence_is_numbered_after_what_is_held() -> None:
    one = uuid4()
    held = [SimpleNamespace(aggregate_id=one, sequence=4)]
    row = documents.next_evidence(
        held,
        aggregate_id=one,
        tenant_id=uuid4(),
        aggregate_kind="purchase_order",
        event_type="procurement.purchase_order_closed.v1",
        occurred_at=NOW,
        details={},
    )
    assert row.sequence == 5


@pytest.mark.parametrize("granted", [False, True])
def test_an_approval_moves_only_when_the_exact_content_is_covered(
    monkeypatch: pytest.MonkeyPatch, granted: bool
) -> None:
    asked: list[tuple[str, str]] = []
    ran: list[object] = []
    row = SimpleNamespace(
        status=PurchaseOrderStatus.PENDING_APPROVAL,
        approval_decision_ref="run:1",
        content_sha256="c" * 64,
    )

    class Approval:
        def approved(self, ctx, subject, record_id, run, content, key):
            asked.append((run, content))
            return granted

    class Saved:
        def __enter__(self) -> None:
            return None

        def __exit__(self, *said: object) -> None:
            return None

    monkeypatch.setattr(commitments.ports, "approval", Approval)
    monkeypatch.setattr(commitments, "_record", lambda *said: row)
    monkeypatch.setattr(commitments, "conflict_savepoint", lambda db: Saved())
    monkeypatch.setattr(commitments, "run_command", lambda *said: ran.append(said))
    run = commitments._deciding(
        PurchaseOrder, "purchase_order", object(), ("pending_approval",)
    )
    run(SimpleNamespace(db=None), uuid4(), key=SimpleNamespace(value="k"))
    assert asked == [("run:1", "sha256:" + "c" * 64)]
    assert bool(ran) is granted


def test_a_press_records_the_budget_for_what_was_sent() -> None:
    request = _request()
    request.tenant_id = uuid4()
    with commitments._held(commitments._press, "form:one"):
        assert commitments._budget_judge(_locked(), request) is None
        added = commitments._authorize(_locked(), request, Act(request.id), NOW)
    assert request.budget_authorization_ref == "press:form:one"
    assert request.budget_authorized_at == NOW
    assert added[0].actor_ref == "person"
    assert "a" * 64 in added[0].details_json


@pytest.mark.parametrize(
    "asked,sender,refused",
    [(True, "person", True), (True, "another", False), (False, "person", False)],
)
def test_nobody_authorises_their_own_where_a_second_person_is_asked(
    monkeypatch: pytest.MonkeyPatch, asked: bool, sender: str, refused: bool
) -> None:
    monkeypatch.setattr(commitments.ports, "second_person", lambda *_: asked)
    ctx = SimpleNamespace(
        tenant_id=uuid4(),
        actor_id="person",
        db=SimpleNamespace(scalar=lambda _query: sender),
    )
    assert bool(commitments._own_budget(ctx, uuid4())) is refused  # type: ignore[arg-type]


def test_no_person_is_shown_the_steps_of_the_sourcing_event() -> None:
    for code in ("source", "reopen"):
        assert commitments.REQUISITION_ACTIONS[code].ground_only


@pytest.mark.parametrize(
    "events,orders,refused",
    [
        (["draft"], [], True),
        (["published"], [], True),
        (["closed"], [], True),
        (["evaluated"], [], True),
        (["awarded"], ["draft"], True),
        (["awarded"], ["partially_received"], True),
        # the award is made and nothing still comes: the rest can be ended
        (["awarded"], ["received"], False),
        (["awarded"], ["cancelled"], False),
        (["cancelled", "awarded"], ["closed"], False),
    ],
)
def test_what_is_left_over_after_quotes_can_be_ended(
    events: list[str], orders: list[str], refused: bool
) -> None:
    locked = _locked(
        events=[SimpleNamespace(status=s) for s in events],
        orders=[SimpleNamespace(status=s) for s in orders],
    )
    assert bool(commitments._request_in_use(locked, _request())) is refused
