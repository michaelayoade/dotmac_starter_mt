"""A name lock taken after rows are held is tried, never waited for. Written,
not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import commands as road
from dotmac_kernel.commands import NoRoot
from dotmac_kernel.exceptions import ConflictError


def test_a_late_name_that_is_held_is_refused(monkeypatch) -> None:
    asked = []

    def execute(statement, said):
        asked.append(str(statement))
        return SimpleNamespace(scalar_one=lambda: False)

    db = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=execute,
    )
    monkeypatch.setattr(road, "_holding", lambda db: {(object, 1)})
    command = SimpleNamespace(
        name="made.up", no_root=NoRoot("made up", keys=lambda v: ("one",))
    )
    with pytest.raises(ConflictError):
        road._take_keys(SimpleNamespace(db=db, tenant_id="t"), [(command, None)])
    assert "pg_try_advisory_xact_lock" in asked[0]
