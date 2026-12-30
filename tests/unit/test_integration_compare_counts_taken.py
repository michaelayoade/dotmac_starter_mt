"""The comparison counts what was taken in: a receipt that was applied is
"processed". Written new, not run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_integration import copying
from dotmac_integration.execution import Outcome, record_receipt_outcome
from dotmac_integration.retry import OutcomeStatus

NOW = datetime(2026, 1, 2, tzinfo=UTC)


class _Db:
    def __init__(self) -> None:
        self.asked = None

    def execute(self, statement):  # type: ignore[no-untyped-def]
        self.asked = statement
        return SimpleNamespace(scalars=lambda: [])


def test_the_state_asked_for_is_the_state_taking_in_leaves() -> None:
    receipt = SimpleNamespace(state="processing", attempt_count=1)
    record_receipt_outcome(receipt, Outcome(status=OutcomeStatus.SUCCEEDED))
    db = _Db()
    copying._held(
        db,
        SimpleNamespace(tenant_id=uuid4(), id=uuid4()),
        SimpleNamespace(resource="staff"),
        NOW,
        NOW,
    )
    assert receipt.state in db.asked.compile().params.values()
