"""Who reads why something is refused: staff on staff's pages, and our own
technicians in the technician portal.

Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel import doctype_resource


def _ctx(audience: str, person: UUID, staff: set[UUID]) -> object:
    """``current_staff`` is stood in by who is staff today."""

    class _Mine:
        def where(self, condition: object) -> UUID:
            return condition.right.value  # type: ignore[attr-defined]

    db = SimpleNamespace(
        staff=staff,
        execute=lambda asked: SimpleNamespace(
            first=lambda: (asked,) if asked in staff else None
        ),
    )
    ctx = SimpleNamespace(
        audience=audience, actor_id=str(person), db=db, tenant_id=uuid4()
    )
    ctx.mine = _Mine()
    return ctx


@pytest.mark.parametrize(
    ("audience", "is_staff", "reads"),
    [
        ("staff", False, True),
        ("installer", True, True),
        # a contractor, and a former colleague who is now one
        ("installer", False, False),
        # a colleague acting as a customer or reseller is treated as one
        ("customer", True, False),
        ("reseller", True, False),
    ],
)
def test_who_reads_a_reason(
    monkeypatch: pytest.MonkeyPatch, audience: str, is_staff: bool, reads: bool
) -> None:
    person = uuid4()
    ctx = _ctx(audience, person, {person} if is_staff else set())
    monkeypatch.setattr(doctype_resource, "current_staff", lambda db, t: ctx.mine)
    assert doctype_resource._reads_reasons(ctx) is reads
