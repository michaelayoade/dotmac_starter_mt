"""A request to a store between applications: what goes on the list, what is
refused when it arrives, and what a restore or a changed resend does (J77, J56,
E69; R2, R3, R6, A1, A3). Written from the rules; not run."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory import (
    store_request_answer_share,
    store_request_share,
    store_request_taken,
)
from dotmac_inventory.models import (
    RequestStatus,
    StoreRequestShare,
    StoreRequestSort,
)
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.jobs import JobOutcome  # noqa: F401  the job looks it up here
from dotmac_procurement.documents import requisition_document
from dotmac_procurement.store_buying import StoreBuying


class _Run:
    """A run context: a job takes ``JobOutcome`` from its class's module."""

    started_at = datetime(2026, 12, 28, tzinfo=UTC)


def _line(**held):
    return {
        "id": str(held.get("id", "a")),
        "code": held.get("code", "CAB-1"),
        "words": held.get("words"),
        "unit": held.get("unit", "metre"),
        "quantity": held.get("quantity", "10"),
        "note": None,
        "issued": held.get("issued"),
    }


def _record(answered=None, lines=None, tenant=None):
    return SimpleNamespace(
        tenant_id=tenant or uuid4(),
        installation_id=uuid4(),
        payload={
            "id": "one",
            "source_application": "sub",
            "record": {
                "number": "SR-0001",
                "asks_for": "material",
                "answered": answered,
                "lines": lines or [_line()],
            },
        },
    )


def _keeping(row=None):
    added = []
    db = SimpleNamespace(scalar=lambda _: row, add=added.append, flush=lambda: None)
    return db, added


@pytest.mark.parametrize(
    "answered,issued,held",
    [
        (None, None, False),
        ("taken", None, False),
        ("approved", None, True),
        ("part_done", "4", True),
        ("done", "10", True),
        ("kept", None, True),
        ("taken", "1", True),
    ],
)
def test_after_a_restore_what_was_heard_as_issued_waits_for_a_person(
    answered, issued, held
) -> None:
    db, added = _keeping()
    store_request_taken.take(db, _record(answered, [_line(issued=issued)]))
    assert added[0].held is held


def test_one_they_heard_refused_is_not_made_after_a_restore() -> None:
    db, added = _keeping()
    store_request_taken.take(db, _record("refused"))
    assert added[0].refused_why == store_request_taken.HEARD_NO


@pytest.mark.parametrize("quantity,said", [("12", True), ("10", False)])
def test_sent_again_with_other_lines_changes_nothing_and_says_so(
    quantity, said
) -> None:
    first = [_line()]
    row = SimpleNamespace(
        sent={"lines": first}, note=None, answered=None, installation_id=None
    )
    db, added = _keeping(row)
    store_request_taken.take(db, _record("taken", [_line(quantity=quantity)]))
    assert not added and row.sent["lines"] == first
    assert (row.note == store_request_taken.OTHER_LINES) is said


def _item(**held):
    return SimpleNamespace(
        id=uuid4(),
        name="Drop cable",
        base_uom="metre",
        is_active=held.get("active", True),
    )


@pytest.mark.parametrize(
    "found,line,said",
    [
        (None, {}, "no item CAB-1"),
        (_item(active=False), {}, "no longer in use"),
        (_item(), {"unit": "roll"}, "counted in metre here, not roll"),
        (_item(), {"quantity": "0"}, "above zero"),
    ],
)
def test_what_this_store_does_not_know_is_refused_in_words(found, line, said) -> None:
    db = SimpleNamespace(scalar=lambda _: found)
    sent = {"asks_for": "material", "lines": [_line(**line)]}
    with pytest.raises(store_request_taken.Refused, match=said):
        store_request_taken._lines(db, uuid4(), sent)


def test_an_asker_who_is_not_paired_is_nobody_and_not_refused(monkeypatch) -> None:
    monkeypatch.setattr(
        store_request_taken,
        "partner",
        lambda _: SimpleNamespace(party_of=lambda *_: None),
    )
    assert store_request_taken._asker(None, uuid4(), "their-staff") is None
    assert store_request_taken._asker(None, uuid4(), None) is None


