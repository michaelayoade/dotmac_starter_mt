"""D-1351: the difference of a count is at cost, said only to who may see costs.

Booking, the settings and the lines are stand-ins. Written new, not run.
"""

from __future__ import annotations

from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory import actions
from dotmac_inventory.posting import InventoryError
from dotmac_kernel.commands import DONE


@pytest.mark.parametrize(
    ("sees_costs", "said"),
    [
        (True, "The count differs by 500.00: approve it first."),
        (False, "The count differs too much: approve it first."),
    ],
)
def test_the_amount_is_said_only_to_who_may_see_costs(
    monkeypatch: pytest.MonkeyPatch, sees_costs: bool, said: str
) -> None:
    tenant = uuid4()
    document = SimpleNamespace(
        tenant_id=tenant,
        movement=actions.DocumentKind.COUNT,
        status=actions.DocumentStatus.DRAFT,
        approved_digest=None,
        from_warehouse=None,
    )
    ctx = SimpleNamespace(
        tenant_id=tenant,
        db=SimpleNamespace(get=lambda *_: document),
        can=lambda right: sees_costs and right == "inventory.cost.read",
    )

    def setting(_db: object, spec: object, **_: object) -> object:
        if spec is actions.COUNT_APPROVAL_ABOVE:
            return "100"
        return spec is actions.COUNT_APPROVAL

    monkeypatch.setattr(actions, "resolve", setting)
    monkeypatch.setattr(actions, "conflict_savepoint", lambda _db: nullcontext())
    monkeypatch.setattr(
        actions, "run_command", lambda *_: SimpleNamespace(outcome=DONE)
    )
    monkeypatch.setattr(
        actions, "_lines", lambda *_: [SimpleNamespace(value=Decimal(500))]
    )
    monkeypatch.setattr(actions, "_digest", lambda *_: "counted")

    with pytest.raises(InventoryError) as refused:
        actions.booked(ctx, SimpleNamespace(record_id=uuid4()), None)
    assert str(refused.value) == said
