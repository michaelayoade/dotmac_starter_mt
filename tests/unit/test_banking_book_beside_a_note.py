"""Booking a bank line by a rule while money is noted beside it."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import commands
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.mark.parametrize(
    ("noted", "waiting", "reason", "refused"),
    [
        (True, False, "", "noted as paid or received"),
        (False, True, "", "still being noted"),
        (True, True, "a bank charge", None),
        (False, False, "", None),
    ],
)
def test_a_person_may_say_the_line_is_something_else(
    monkeypatch, noted, waiting, reason, refused
) -> None:
    line = SimpleNamespace(
        is_matched=False, check_state="", statement_id=uuid4(), direction="debit"
    )
    rows = {
        "BankStatementLine": line,
        "BankStatement": SimpleNamespace(account_id=uuid4(), status="open"),
        "BookingRule": SimpleNamespace(
            active=True, direction=None, ledger_account_ref=str(uuid4())
        ),
        "BankAccount": SimpleNamespace(cash_account_ref=str(uuid4())),
    }
    monkeypatch.setattr(commands, "_one", lambda locked, model, _: rows[model.__name__])
    monkeypatch.setattr(
        commands, "_noted_near", stand_in(commands._noted_near, lambda *a: noted)
    )
    monkeypatch.setattr(
        commands, "_note_waiting", stand_in(commands._note_waiting, lambda *a: waiting)
    )
    value = commands.BookLine(uuid4(), uuid4(), reason=reason)
    answer = commands._book_blocked(None, value)
    if refused is None:
        assert answer is None
    else:
        assert refused in str(answer)