def test_the_record_says_whose_it_is_and_a_project_not_paired() -> None:
    row = SimpleNamespace(
        application="sub",
        number="SR-0001",
        held=False,
        sent={
            "what_for": "Repair",
            "job_kind": "ticket",
            "job_number": "T-9",
            "project": "p",
            "lines": [_line()],
        },
    )
    said = store_request_taken._explained(row, None)
    assert "From sub, request SR-0001, Ticket T-9 there." in said
    assert "not paired here" in said


def test_the_list_carries_no_name_price_or_job_title(monkeypatch) -> None:
    monkeypatch.setattr(store_request_share.other_work, "findable", dict)
    monkeypatch.setattr(
        store_request_share.store_request_port, "staff_id", lambda *_: "staff-7"
    )
    line = SimpleNamespace(
        id=uuid4(),
        code="CAB-1",
        words=None,
        unit="metre",
        quantity=Decimal("10.000000"),
        note=None,
        item_name="Drop cable",
        issued=None,
        serials=None,
    )
    row = SimpleNamespace(
        id=uuid4(),
        application="erp",
        number="SR-0001",
        asks_for=StoreRequestSort.MATERIAL,
        priority=SimpleNamespace(value="normal"),
        visit_id=None,
        ticket_id=uuid4(),
        ticket_name="Mrs Example, 1 Street",
        task_id=None,
        project_id=None,
        store_code="MAIN",
        needed_by=date(2026, 12, 28),
        what_for=None,
        asked_by_ref=str(uuid4()),
        withdraw_reason=None,
        answer_state=None,
    )
    db = SimpleNamespace(scalars=lambda _: [line])
    said = store_request_share.said_of(db, uuid4(), row)
    assert said["asker"] == "staff-7" and said["lines"][0]["quantity"] == "10"
    assert "Mrs Example" not in str(said) and "Drop cable" not in str(said)


@pytest.mark.parametrize("named", [None, ""])
def test_a_key_that_names_no_application_is_told_of_none(named) -> None:
    where = store_request_share.DECLARATION.rows_for(
        None, SimpleNamespace(application=named)
    )
    # no row has an empty application: a request is listed with one or not at all
    assert where.compare(StoreRequestShare.application == named)


def test_a_withdrawal_sent_again_is_kept_with_the_lines_first_sent() -> None:
    first = [_line()]
    row = SimpleNamespace(
        sent={"lines": first}, note=None, answered=None, installation_id=None
    )
    db, _ = _keeping(row)
    record = _record("taken")
    record.payload["record"]["withdraw"] = "not needed"
    store_request_taken.take(db, record)
    assert row.sent == {"lines": first, "withdraw": "not needed"}
    assert row.note is None


@pytest.mark.parametrize(
    "heard,issued,held",
    [(None, None, False), ("part_done", Decimal("10.000000"), True)],
)
def test_what_the_asker_heard_travels_and_a_put_back_store_holds_it(
    monkeypatch, heard, issued, held
) -> None:
    """From the asking side's row to what is held: the store was put back to a
    day before it took the request, and reads the list again."""
    monkeypatch.setattr(store_request_share.other_work, "findable", dict)
    monkeypatch.setattr(
        store_request_share.store_request_port, "staff_id", lambda *_: None
    )
    line = SimpleNamespace(
        id=uuid4(),
        code="CAB-1",
        words=None,
        unit="metre",
        quantity=Decimal("10"),
        note=None,
        issued=issued,
        serials=None,
    )
    row = SimpleNamespace(
        id=uuid4(),
        application="erp",
        number="SR-0001",
        asks_for=StoreRequestSort.MATERIAL,
        priority=SimpleNamespace(value="normal"),
        visit_id=None,
        ticket_id=None,
        task_id=None,
        project_id=None,
        store_code="MAIN",
        needed_by=None,
        what_for=None,
        withdraw_reason=None,
        asked_by_ref=None,
        answer_state=heard,
    )
    said = store_request_share.said_of(
        SimpleNamespace(scalars=lambda _: [line]), uuid4(), row
    )
    assert said["lines"][0]["issued"] == (None if issued is None else "10")
    record = _record()
    record.payload["record"] = said
    db, added = _keeping()
    store_request_taken.take(db, record)
    assert added[0].held is held


