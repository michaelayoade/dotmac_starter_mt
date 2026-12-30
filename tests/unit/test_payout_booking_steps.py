"""A payout booking is taken back by one declared step of its command, never by
a button or a bare write."""

from __future__ import annotations

from dotmac_billing import models
from dotmac_billing.manifest import module
from dotmac_kernel.doctype import kind_of


def test_taking_a_payout_back_is_a_step_nobody_presses() -> None:
    kind = kind_of(models.PayoutBooking.__table__)
    assert kind is not None
    lifecycle = kind.lifecycle
    (step,) = lifecycle.actions
    assert (step.code, step.from_states, step.to) == ("unbook", ("booked",), "unbooked")
    assert step.job_only and lifecycle.start == "booked"
    assert models.PayoutBooking.__tablename__ in module.tables
