"""What the training actions refuse."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_learning import records


def _ctx(row: object) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=row.tenant_id, db=SimpleNamespace(get=lambda *a, **k: row)
    )


@pytest.mark.parametrize(
    ("run", "status"),
    [
        (records._publish, "published"),
        (records._unpublish, "draft"),
        (records._close_class, "closed"),
        (records._reopen_class, "active"),
        (records._cancel_session, "cancelled"),
    ],
)
def test_an_action_that_would_change_nothing_is_refused(run, status: str) -> None:
    row = SimpleNamespace(tenant_id=uuid4(), status=status)
    with pytest.raises(ConflictError):
        run(_ctx(row), str(uuid4()), {})


def test_another_company_s_record_is_not_found() -> None:
    row = SimpleNamespace(tenant_id=uuid4(), status="draft")
    ctx = _ctx(row)
    ctx.tenant_id = uuid4()
    with pytest.raises(ConflictError):
        records._publish(ctx, str(uuid4()), {})