def test_their_words_leave_what_an_approver_signs_as_it_was() -> None:
    tenant = uuid4()
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant,
        requisition_number="PR-1",
        requested_on=date(2026, 12, 27),
        requester_ref="",
        urgency="normal",
        justification="Repair",
        currency_code="NGN",
        other_says=None,
    )
    signed = requisition_document(row, [])
    db = SimpleNamespace(get=lambda *_, **__: row)
    for _ in range(2):
        StoreBuying().note(db, tenant, row.id, "They ask to withdraw this: off")
    assert requisition_document(row, []) == signed
    assert row.other_says == "They ask to withdraw this: off"


def test_a_held_material_request_gets_the_words_and_stands() -> None:
    made = SimpleNamespace(
        id=uuid4(), status=RequestStatus.DRAFT, explanation=store_request_taken.HELD
    )
    row = SimpleNamespace(
        sent={"withdraw": "not needed"},
        made_id=made.id,
        made_kind="material",
        held=True,
    )
    db = SimpleNamespace(get=lambda *_, **__: made)
    store_request_taken.withdraw(db, row, None)
    assert made.explanation.endswith("They ask to withdraw this: not needed")
    assert made.status == RequestStatus.DRAFT


def test_put_back_twice_with_the_copy_not_settled_holds_both_times(
    monkeypatch,
) -> None:
    """The first copy says nothing, so the asker's row is as it was and the
    second reading is held as the first."""
    monkeypatch.setattr(store_request_share.other_work, "findable", dict)
    monkeypatch.setattr(
        store_request_share.store_request_port, "staff_id", lambda *_: None
    )
    line = SimpleNamespace(
        id=uuid4(),
        code="CAB-1",
        words=None,
        unit="metre",
        quantity=Decimal("10"),
        note=None,
        issued=Decimal("1"),
        serials="S-1, S-2",
    )
    row = SimpleNamespace(
        id=uuid4(),
        application="erp",
        number="SR-0001",
        asks_for=StoreRequestSort.MATERIAL,
        priority=SimpleNamespace(value="normal"),
        visit_id=None,
        ticket_id=None,
        task_id=None,
        project_id=None,
        store_code="MAIN",
        needed_by=None,
        what_for=None,
        withdraw_reason=None,
        asked_by_ref=None,
        answer_state="part_done",
    )
    asking = SimpleNamespace(scalars=lambda _: [line])
    for _ in range(2):
        said = store_request_share.said_of(asking, uuid4(), row)
        assert said["lines"][0]["serials"] == ["S-1", "S-2"]
        record = _record()
        record.payload["record"] = said
        db, added = _keeping()
        store_request_taken.take(db, record)
        (copy,) = added
        assert copy.held
        copy.made_id = uuid4()
        draft = SimpleNamespace(status=RequestStatus.DRAFT)
        assert (
            store_request_answer_share.standing_of(
                SimpleNamespace(get=lambda *_, found=draft: found),
                SimpleNamespace(
                    held=True, made_id=copy.made_id, made_kind="material", sent=said
                ),
            )
            is None
        )


def test_the_job_that_makes_received_requests_asks_as_staff(monkeypatch) -> None:
    """D-1862: the job builds the real context; only its steps are stood in."""
    received, tenant, seen = uuid4(), uuid4(), []
    row = SimpleNamespace()
    db = SimpleNamespace(get=lambda *_, **__: row)
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    monkeypatch.setattr(store_request_taken, "_still_moving", lambda *_: [received])
    monkeypatch.setattr(store_request_taken, "_answer", lambda *_: None)
    for name in ("_take_hold_off", "_say_on_record"):
        monkeypatch.setattr(store_request_taken, name, lambda *_: None)
    monkeypatch.setattr(
        store_request_taken, "make", lambda db, row, ctx: seen.append(ctx) or True
    )
    monkeypatch.setattr(store_request_taken, "withdraw", lambda *_: None)

    store_request_taken.job(sessions, SimpleNamespace(tenant_id=tenant), _Run())

    assert [(x.tenant_id, x.actor, x.audience) for x in seen] == [(tenant, None, STAFF)]
