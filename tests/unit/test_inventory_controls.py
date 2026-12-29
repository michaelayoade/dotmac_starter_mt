"""Holding back a lot. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory import controls
from dotmac_kernel.exceptions import ConflictError


@pytest.mark.parametrize(("held", "status"), [(True, "available"), (False, "depleted")])
def test_a_released_lot_is_what_its_balance_says(held: bool, status: str) -> None:
    tenant = uuid4()
    lot = SimpleNamespace(
        id=uuid4(), tenant_id=tenant, status="available", quarantine_reason=None
    )
    db = SimpleNamespace(
        get=lambda *_, **__: lot,
        scalar=lambda _q: uuid4() if held else None,
        flush=lambda: None,
    )
    ctx = SimpleNamespace(db=db, tenant_id=tenant)
    with pytest.raises(ConflictError):
        controls.release_lot(ctx, lot.id, {})  # type: ignore[arg-type]
    controls.quarantine(ctx, lot.id, {"why": "damaged"})  # type: ignore[arg-type]
    assert (lot.status, lot.quarantine_reason) == ("quarantined", "damaged")
    with pytest.raises(ConflictError):
        controls.quarantine(ctx, lot.id, {"why": "again"})  # type: ignore[arg-type]
    controls.release_lot(ctx, lot.id, {})  # type: ignore[arg-type]
    assert (lot.status, lot.quarantine_reason) == (status, None)
