"""A letter is made from a published letter template, and nothing else."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_people import letters


def test_a_template_that_is_not_offered_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = uuid4()
    employee = SimpleNamespace(tenant_id=tenant)
    ctx = SimpleNamespace(
        tenant_id=tenant, key="made-up", db=SimpleNamespace(get=lambda *a: employee)
    )
    monkeypatch.setattr(letters, "_installed", [(None, None)])
    monkeypatch.setattr(letters, "offered", lambda ctx: [("made_up", "Made up")])
    with pytest.raises(ConflictError):
        letters.make_letter(ctx, uuid4(), "another")


def test_a_staff_letter_is_given_no_pay() -> None:
    words = " ".join(letters._VARIABLES)
    assert not any(word in words for word in ("pay", "salary", "amount", "account"))
