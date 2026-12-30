"""A payslip file that waits, or is sent again by a person, is asked as it
leaves what was asked when it was made (D-1124, D-2004), and one taken back
goes once when that is put right (D-2009). Written new, not run.

Stood in: the database's answers, who the person is, who is suspended, how
they sign in, the addresses on record, the audit writer, the document and the
message store. "Send again" puts the same message back in line, so it is the
same question asked once more."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import payslip_mail

_PERSON = uuid4()
_SLIP = uuid4()
_TO = "ada@work.example"
_NEW = "ada@elsewhere.example"


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Today's state of the person; a case changes what happened meanwhile."""
    state = SimpleNamespace(
        over=False,
        suspended=False,
        signs_in=True,
        address=_TO,
        off=False,
        reversed_at=None,
        written=[],
        messages={},
    )
    employee = SimpleNamespace(person=_PERSON, over=False)

    def read(*_: Any) -> SimpleNamespace:
        employee.over = state.over
        return employee

    def create(*_: Any, idempotency_key: str, address: str, **__: Any) -> None:
        state.messages.setdefault(idempotency_key, _message(idempotency_key, address))

    stubs: dict[str, Any] = {
        "_employee": read,
        "signs_in": lambda *_: state.signs_in,
        "_choice": lambda *_: payslip_mail.Choice(state.address, state.address, ""),
        "_by_hand": lambda *_: state.address,
        "write_audit_event": lambda db, **said: state.written.append(said),
        "create_dispatch": create,
        "newest_documents": lambda *a, **k: {},
    }
    for name, answer in stubs.items():
        monkeypatch.setattr(
            payslip_mail, name, stand_in(getattr(payslip_mail, name), answer)
        )
    monkeypatch.setattr(payslip_mail, "resolve", lambda *a, **k: not state.off)
    monkeypatch.setattr(
        payslip_mail,
        "documents",
        SimpleNamespace(
            RECORD="payroll.payslip", payslip_pdf=lambda *_: ("p.pdf", b"")
        ),
    )
    monkeypatch.setattr(
        payslip_mail.access_holds,
        "suspended",
        stand_in(
            payslip_mail.access_holds.suspended,
            lambda *_: {_PERSON} if state.suspended else set(),
        ),
    )
    return state


def _message(key: str = "", address: str = _TO) -> SimpleNamespace:
    return SimpleNamespace(
        dispatch_id=uuid4(),
        idempotency_key=key or f"payslip-mail:{_SLIP}",
        address=address,
        status="pending",
    )


def _asked(now: SimpleNamespace, message: SimpleNamespace) -> str | None:
    slip = SimpleNamespace(
        employee_ref=str(_PERSON), released="yes", reversed_at=now.reversed_at
    )
    said = [message, slip]
    db = SimpleNamespace(scalar=lambda *_: said.pop(0))
    return payslip_mail._held_at_send(db, uuid4(), message.dispatch_id)  # type: ignore[arg-type]


def _hourly(now: SimpleNamespace) -> None:
    """The hourly job's making of this payslip's message."""
    db = SimpleNamespace(scalars=lambda *_: [w["details"] for w in now.written])
    payslip_mail._send(
        db,
        uuid4(),
        _SLIP,
        uuid4(),
        now.address,
        datetime.now(UTC),  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("signs_in", [True, False], ids=["sign-in", "none"])
def test_unchanged_it_goes(now: SimpleNamespace, signs_in: bool) -> None:
    now.signs_in = signs_in
    message = _message()

    assert _asked(now, message) is None
    assert _asked(now, message) is None  # sent again
    assert now.written == []


@pytest.mark.parametrize("signs_in", [True, False], ids=["sign-in", "none"])
@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"over": True}, "left"),
        ({"address": ""}, "address"),  # no longer used
        ({"address": _NEW}, "address"),  # changed
        ({"off": True}, "off"),
        ({"reversed_at": "then"}, "reversed"),
    ],
    ids=["left", "not-used", "changed", "off", "reversed"],
)
def test_it_is_withdrawn_and_stays_so_when_sent_again(
    now: SimpleNamespace, signs_in: bool, change: dict, why: str
) -> None:
    now.signs_in = signs_in
    vars(now).update(change)
    message = _message()

    for _ in range(2):
        assert _asked(now, message) == payslip_mail._WHY[why]
    line = {"why": why, "message": str(message.dispatch_id)}
    assert [said["details"] for said in now.written] == [line] * 2


@pytest.mark.parametrize("signs_in", [True, False], ids=["sign-in", "none"])
def test_a_suspended_persons_payslip_stays_back_until_the_lift(
    now: SimpleNamespace, signs_in: bool
) -> None:
    now.signs_in = signs_in
    now.suspended = True
    message = _message()

    for _ in range(2):  # also sent again
        with pytest.raises(DeliveryDeferred):
            _asked(now, message)

    now.suspended = False
    assert _asked(now, message) is None
    assert now.written == []


def test_another_message_is_not_looked_at(now: SimpleNamespace) -> None:
    now.over = True

    assert _asked(now, _message(key=f"payslip-address:{_PERSON}:x")) is None


def test_taken_back_it_goes_once_to_the_new_address(now: SimpleNamespace) -> None:
    _hourly(now)
    first = now.messages[f"payslip-mail:{_SLIP}"]
    now.address = _NEW
    assert _asked(now, first)
    first.status = "failed"

    _hourly(now)
    _hourly(now)

    second = now.messages[f"payslip-mail:{_SLIP}:1"]
    assert (len(now.messages), second.address) == (2, _NEW)
    assert _asked(now, second) is None


def test_asked_twice_it_makes_one_new_message(now: SimpleNamespace) -> None:
    _hourly(now)
    first = now.messages[f"payslip-mail:{_SLIP}"]
    now.address = _NEW
    assert _asked(now, first)
    assert _asked(now, first)

    _hourly(now)

    assert sorted(now.messages) == [
        f"payslip-mail:{_SLIP}",
        f"payslip-mail:{_SLIP}:1",
    ]


def test_one_already_sent_gets_no_line_and_no_second(now: SimpleNamespace) -> None:
    _hourly(now)
    first = now.messages[f"payslip-mail:{_SLIP}"]
    first.status = "sent"
    now.address = _NEW

    assert _asked(now, first) is None
    _hourly(now)

    assert now.written == [] and len(now.messages) == 1


def test_switched_off_and_on_it_goes_once(now: SimpleNamespace) -> None:
    _hourly(now)
    first = now.messages[f"payslip-mail:{_SLIP}"]
    now.off = True
    assert _asked(now, first) == payslip_mail._WHY["off"]
    first.status = "failed"

    now.off = False
    _hourly(now)

    assert _asked(now, now.messages[f"payslip-mail:{_SLIP}:1"]) is None


def test_a_providers_refusal_makes_no_new_message(now: SimpleNamespace) -> None:
    _hourly(now)
    now.messages[f"payslip-mail:{_SLIP}"].status = "failed"

    _hourly(now)

    assert now.written == [] and len(now.messages) == 1
