"""Refusals of the questions that replaced the staff and loan pages."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_payroll import loan_form
from dotmac_people import staff_forms


def test_a_loan_without_a_known_currency_is_refused() -> None:
    with pytest.raises(ConflictError):
        loan_form.make(SimpleNamespace(), uuid4(), {"pay_currency": "??"})


def test_an_unknown_kind_of_leaving_is_refused_not_raised() -> None:
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id=str(uuid4()))
    with pytest.raises(ConflictError):
        staff_forms._leaving(
            ctx, str(uuid4()), {"last_day": "2030-01-01", "how": "x", "why": "y"}
        )
