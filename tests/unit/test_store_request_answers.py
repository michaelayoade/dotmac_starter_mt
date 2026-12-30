"""What became of a request to another application's store, there and back:
what is said, what is heard, the step it calls for, and silence (J77, J56, E69;
R5, R6). Written from the rules; not run."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory import (
    store_request_answer_share,
    store_request_answers,
    store_request_follow,
    store_request_steps,
    store_request_taken,
    store_request_waiting,
)
from dotmac_inventory.models import RequestStatus, StoreRequestStatus
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.jobs import JobOutcome  # noqa: F401  the job looks it up here
from dotmac_procurement.contracts import PurchaseOrderStatus
from dotmac_procurement.models import PurchaseOrderLine
from dotmac_procurement.store_buying import StoreBuying


@pytest.mark.parametrize(
    "status,heard,step",
    [
        ("sent", None, None),
        ("sent", "taken", None),
        ("sent", "approved", None),
        ("sent", "part_done", None),
        ("sent", "done", "finish"),
        ("sent", "refused", "refuse"),
        ("sent", "withdrawn", "withdrawn_there"),
        ("finished", "part_done", "reopen"),
        ("finished", "done", None),
        ("draft", "done", None),
        ("withdrawn", "done", None),
        ("refused", "done", None),
        ("withdrawing", None, None),
        ("withdrawing", "taken", None),
        ("withdrawing", "withdrawn", "withdrawn_there"),
        ("withdrawing", "refused", "withdrawn_there"),
        ("withdrawing", "kept", "goes_on"),
        ("withdrawing", "done", "finish"),
    ],
)
def test_the_step_a_heard_answer_calls_for(status, heard, step) -> None:
    assert store_request_follow.step_for(status, heard) == step


def _heard(row, source="erp", state="done", deleted=False):
    db = SimpleNamespace(scalar=lambda _: row, scalars=lambda _: [], flush=lambda: None)
    record = SimpleNamespace(
        tenant_id=uuid4(),
        payload={
            "deleted": deleted,
            "source_application": source,
            "record": {"request": str(uuid4()), "state": state, "lines": []},
        },
    )
    store_request_answers.take_answer(db, record)


@pytest.mark.parametrize(
    "source,state,deleted,taken",
    [
        ("erp", "done", False, True),
        ("another", "done", False, False),
        ("", "done", False, False),
        ("erp", "cancelled", False, False),
        ("erp", "done", True, False),
    ],
)
def test_only_the_application_that_was_asked_is_heard(
    source, state, deleted, taken
) -> None:
    row = SimpleNamespace(id=uuid4(), application="erp", answer_state=None)
    _heard(row, source, state, deleted)
    assert (row.answer_state == "done") is taken


def _received(**held):
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        application="sub",
        other_id="their-id",
        refused_why=held.get("refused_why"),
        made_kind=held.get("made_kind"),
        made_id=held.get("made_id"),
        made_number="PR-1",
        note=None,
        held=False,
        sent={"lines": [{"id": "a", "quantity": "10"}]},
    )


def test_nothing_made_yet_says_nothing_and_a_refusal_says_why() -> None:
    assert store_request_answer_share.standing_of(None, _received()) is None
    said = store_request_answer_share.standing_of(
        None, _received(refused_why="There is no item CAB-1 here.")
    )
    assert said["state"] == "refused" and said["request"] == "their-id"
    assert said["reason"] == "There is no item CAB-1 here."
    assert said["lines"][0]["issued"] == "0"


def test_a_draft_the_buyers_removed_is_refused_and_the_pair_stays(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        store_request_answer_share,
        "partner",
        lambda _: SimpleNamespace(standing=lambda *_: None),
    )
    row = _received(made_kind="buy", made_id=uuid4())
    said = store_request_answer_share.standing_of(None, row)
    assert said["state"] == "refused" and said["reason"] == "It was removed there."
    assert row.made_id is not None


def test_part_of_a_purchase_received_is_part_done(monkeypatch) -> None:
    made = uuid4()
    found = {
        "state": "approved",
        "reason": "",
        "number": "PR-1",
        "expected_on": None,
        "received": {store_request_answer_share.line_id_of(made, "a"): 4},
    }
    monkeypatch.setattr(
        store_request_answer_share,
        "partner",
        lambda _: SimpleNamespace(standing=lambda *_: found),
    )
    said = store_request_answer_share.standing_of(
        None, _received(made_kind="buy", made_id=made)
    )
    assert said["state"] == "part_done"
    assert said["lines"][0]["to_come"] == "6"


@pytest.mark.parametrize("hours,listed", [(2, False), (30, True)])
def test_not_taken_after_a_day_is_shown(monkeypatch, hours, listed) -> None:
    now = datetime(2026, 12, 28, 12, tzinfo=UTC)
    monkeypatch.setattr(store_request_waiting, "resolve", lambda *_, **__: 1)
    row = (uuid4(), "SR-0001", now - timedelta(hours=hours))
    db = SimpleNamespace(execute=lambda _: [row])
    assert bool(store_request_waiting.waiting(db, uuid4(), now)) is listed


def test_the_answer_is_said_in_words_and_every_state_has_some() -> None:
    assert set(store_request_waiting.ANSWERS) == set(store_request_answers.STATES)
    record_id = uuid4()
    found = iter([[], [(record_id, "part_done")]])
    db = SimpleNamespace(execute=lambda _: next(found))
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(store_request_waiting, "resolve", lambda *_, **__: 1)
        said = store_request_waiting.column(
            db, SimpleNamespace(tenant_id=uuid4()), [record_id], None
        )
    assert said == {record_id: "Partly done"}


@pytest.mark.parametrize(
    "state,issued,ordered,said",
    [
        ("taken", "0", False, "taken"),
        ("refused", "0", False, "withdrawn"),
        ("approved", "2", False, "kept"),
        ("approved", "0", True, "kept"),
        ("done", "10", False, "done"),
    ],
)
def test_the_answer_to_a_withdrawal(state, issued, ordered, said) -> None:
    found = {
        "state": state,
        "ordered": ordered,
        "reason": "",
        "lines": [{"issued": issued}],
    }
    row = SimpleNamespace()
    assert store_request_answer_share._asked_back(row, found)["state"] == said


def test_withdrawn_before_anything_was_made_is_withdrawn() -> None:
    row = _received()
    row.sent["withdraw"] = "not needed"
    said = store_request_answer_share.standing_of(None, row)
    assert said["state"] == "withdrawn"


def test_asking_back_keeps_what_was_heard() -> None:
    """D-1727: cleared, a "done" not yet followed was never heard again."""
    row = SimpleNamespace(withdraw_reason=None, answer_state="done")
    store_request_steps._asked_back(
        None, row, SimpleNamespace(reason="Not needed"), None
    )
    assert row.answer_state == "done"
    assert store_request_follow.step_for("withdrawing", "done") == "finish"


def test_each_amount_stays_with_its_line_when_the_draft_is_reordered(
    monkeypatch,
) -> None:
    """The first line was moved to the end and a new one added before it."""
    from dotmac_inventory import requests

    made = SimpleNamespace(id=uuid4(), status="submitted", number="MR-1")
    ids = [store_request_answer_share.line_id_of(made.id, x) for x in ("a", "b")]
    ours = [
        SimpleNamespace(id=ids[1], line=1, quantity=Decimal(5)),
        SimpleNamespace(id=uuid4(), line=2, quantity=Decimal(9)),
        SimpleNamespace(id=ids[0], line=3, quantity=Decimal(10)),
    ]
    given = {ids[0]: Decimal(4)}
    monkeypatch.setattr(
        requests,
        "issued_column",
        lambda _db, _scope, found, _viewer: {
            x: given.get(x, Decimal(0)) for x in found
        },
    )
    monkeypatch.setattr(
        requests,
        "returned_column",
        lambda _db, _scope, found, _viewer: dict.fromkeys(found, Decimal(0)),
    )
    monkeypatch.setattr(store_request_answer_share, "_serials", lambda *_: {})
    db = SimpleNamespace(get=lambda *_: made, scalars=lambda _: ours)
    row = _received(made_kind="material", made_id=made.id)
    row.sent = {"lines": [{"id": "a", "quantity": "10"}, {"id": "b", "quantity": "5"}]}
    said = store_request_answer_share.standing_of(db, row)
    assert [(x["id"], x["issued"], x["to_come"]) for x in said["lines"]] == [
        ("a", "4", "6"),
        ("b", "0", "5"),
    ]


@pytest.mark.parametrize(
    "item,unit,counted",
    [(True, "each", True), (False, "each", False), (True, "box", False)],
)
def test_an_order_line_counts_only_while_it_is_that_line(item, unit, counted) -> None:
    tenant, item_id, line_id = uuid4(), uuid4(), uuid4()
    request = SimpleNamespace(
        tenant_id=tenant, status="approved", requisition_number="PR-1"
    )
    order = SimpleNamespace(
        id=uuid4(), expected_delivery_date=None, status=PurchaseOrderStatus.APPROVED
    )
    asked = SimpleNamespace(id=line_id, line_number=1, item_id=item_id, unit="each")
    ordered = PurchaseOrderLine(
        order_id=order.id,
        line_number=1,
        item_id=item_id if item else uuid4(),
        unit=unit,
        quantity_ordered=Decimal(10),
        quantity_received=Decimal(4),
    )
    found = [[order], [asked], [ordered]]
    db = SimpleNamespace(
        get=lambda *_: request,
        scalars=lambda _: _All(found.pop(0)),
    )
    said = StoreBuying().standing(db, tenant, uuid4())
    assert said["received"] == ({line_id: Decimal(4)} if counted else {})
    assert said["expected"] == ({line_id: Decimal(6)} if counted else {})
    assert said["coming"] is True
    assert said["unordered"] == set()


class _All(list):
    def all(self):
        return list(self)


@pytest.mark.parametrize(
    "expected,coming,unordered,state,to_come,reason",
    [
        (None, False, False, "done", "0", "8 of 10 came."),
        (2, True, False, "part_done", "2", ""),
        # an order's line that is no longer this line still keeps it open
        (None, True, False, "part_done", "0", ""),
        # a part of the request is on no order yet
        (None, False, True, "part_done", "2", ""),
    ],
)
def test_still_to_come_is_what_the_orders_still_expect(
    monkeypatch, expected, coming, unordered, state, to_come, reason
) -> None:
    """Ten asked, the buyer orders eight, all eight come."""
    made = uuid4()
    line = store_request_answer_share.line_id_of(made, "a")
    found = {
        "state": "approved",
        "ordered": True,
        "reason": "",
        "number": "PR-1",
        "expected_on": None,
        "received": {line: Decimal(8)},
        "expected": {} if expected is None else {line: Decimal(expected)},
        "coming": coming,
        "unordered": {line} if unordered else set(),
    }
    monkeypatch.setattr(
        store_request_answer_share,
        "partner",
        lambda _: SimpleNamespace(standing=lambda *_: found),
    )
    said = store_request_answer_share.standing_of(
        None, _received(made_kind="buy", made_id=made)
    )
    assert said["state"] == state and said["lines"][0]["to_come"] == to_come
    assert (said["reason"] or "") == reason


def _held(kind):
    """A copy made after the store was put back: one of ten was heard."""
    row = _received(made_kind=kind, made_id=uuid4())
    row.held, row.note = True, store_request_taken.HELD
    row.sent = {
        "lines": [{"id": "a", "quantity": "10", "issued": "1", "serials": ["S-1"]}]
    }
    return row


def _settled(monkeypatch, kind, status):
    """The person's draft as they left it, for material or for buying."""
    if kind == "material":
        made = SimpleNamespace(id=uuid4(), status=RequestStatus(status), number="MR-1")
        return SimpleNamespace(get=lambda *_: made)
    found = {
        "state": "refused" if status == "cancelled" else "taken",
        "draft": status == "draft",
        "reason": "",
        "number": "PR-1",
        "expected_on": None,
        "received": {},
    }
    monkeypatch.setattr(
        store_request_answer_share,
        "partner",
        lambda _: SimpleNamespace(standing=lambda *_: found),
    )
    return None


