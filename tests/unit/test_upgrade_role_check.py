"""The shared upgrade runner stops a role held by row security, before any step."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from dotmac_kernel.migrations import environment


class _Refused(Exception):
    pass


def test_a_role_that_sees_one_organisation_runs_no_step(monkeypatch) -> None:
    ran: list[str] = []
    said: list[str] = []

    def refuse(statement: str, **_: object) -> None:
        said.append(statement)
        raise _Refused

    monkeypatch.setattr(
        environment, "recording_migrations", lambda c: nullcontext(lambda **k: None)
    )
    context = SimpleNamespace(
        configure=lambda **k: None,
        begin_transaction=nullcontext,
        run_migrations=lambda: ran.append("step"),
    )
    connection = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"), exec_driver_sql=refuse
    )
    with pytest.raises(_Refused):
        environment.run_online_migrations(context, connection)  # type: ignore[arg-type]
    assert not ran and "does not see every organisation" in said[0]
