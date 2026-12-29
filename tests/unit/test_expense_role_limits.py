"""A rule that names a role is met with the claimant's roles."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from uuid import uuid4

from dotmac_expenses import service


def test_the_claimants_roles_are_read() -> None:
    db = SimpleNamespace(scalars=lambda query: ["installer", "driver"])

    assert service._roles_of(db, uuid4(), uuid4()) == {"installer", "driver"}


def test_every_evaluation_adds_them() -> None:
    assert "_roles_of(db, tenant_id, party_id)" in inspect.getsource(
        service._evaluate_subject
    )
