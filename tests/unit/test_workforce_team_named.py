"""A team that an inbox queue names is not switched off (not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_workforce import records


def test_switching_off_is_refused_and_names_the_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        records,
        "active_contributions",
        lambda point: (SimpleNamespace(by=lambda *a: ["the inbox queue Support"]),),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(ConflictError, match="Support"):
        records._team_still_named(ctx, uuid4(), {"active": False})
    records._team_still_named(ctx, uuid4(), {"name": "Field"})