@pytest.mark.parametrize("kind", ["material", "buy"])
def test_a_held_copy_says_nothing_until_a_person_settles_it(monkeypatch, kind) -> None:
    db = _settled(monkeypatch, kind, "draft")
    row = _held(kind)
    assert store_request_answer_share.standing_of(db, row) is None
    store_request_taken._take_hold_off(db, row)
    assert row.held


@pytest.mark.parametrize("kind", ["material", "buy"])
def test_cancelled_it_answers_what_the_asker_had_heard(monkeypatch, kind) -> None:
    """ "Already given out"."""
    db = _settled(monkeypatch, kind, "cancelled")
    said = store_request_answer_share.standing_of(db, _held(kind))
    assert said["state"] == "done"
    assert said["reason"] == store_request_answer_share.GIVEN_OUT
    (line,) = said["lines"]
    assert (line["issued"], line["to_come"], line["serials"]) == ("1", "0", ["S-1"])


@pytest.mark.parametrize("kind", ["material", "buy"])
def test_submitted_it_is_an_ordinary_request_again(monkeypatch, kind) -> None:
    """ "Give it again"."""
    db = _settled(monkeypatch, kind, "submitted")
    row = _held(kind)
    store_request_taken._take_hold_off(db, row)
    assert not row.held and row.note is None


