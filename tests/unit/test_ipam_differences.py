"""Repair never acts on an old finding, and judges nothing it can't."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_ipam import differences
from dotmac_kernel.lists import ActionRefused


@pytest.mark.parametrize(
    ("found", "why"), [((), "difference_gone"), (("pool_overlap",), "decide")]
)
def test_repair_refuses(monkeypatch, found, why) -> None:
    tenant = uuid4()
    row = SimpleNamespace(tenant_id=tenant, kind="pool_overlap", ref="a|b")
    report = SimpleNamespace(
        findings=[SimpleNamespace(kind=k, subject="a|b", detail="") for k in found]
    )
    monkeypatch.setattr(differences, "audit_consistency", lambda db, tenant_id: report)
    db = SimpleNamespace(get=lambda model, key: row)
    with pytest.raises(ActionRefused) as refused:
        differences.repair(db, tenant_id=tenant, difference_id=uuid4())
    assert why in str(refused.value.args[0])
