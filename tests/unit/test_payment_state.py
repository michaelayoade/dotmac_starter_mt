"""A payment under way is a state of the same payment, and never undoes success."""

from types import SimpleNamespace

from dotmac_integration.payment_state import (
    FAILED,
    PAID,
    UNDER_WAY,
    later_state,
    state_of,
)
from dotmac_integration.payments import payment_notice


def _record(kind: str, status: str, event: str, reference: str = "ref-1"):
    return SimpleNamespace(
        installation_id="c1",
        provider_event_id=event,
        payload={
            "observation_kind": kind,
            "provider_status": status,
            "amount": {"amount": "10.00", "currency": "XTS"},
            "merchant_reference": reference,
        },
    )


def test_under_way_and_paid_are_states_of_one_payment() -> None:
    waiting = payment_notice(_record("capture_pending", "pending", "e1:under_way"))
    paid = payment_notice(_record("capture", "success", "e1"))
    assert waiting is not None and paid is not None
    assert (waiting.kind, waiting.state, waiting.settled) == (
        "payment_pending",
        UNDER_WAY,
        False,
    )
    assert paid.state == PAID and paid.settled
    assert waiting.payment == paid.payment == "c1:ref-1"
    assert waiting.key != paid.key


def test_success_is_never_undone() -> None:
    assert later_state(UNDER_WAY, PAID) == PAID
    assert later_state(PAID, UNDER_WAY) == PAID
    assert later_state(PAID, FAILED) == PAID
    assert later_state(FAILED, UNDER_WAY) == UNDER_WAY
    assert later_state(UNDER_WAY, "") == UNDER_WAY


def test_unknown_words_and_unnamed_payments_are_not_guessed() -> None:
    assert state_of("odd") == ""
    assert payment_notice(_record("capture_pending", "pending", "e2", "")) is None