def test_a_cancelled_request_with_a_line_left_off_answers_done(monkeypatch) -> None:
    """The buyers took a line off the order and ended the request (D-1754)."""
    made, tenant, item = uuid4(), uuid4(), uuid4()
    lines = [
        SimpleNamespace(
            id=store_request_answer_share.line_id_of(made, their),
            line_number=number,
            item_id=item,
            unit="each",
        )
        for number, their in enumerate(("a", "b"), start=1)
    ]
    request = SimpleNamespace(
        tenant_id=tenant, status="cancelled", requisition_number="PR-1"
    )
    order = SimpleNamespace(
        id=uuid4(), expected_delivery_date=None, status=PurchaseOrderStatus.RECEIVED
    )
    ordered = PurchaseOrderLine(
        order_id=order.id,
        line_number=1,
        item_id=item,
        unit="each",
        quantity_ordered=Decimal(9),
        quantity_received=Decimal(9),
    )
    found = [[order], lines, [ordered]]
    db = SimpleNamespace(get=lambda *_: request, scalars=lambda _: _All(found.pop(0)))
    monkeypatch.setattr(store_request_answer_share, "partner", lambda _: StoreBuying())
    row = _received(made_kind="buy", made_id=made)
    row.tenant_id = tenant
    row.sent = {
        "lines": [
            {"id": "a", "code": "POLE", "quantity": "9"},
            {"id": "b", "code": "STAY", "quantity": "1"},
        ]
    }
    said = store_request_answer_share.standing_of(db, row)
    assert said["state"] == "done" and said["reason"] == "0 of 1 came."
    assert [x["to_come"] for x in said["lines"]] == ["0", "0"]


class _Run:
    """A run context: a job takes ``JobOutcome`` from its class's module."""

    started_at = datetime(2026, 12, 28, tzinfo=UTC)


def test_the_job_that_follows_an_answer_presses_as_staff(monkeypatch) -> None:
    """D-1862: the job builds the real context; only the press is stood in."""
    record_id, tenant, pressed = uuid4(), uuid4(), []
    row = SimpleNamespace(
        tenant_id=tenant,
        status=StoreRequestStatus.SENT,
        answer_state="done",
        answer_reason=None,
    )
    db = SimpleNamespace(scalars=lambda _: [record_id], get=lambda *_, **__: row)
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    monkeypatch.setattr(
        store_request_follow,
        "carry_out",
        lambda ctx, model, step, rid, **_: pressed.append((ctx, step, rid)),
    )

    store_request_follow.job(sessions, SimpleNamespace(tenant_id=tenant), _Run())

    assert [(x.tenant_id, x.audience, step, rid) for x, step, rid in pressed] == [
        (tenant, STAFF, "finish", record_id)
    ]
